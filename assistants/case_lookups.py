"""Case work: find cases, open one, read one case's clinical text, and read the grossing queue,
the microtomy queue and the person's own worklist. Patient information, with or without a name, so
these reach only a connection the person approved for case work, through a registered assistant
the laboratory switched case work on for (assistants.registry).

Each applies the rule of the page that shows the same records: every staff role reads every case
(cases.selectors.case_records), a cancelled one too, and a portal account none. The queues read the
records their pages list (histology.selectors grossing_queue and microtomy_queue), in the pages'
order, and return no more of the patient than those pages show, which is nothing. The worklist is
the page's own list of a pathologist's cases (signout.selectors.worklist_rows): only an account
that holds the Pathologist role itself has one (signout.permissions.can_take), and only its own.
A case the person may not open answers as no such case. The patient is shown as the pages show it
to every reader: the patient number, sex and the collection-year age range. No marked value,
clinical age, container label or narrative field (clinical history, a part's site, a block's note,
a reason) is returned by these, and none of these searches by a name or an identifier (finding a
patient by identifier is patient identity: assistants.patient_lookups).

Clinical text (read_case_text) is the narrative of one case at a time, never a list: the
requisition's clinical history and diagnosis, each part's site and its gross description, as the
case's page and its grossing page show them to every staff role. It reaches only a connection the
person also approved for clinical text, through an assistant the laboratory switched it on for
(assistants.registry). Each case opened or read is an access record in the person's capacity,
marked with the assistant's connection (core.access.record_assistant_read); a list is recorded by
its count with the call (assistants.models.Activity).
"""

from datetime import datetime, time, timedelta

from django.core.exceptions import PermissionDenied
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from accounts.models import User
from cases import status
from cases.days import laboratory_zone
from cases.models import Case
from cases.selectors import case_facts, case_records, part_rows
from catalog.models import CaseKind
from core.access import record_assistant_read
from core.models import AccessKind
from patients.ages import age_range

from .models import Disclosure
from .schema import NESTED_LIMIT, Field, Refusal, Result, Tool, page

CASE = Disclosure.CASE_WORK
TEXT = Disclosure.CLINICAL_TEXT
NUMBER = {
    "type": "string",
    "maxLength": 20,
    # The case number's own pattern (cases.models.NUMBER_PATTERN), in either letter case.
    "pattern": "^[A-Za-z]{1,3}[0-9]{2}-[0-9]{6,}$",
    "description": "A case number exactly, such as S26-000123.",
}
DATE = {
    "type": "string",
    "maxLength": 10,
    "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
    "format": "date",
}
NOT_FOUND = "No case has this number. Check the number, or find the case with find_cases."
TOO_LARGE = (
    f"This case has more than {NESTED_LIMIT} parts, blocks, slides or report versions. Open it in "
    "the application."
)
TOO_MANY_PARTS = f"This case has more than {NESTED_LIMIT} parts. Open it in the application."


def _name(first, last, username):
    return " ".join(part for part in (first, last) if part) or username


def _instant(value):
    return timezone.localtime(value, laboratory_zone()).isoformat() if value else None


def _find_arguments():
    """Read once the apps are ready: the stages are registered by the apps that record them."""
    stages = [code for code, _label in status.choices()]
    return {
        "case_number": {**NUMBER, "description": "Only the case with this number."},
        "reference": {
            "type": "string",
            "maxLength": 60,
            "description": "Only cases whose submitter's reference is exactly this.",
        },
        "case_type": {
            "type": "string",
            "maxLength": 20,
            "description": "Only cases of this case type, by its code from list_case_types.",
        },
        "stage": {
            "type": "string",
            "maxLength": 40,
            "enum": [status.OPEN, *stages],
            "description": "Only cases at this stage; open is every stage before sign-out.",
        },
        "priority": {
            "type": "string",
            "maxLength": 20,
            "description": "Only cases of this priority, by its code from list_priorities.",
        },
        "assigned": {
            "type": "string",
            "maxLength": 10,
            "enum": ["to_me", "to_nobody"],
            "description": "Only cases assigned to you now, or assigned to no pathologist now.",
        },
        "received_from": {
            **DATE,
            "description": "Only cases received on or after this day, YYYY-MM-DD, in the "
            "laboratory's time zone.",
        },
        "received_to": {
            **DATE,
            "description": "Only cases received on or before this day, YYYY-MM-DD, in the "
            "laboratory's time zone.",
        },
    }


def _current_pathologist():
    from signout.models import Assignment

    return Subquery(
        Assignment.objects.filter(case_id=OuterRef("pk"), replaced_by__isnull=True).values(
            "pathologist_id"
        )[:1]
    )


def _day(value, *, after=False):
    day = datetime.fromisoformat(value).date() + (timedelta(days=1) if after else timedelta())
    return datetime.combine(day, time(), tzinfo=laboratory_zone())


def _find(context, arguments):
    query = status.with_status(Case.objects.filter(pk__in=case_records(context.user))).annotate(
        pathologist_id=_current_pathologist()
    )
    if "case_number" in arguments:
        query = query.filter(number=arguments["case_number"].upper())
    if "reference" in arguments:
        query = query.filter(submitter_reference__iexact=arguments["reference"].strip())
    if "case_type" in arguments:
        query = query.filter(case_type__code=arguments["case_type"])
    if "priority" in arguments:
        query = query.filter(priority__code=arguments["priority"])
    if arguments.get("stage") == status.OPEN:
        query = query.exclude(status.closed())
    elif "stage" in arguments:
        query = query.filter(status=arguments["stage"])
    if arguments.get("assigned") == "to_me":
        query = query.filter(pathologist_id=context.user.pk)
    elif arguments.get("assigned") == "to_nobody":
        # A clinical case waits for no pathologist (signout.selectors.unassigned_cases).
        query = query.filter(pathologist_id__isnull=True).exclude(case_type__kind=CaseKind.CLINICAL)
    if "received_from" in arguments:
        query = query.filter(received_at__gte=_day(arguments["received_from"]))
    if "received_to" in arguments:
        query = query.filter(received_at__lt=_day(arguments["received_to"], after=True))
    rows, next_offset = page(
        query.order_by("-received_at", "-pk").values(
            "pk",
            "number",
            "is_demonstration",
            "status",
            "case_type__name",
            "priority__name",
            "received_at",
            "collected_on",
            "patient__number",
            "sex_label",
            "age_range_upper_years",
            "age_estimated",
            "pathologist_id",
        ),
        arguments["offset"],
        arguments["limit"],
    )
    people = User.objects.only("first_name", "last_name", "username").in_bulk(
        {row["pathologist_id"] for row in rows if row["pathologist_id"]}
    )
    return Result(
        [
            {
                "number": row["number"],
                "demonstration": row["is_demonstration"],
                "case_type": row["case_type__name"],
                "stage": status.label_of(row["status"]),
                "priority": row["priority__name"],
                "received_at": _instant(row["received_at"]),
                "collected_on": row["collected_on"].isoformat(),
                "patient_number": row["patient__number"],
                "sex": row["sex_label"] or "",
                "age_range": age_range(row["age_range_upper_years"], row["age_estimated"]),
                "assigned_pathologist": _pathologist(people.get(row["pathologist_id"])),
                "url": context.url("cases:detail", row["pk"]),
            }
            for row in rows
        ],
        next_offset=next_offset,
    )


def _pathologist(user):
    return _name(user.first_name, user.last_name, user.username) if user else None


def _open(context, arguments):
    from histology.selectors import case_blocks, case_slides
    from reports.selectors import case_versions
    from signout.selectors import assignment_history, current_of

    user = context.user
    pk = (
        Case.objects.filter(pk__in=case_records(user), number=arguments["case_number"].upper())
        .values_list("pk", flat=True)
        .first()
    )
    facts = case_facts(user, pk, records=True, clinical=True) if pk else None
    if facts is None:
        raise Refusal(NOT_FOUND)
    parts = part_rows(user, pk, records=True)
    blocks = case_blocks(user, pk)
    slides = case_slides(user, pk)
    versions = case_versions(user, pk)
    if max(len(parts), len(blocks), len(slides), len(versions)) > NESTED_LIMIT:
        raise Refusal(TOO_LARGE)
    current = current_of(assignment_history(user, pk, records=True))
    letters = {part.pk: part.designator for part in parts}
    block_labels = {block.pk: block.label for block in blocks}
    # Recorded before the answer is built, in the call's transaction (the module's docstring).
    record_assistant_read(
        AccessKind.RECORD,
        target=Case(pk=pk),
        account=user,
        connection_id=context.connection_id,
        patient_id=facts.patient_pk,
    )
    return Result(
        {
            "number": facts.number,
            "demonstration": facts.is_demonstration,
            "case_type": facts.case_type,
            "stage": facts.status_label,
            "priority": facts.priority,
            "received_at": _instant(facts.received_at),
            "collected_on": facts.collected_on.isoformat(),
            "patient_number": facts.patient_number,
            "sex": facts.sex,
            "age_range": facts.age,
            "assigned_pathologist": current.pathologist if current else None,
            "parts": [
                {
                    "letter": part.designator,
                    "specimen_type": part.specimen_type,
                    "procedure": part.procedure,
                    "fixative": part.fixative,
                }
                for part in parts
            ],
            "blocks": [
                {
                    "label": block.label,
                    "part": letters.get(block.part_pk, ""),
                    "withdrawn": block.withdrawn,
                }
                for block in blocks
            ],
            "slides": [
                {
                    "label": slide.label,
                    "part": letters.get(slide.part_pk, ""),
                    "block": block_labels.get(slide.block_pk),
                    "kind": slide.kind_label,
                    "stain": slide.stain,
                    "state": slide.step,
                }
                for slide in slides
            ],
            "report_versions": [
                {
                    "number": version.number,
                    "kind": version.kind_label,
                    "signed_at": _instant(version.signed_at),
                    "latest": version.is_latest,
                    "replaced_by": version.replaced_by_number,
                    "url": context.url("reports:version", version.number),
                }
                for version in versions
            ],
            "url": context.url("cases:detail", pk),
        }
    )


def _text(context, arguments):
    """One case's clinical text, as its pages show it to every staff role: the requisition's
    clinical history and diagnosis and each part's site on the case's page (case_records, a
    cancelled case too), and each grossed part's description on its grossing page
    (histology.selectors.part_grossings, readable_cases: none for a cancelled case)."""
    from histology.selectors import part_grossings

    user = context.user
    pk = (
        Case.objects.filter(pk__in=case_records(user), number=arguments["case_number"].upper())
        .values_list("pk", flat=True)
        .first()
    )
    facts = case_facts(user, pk, records=True, clinical=True) if pk else None
    if facts is None:
        raise Refusal(NOT_FOUND)
    parts = part_rows(user, pk, records=True)
    if len(parts) > NESTED_LIMIT:
        raise Refusal(TOO_MANY_PARTS)
    grossings = part_grossings(user, pk)
    # Recorded before the answer is built, in the call's transaction (the module's docstring).
    record_assistant_read(
        AccessKind.RECORD,
        target=Case(pk=pk),
        account=user,
        connection_id=context.connection_id,
        patient_id=facts.patient_pk,
    )
    return Result(
        {
            "number": facts.number,
            "clinical_history": facts.clinical_history,
            "clinical_diagnosis": facts.clinical_diagnosis,
            "parts": [
                {
                    "letter": part.designator,
                    "site": part.site_text,
                    "gross_description": (
                        grossings[part.pk].description if part.pk in grossings else None
                    ),
                }
                for part in parts
            ],
            "url": context.url("cases:detail", pk),
        }
    )


def _priority_argument():
    return {
        "priority": {
            "type": "string",
            "maxLength": 20,
            "description": "Only cases of this priority, by its code from list_priorities.",
        }
    }


def _grossing_arguments():
    return {
        "case_type": {
            "type": "string",
            "maxLength": 20,
            "description": "Only cases of this case type, by its code from list_case_types.",
        },
        **_priority_argument(),
    }


def _grossing(context, arguments):
    from histology.selectors import grossing_queue

    query = grossing_queue(context.user)  # refuses an account that may not read cases
    if "case_type" in arguments:
        query = query.filter(case_type__code=arguments["case_type"])
    if "priority" in arguments:
        query = query.filter(priority__code=arguments["priority"])
    # The page's default order: queue_rank is the case's priority, then receipt, oldest first.
    rows, next_offset = page(query.order_by("queue_rank"), arguments["offset"], arguments["limit"])
    return Result(
        [
            {
                "number": row["case_number"],
                "demonstration": row["case_is_demonstration"],
                "case_type": row["type_name"],
                "priority": row["priority_name"],
                "received_at": _instant(row["received"]),
                "parts_to_gross": row["to_gross"],
                "on_hold": row["holding"],
                "url": context.url("histology:case", row["case_pk"]),
            }
            for row in rows
        ],
        next_offset=next_offset,
    )


FIRST_SLIDES, CUTTING_AGAIN = "first_slides", "cutting_again"


def _microtomy_arguments():
    return {
        **_priority_argument(),
        "waiting": {
            "type": "string",
            "maxLength": 20,
            "enum": [FIRST_SLIDES, CUTTING_AGAIN],
            "description": "Only blocks needing new slides (first_slides: no slide yet, or a "
            "block received from outside without a slide for review), or with a rejected slide to "
            "cut again (cutting_again).",
        },
    }


def _microtomy(context, arguments):
    from histology.models import block_label
    from histology.selectors import microtomy_queue

    query = microtomy_queue(context.user)  # refuses an account that may not read cases
    if "priority" in arguments:
        query = query.filter(part__case__priority__code=arguments["priority"])
    if arguments.get("waiting") == FIRST_SLIDES:
        query = query.filter(cut_again=False)
    elif arguments.get("waiting") == CUTTING_AGAIN:
        query = query.filter(cut_again=True)
    # The page's default order: the case's priority, its receipt, the part's letter, the block.
    rows, next_offset = page(query.order_by("queue_rank"), arguments["offset"], arguments["limit"])
    return Result(
        [
            {
                "number": row["case_number"],
                "demonstration": row["case_is_demonstration"],
                "priority": row["priority_name"],
                "received_at": _instant(row["received_at"]),
                "block": block_label(row["case_number"], row["designator"], row["number"]),
                "part": row["designator"],
                "cut_again": row["cut_again"],
                "url": context.url("histology:slides", row["case_pk"]),
            }
            for row in rows
        ],
        next_offset=next_offset,
    )


def _may_read_worklist(user):
    """Who has a worklist of their own: an account holding the Pathologist role itself, as the
    Worklist page shows its holder's own cases (signout.views.worklist)."""
    from signout.permissions import can_take

    return can_take(user)


def _worklist_arguments():
    from signout.selectors import GROUPS

    return {
        "group": {
            "type": "string",
            "maxLength": 20,
            "enum": list(GROUPS),
            "description": "Only the cases of this group: ready (ready for review), "
            "further_work (waiting for further work) or histology (still in histology).",
        },
    }


def _worklist(context, arguments):
    from signout.permissions import require_list_reader
    from signout.selectors import GROUPS, worklist_rows

    user = context.user
    require_list_reader(user)
    if not _may_read_worklist(user):
        raise PermissionDenied
    query = worklist_rows(user, user.pk, arguments.get("group"))
    # The page's default order: the group (ready, further work, histology), priority, receipt.
    rows, next_offset = page(query.order_by("queue_rank"), arguments["offset"], arguments["limit"])
    return Result(
        [
            {
                "number": row["case_number"],
                "demonstration": row["case_is_demonstration"],
                "case_type": row["type_name"],
                "group": tuple(GROUPS.values())[row["group_rank"]],
                "stage": status.label_of(row["status"]),
                "priority": row["priority_name"],
                "received_at": _instant(row["received"]),
                "patient_number": row["patient_number"],
                "sex": row["sex_label"] or "",
                "age_range": age_range(row["age_range_upper_years"], row["age_estimated"]),
                "url": context.url("signout:case", row["case_pk"]),
            }
            for row in rows
        ],
        next_offset=next_offset,
    )


def _case_fields(**extra):
    return {
        "number": Field("Case number", CASE),
        "demonstration": Field("Demonstration record", CASE, "boolean"),
        "case_type": Field("Case type", CASE),
        "stage": Field("Stage", CASE),
        "priority": Field("Priority", CASE),
        "received_at": Field("Received", CASE),
        "collected_on": Field("Collection date", CASE),
        "patient_number": Field("Patient number", CASE),
        "sex": Field("Sex", CASE),
        "age_range": Field("Age range at collection", CASE),
        "assigned_pathologist": Field("Assigned pathologist", CASE, nullable=True),
        **extra,
        "url": Field("Page in the application", CASE),
    }


TOOLS = (
    Tool(
        "find_cases",
        "Find cases",
        "Find cases by number, the submitter's exact reference, case type, stage, priority, "
        "assignment and the days received, newest received first. Each row is patient "
        "information: the case number with its dates, the patient number, sex and age range.",
        _find_arguments,
        _case_fields(),
        _find,
        many=True,
        order="newest received first",
        case_work=True,
    ),
    Tool(
        "open_case",
        "Open a case",
        "Open one case by its number: its details, the patient number, sex and age range, its "
        "parts by letter, procedure and fixative (or the specimen type of a clinical case), its "
        "blocks, its slides with their stains and "
        "states, its assigned pathologist and its report versions. A cancelled case comes with "
        "its details and parts only: its blocks, slides and report versions are not read, as in "
        "the application. Patient information; opening a case is recorded as a read of it.",
        {"case_number": NUMBER},
        _case_fields(
            parts=Field(
                "Parts",
                CASE,
                "rows",
                fields={
                    "letter": Field("Letter", CASE),
                    "specimen_type": Field("Specimen type", CASE),
                    "procedure": Field("Procedure", CASE),
                    "fixative": Field("Fixative", CASE),
                },
            ),
            blocks=Field(
                "Blocks",
                CASE,
                "rows",
                fields={
                    "label": Field("Block", CASE),
                    "part": Field("Part", CASE),
                    "withdrawn": Field("Withdrawn", CASE, "boolean"),
                },
            ),
            slides=Field(
                "Slides",
                CASE,
                "rows",
                fields={
                    "label": Field("Slide", CASE),
                    "part": Field("Part", CASE),
                    "block": Field("Block", CASE, nullable=True),
                    "kind": Field("Kind", CASE),
                    "stain": Field("Stain", CASE),
                    "state": Field("State", CASE),
                },
            ),
            report_versions=Field(
                "Report versions",
                CASE,
                "rows",
                fields={
                    "number": Field("Version", CASE),
                    "kind": Field("Kind", CASE),
                    "signed_at": Field("Signed", CASE),
                    "latest": Field("Latest", CASE, "boolean"),
                    "replaced_by": Field("Replaced by", CASE, nullable=True),
                    "url": Field("Page in the application", CASE),
                },
            ),
        ),
        _open,
        required=("case_number",),
        case_work=True,
    ),
    Tool(
        "grossing_queue",
        "Read the grossing queue",
        "Read the Grossing queue: open cases with a part still to gross, by priority and then "
        "oldest received first, as the page lists them, optionally only one case type or "
        "priority. Each row is patient information: the case number with its receipt, the number "
        "of parts to gross and whether a requisition hold stops the case.",
        _grossing_arguments,
        {
            "number": Field("Case number", CASE),
            "demonstration": Field("Demonstration record", CASE, "boolean"),
            "case_type": Field("Case type", CASE),
            "priority": Field("Priority", CASE),
            "received_at": Field("Received", CASE),
            "parts_to_gross": Field("Parts to gross", CASE, "integer"),
            "on_hold": Field("On hold", CASE, "boolean"),
            "url": Field("Page in the application", CASE),
        },
        _grossing,
        many=True,
        order="priority, then oldest received first",
        case_work=True,
    ),
    Tool(
        "microtomy_queue",
        "Read the microtomy queue",
        "Read the Microtomy queue: blocks of open cases needing new slides or a rejected slide "
        "cut again, by the case's priority, then oldest received first, then "
        "part and block, as the page lists them, optionally only one priority or what they "
        "wait for. Each row is patient information: the case number with its receipt and the "
        "block.",
        _microtomy_arguments,
        {
            "number": Field("Case number", CASE),
            "demonstration": Field("Demonstration record", CASE, "boolean"),
            "priority": Field("Priority", CASE),
            "received_at": Field("Received", CASE),
            "block": Field("Block", CASE),
            "part": Field("Part", CASE),
            "cut_again": Field("Slide to cut again", CASE, "boolean"),
            "url": Field("Page in the application", CASE),
        },
        _microtomy,
        many=True,
        order="priority, then oldest received first, then part and block",
        case_work=True,
    ),
    Tool(
        "read_worklist",
        "Read your worklist",
        "Read your Worklist: the open cases assigned to you now, ready for review first, then "
        "waiting for further work, then still in histology, each by priority and then oldest "
        "received first, as the page lists them. Only for an account that holds the Pathologist "
        "role. Each row is patient information: the case number with its receipt, the patient "
        "number, sex and age range.",
        _worklist_arguments,
        {
            "number": Field("Case number", CASE),
            "demonstration": Field("Demonstration record", CASE, "boolean"),
            "case_type": Field("Case type", CASE),
            "group": Field("Group", CASE),
            "stage": Field("Stage", CASE),
            "priority": Field("Priority", CASE),
            "received_at": Field("Received", CASE),
            "patient_number": Field("Patient number", CASE),
            "sex": Field("Sex", CASE),
            "age_range": Field("Age range at collection", CASE),
            "url": Field("Page in the application", CASE),
        },
        _worklist,
        many=True,
        order="group, then priority, then oldest received first",
        case_work=True,
        allowed=_may_read_worklist,
    ),
    Tool(
        "read_case_text",
        "Read a case's clinical text",
        "Read the clinical text of one case by its number: the clinical history and clinical "
        "diagnosis from the requisition, and each part's site and gross description. Only one "
        "case at a time, never in a list. A cancelled case comes without gross descriptions, as "
        "in the application. Patient information; reading it is recorded as a read of the case.",
        {"case_number": NUMBER},
        {
            "number": Field("Case number", CASE),
            "clinical_history": Field("Clinical history", TEXT),
            "clinical_diagnosis": Field("Clinical diagnosis", TEXT),
            "parts": Field(
                "Parts",
                TEXT,
                "rows",
                fields={
                    "letter": Field("Letter", TEXT),
                    "site": Field("Site", TEXT),
                    "gross_description": Field("Gross description", TEXT, nullable=True),
                },
            ),
            "url": Field("Page in the application", CASE),
        },
        _text,
        required=("case_number",),
        case_work=True,
        clinical_text=True,
    ),
)
