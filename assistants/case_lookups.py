"""Case work: find cases and open one. Patient information, with or without a name, so these
reach only a connection the person approved for case work, through a registered assistant the
laboratory switched case work on for (assistants.registry).

Each applies the rule of the page that shows the same records: every staff role reads every case
(cases.selectors.case_records), a cancelled one too, and a portal account none. A case the person
may not open answers as no such case. The patient is shown as the pages show it to every reader:
the patient number, sex and the collection-year age range. No marked value, clinical age, container
label or narrative field (clinical history, a part's site, a block's note, a reason) is returned,
and no look-up searches by a name or an identifier. Each case opened is an access record in the
person's capacity, marked with the assistant's connection (core.access.record_assistant_read); a
list is recorded by its count with the call (assistants.models.Activity).
"""

from datetime import datetime, time, timedelta

from django.db.models import OuterRef, Subquery
from django.utils import timezone

from accounts.models import User
from cases import status
from cases.days import laboratory_zone
from cases.models import Case
from cases.selectors import case_facts, case_records, part_rows
from core.access import record_assistant_read
from core.models import AccessKind
from patients.ages import age_range

from .models import Disclosure
from .schema import NESTED_LIMIT, Field, Refusal, Result, Tool, page

CASE = Disclosure.CASE_WORK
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
        query = query.filter(pathologist_id__isnull=True)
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
    facts = case_facts(user, pk, records=True) if pk else None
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
        "parts by letter, procedure and fixative, its blocks, its slides with their stains and "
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
)
