"""Demonstration seed for the reference lists (core.seeding): the starter `setup_lab` loads
(catalog.starter), then a few records of the laboratory's own, a retired case type, procedure and
fixative, and a stain and procedure catalog (H&E as the default for new blocks, special stains,
immunohistochemistry, one stain with three revisions and one retired), written through the audited
services as the demonstration's laboratory supervisor, so the lists and their histories look like
a laboratory's that has used them for a while. A newly sealed demonstration also gets an invented
report template about paper shapes.

Each record stands or falls alone (each service call is its own savepoint): one the laboratory's
own edits refuse, or that the seed's account may no longer add (its role taken away, the account
deactivated), is left out and counted. Nothing is changed once it exists: the extra records are
added only when their code is free, a record is retired only by the seed that added it, and a
seeded record takes a list's mark (H&E as the default stain) only while no record has it.

Turnaround: a Monday-to-Friday working week with two holidays and working-day targets for the
case types and priorities the demonstration's cases use, all demonstration values (the software
ships none), so the case lists, the worklist and the dashboards show due dates, Overdue and Due
today. Set only while the laboratory has no working calendar, and a target only while no target
covers its case type and priority.
"""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from core import demo
from core.models import Lab

from .models import (
    MARKER_KINDS,
    CaseKind,
    CaseType,
    Fixative,
    MarkerChoice,
    MarkerPanel,
    Priority,
    Procedure,
    ReportTemplate,
    Stain,
    StainKind,
    TurnaroundTarget,
    WorkingCalendar,
)
from .report_templates import Condition, Item, Kind, Option, Section, create_template
from .selectors import current_revision
from .services import (
    MARKS,
    create_case_type,
    create_fixative,
    create_marker_choice,
    create_marker_panel,
    create_priority,
    create_procedure,
    create_stain,
    update_case_type,
    update_fixative,
    update_procedure,
    update_stain,
)
from .starter import load_starter
from .turnaround import create_target, save_calendar

# The staff account the seed acts as: the role that keeps the reference lists.
SEED_ACTOR = "demo_supervisor"
REASON = "Demonstration seed"

# The laboratory's own records beside the starter: (service, model, values).
EXTRA = (
    (
        create_case_type,
        CaseType,
        {"code": "DERM", "name": "Dermatopathology", "kind": CaseKind.SURGICAL, "prefix": "D"},
    ),
    (
        create_case_type,
        CaseType,
        {
            "code": "REVIEW",
            "name": "Outside slide review",
            "kind": CaseKind.CONSULTATION,
            "prefix": "R",
        },
    ),
    (create_procedure, Procedure, {"code": "SHAVE", "name": "Shave biopsy"}),
    (create_procedure, Procedure, {"code": "ENDO", "name": "Endoscopic biopsy"}),
    (create_procedure, Procedure, {"code": "CURET", "name": "Curettage"}),
    (create_procedure, Procedure, {"code": "WEDGE", "name": "Wedge biopsy (old code)"}),
    (create_fixative, Fixative, {"code": "MICHEL", "name": "Michel's transport medium"}),
    (create_fixative, Fixative, {"code": "BOUIN", "name": "Bouin's solution"}),
    (create_priority, Priority, {"code": "ASAP", "name": "As soon as possible", "position": 25}),
    *(
        (
            create_stain,
            Stain,
            {
                "code": code,
                "name": name,
                "kind": kind,
                "needs_control": control,
                "note": note,
                "is_default": code == "HE",
            },
        )
        for code, name, kind, control, note in (
            ("HE", "Hematoxylin and eosin", StainKind.ROUTINE, False, ""),
            ("PAS", "Periodic acid-Schiff", StainKind.SPECIAL, True, ""),
            ("PASD", "PAS with diastase", StainKind.SPECIAL, True, ""),
            (
                "GMS",
                "Grocott methenamine silver",
                StainKind.SPECIAL,
                True,
                "Demonstration note: allow an extra day; run in the afternoon batch.",
            ),
            ("TRI", "Masson trichrome", StainKind.SPECIAL, True, ""),
            ("IRON", "Iron (Perls)", StainKind.SPECIAL, True, ""),
            ("AFB", "Acid-fast bacilli (Ziehl-Neelsen)", StainKind.SPECIAL, True, ""),
            ("RETIC", "Reticulin", StainKind.SPECIAL, True, ""),
            ("CK7", "Cytokeratin 7", StainKind.IHC, True, ""),
            ("CK20", "Cytokeratin 20", StainKind.IHC, True, ""),
            (
                "KI67",
                "Ki-67",
                StainKind.IHC,
                True,
                "Demonstration note: report the percentage of positive nuclei.",
            ),
            ("P16", "p16", StainKind.IHC, True, ""),
            ("KAPPA-ISH", "Kappa light chain", StainKind.ISH, True, ""),
            (
                "DECAL",
                "Decalcification",
                StainKind.OTHER,
                False,
                "Demonstration note: record the decalcification time on the block.",
            ),
            ("ALCIAN", "Alcian blue (old method)", StainKind.SPECIAL, True, ""),
        )
    ),
)
# (update service, id keyword, model, code, reason): records the seed retires after adding them.
RETIRED = (
    (
        update_case_type,
        "case_type_id",
        CaseType,
        "REVIEW",
        "Demonstration seed: merged into Consultation",
    ),
    (
        update_procedure,
        "procedure_id",
        Procedure,
        "WEDGE",
        "Demonstration seed: replaced by Excision",
    ),
    (update_fixative, "fixative_id", Fixative, "BOUIN", "Demonstration seed: no longer stocked"),
    (update_stain, "stain_id", Stain, "ALCIAN", "Demonstration seed: sent out instead"),
)
# (code, changes, reason): later changes of a stain, so its page shows several revisions.
REVISED = (
    (
        "PAS",
        {"note": "Demonstration note: the control is a kidney section."},
        "Demonstration seed: control tissue named",
    ),
    ("PAS", {"name": "Periodic acid-Schiff (PAS)"}, "Demonstration seed: abbreviation added"),
)


def _say(ctx, message):
    if ctx.stdout is not None:
        ctx.stdout.write(message)


def seed_setup(ctx):
    """Load the starter, then add the laboratory's own records and retire one of each kind."""
    actor = User.objects.get(username=SEED_ACTOR)
    result = load_starter(actor=actor, reason=REASON)
    left_out = len(result.left_out)
    added = {}
    for create, model, values in EXTRA:
        if model.objects.filter(code=values["code"]).exists():
            continue
        mark = MARKS[model][0] if model in MARKS else None
        if mark and values.get(mark) and model.objects.filter(**{mark: True}).exists():
            values = {**values, mark: False}  # the laboratory's own mark stays where it is
        try:
            added[model, values["code"]] = create(actor=actor, reason=REASON, **values)
        except ValidationError, PermissionDenied:
            left_out += 1
    for update, id_name, model, code, reason in RETIRED:
        obj = added.get((model, code))
        if obj is None:
            continue
        try:
            update(
                actor=actor,
                **{id_name: obj.pk},
                expected_revision=obj.revision,
                reason=reason,
                is_active=False,
            )
        except ValidationError, PermissionDenied:
            left_out += 1
    for code, changes, reason in REVISED:
        obj = added.get((Stain, code))
        if obj is None:
            continue
        try:
            added[Stain, code] = update_stain(
                actor=actor,
                stain_id=obj.pk,
                expected_revision=obj.revision,
                reason=reason,
                **changes,
            )
        except ValidationError, PermissionDenied:
            left_out += 1
    if left_out:
        _say(ctx, f"Reference lists: left out {left_out} records the laboratory's lists refuse.")
    ctx.created["catalog"] = added
    _seed_turnaround(ctx, actor)
    if ctx.created.get("staff") and demo.is_sealed(Lab.objects.get()):
        _seed_report_template(ctx, actor, added)


# Demonstration values: the working week, holidays and targets of the synthetic laboratory.
TURNAROUND_REASON = "Demonstration values, invented for the synthetic laboratory"
DEMO_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
# (month, day, name), each in the seed's year and the next.
DEMO_HOLIDAYS = ((1, 1, "New Year's Day"), (12, 31, "Laboratory closure (demonstration)"))
# (case type code, priority code, working days, counted from)
DEMO_TARGETS = (
    ("SURG", "ROUTINE", 2, "received"),
    ("SURG", "RUSH", 1, "received"),
    ("SURG", "STAT", 1, "received"),
    ("SURG", "ASAP", 1, "received"),
    ("DERM", "ROUTINE", 2, "received"),
    ("DERM", "STAT", 1, "received"),
    ("NONGYN", "ROUTINE", 2, "received"),
    ("NONGYN", "STAT", 1, "received"),
    ("GYN", "ROUTINE", 5, "collected"),
    ("CONSULT", "ROUTINE", 5, "received"),
    ("CONSULT", "RUSH", 3, "received"),
)


def _seed_turnaround(ctx, actor):
    """The demonstration's working days and targets, left out where the laboratory has its own."""
    from django.utils import timezone

    left_out = 0
    if not WorkingCalendar.objects.exists():
        year = timezone.localdate().year
        try:
            save_calendar(
                actor=actor,
                expected_revision=0,
                reason=TURNAROUND_REASON,
                weekdays=list(DEMO_WEEKDAYS),
                holidays=[
                    (f"{each}-{month:02d}-{day:02d}", name)
                    for each in (year, year + 1)
                    for month, day, name in DEMO_HOLIDAYS
                ],
            )
        except ValidationError, PermissionDenied:
            left_out += 1
    for type_code, priority_code, days, starts_from in DEMO_TARGETS:
        case_type = CaseType.objects.filter(code=type_code, is_active=True).first()
        priority = Priority.objects.filter(code=priority_code, is_active=True).first()
        if case_type is None or priority is None:
            continue
        if TurnaroundTarget.objects.filter(case_type=case_type, priority=priority).exists():
            continue
        try:
            create_target(
                actor=actor,
                case_type=case_type,
                priority=priority,
                working_days=days,
                starts_from=starts_from,
                reason=TURNAROUND_REASON,
            )
        except ValidationError, PermissionDenied:
            left_out += 1
    if left_out:
        _say(ctx, f"Turnaround: left out {left_out} settings the laboratory's own refuse.")


def _seed_report_template(ctx, actor, added):
    code = "DEMO-PAPER"
    if ReportTemplate.objects.filter(code=code).exists():
        return
    surgical = CaseType.objects.filter(code="SURG", kind=CaseKind.SURGICAL, is_active=True).first()
    if surgical is None:
        _say(ctx, "Reference lists: left out the paper shapes template without Surgical pathology.")
        return

    circle = Option("Circle")
    shape = Item(
        question="What shape is the paper?",
        kind=Kind.SINGLE,
        required=True,
        options=(circle, Option("Triangle"), Option("Rectangle")),
    )
    sections = (
        Section(
            "Shape and colour",
            (
                shape,
                Item(
                    question="What colours appear on the paper?",
                    kind=Kind.MULTIPLE,
                    required=False,
                    options=(Option("Red"), Option("Blue"), Option("Yellow")),
                ),
            ),
        ),
        Section(
            "Measurements and notes",
            (
                Item("How wide is the paper shape?", Kind.NUMBER, True, unit="mm"),
                Item(
                    "What pattern is drawn inside the circle?",
                    Kind.TEXT,
                    True,
                    condition=Condition(shape.key, circle.key),
                ),
                Item("When was the shape made?", Kind.DATE, False),
            ),
        ),
    )
    try:
        added[ReportTemplate, code] = create_template(
            actor=actor,
            code=code,
            name="Demonstration — Paper shapes",
            protocol_name="Paper shapes exercise",
            edition="1",
            case_types={surgical.pk: surgical.revision},
            procedures={},
            sections=sections,
            reason=REASON,
        )
    except ValidationError, PermissionDenied:
        _say(ctx, "Reference lists: left out the paper shapes template the setup refused.")


def seed_records(ctx):
    """Add the examples only alongside this sealed run's new directory and marker stains."""
    if not ctx.created.get("clients") or not demo.is_sealed(Lab.objects.get()):
        return
    added = ctx.created.get("catalog", {})
    markers = {}
    for (model, _), record in added.items():
        if model is Stain and record.kind in MARKER_KINDS:
            markers.setdefault(record.kind, record)
    if not all(kind in markers for kind in MARKER_KINDS):
        return

    actor = User.objects.get(username=SEED_ACTOR)
    left_out = 0
    for position, letter in enumerate(("A", "B"), start=1):
        code = f"DEMO-{letter}"
        try:
            added[MarkerChoice, code] = create_marker_choice(
                actor=actor,
                code=code,
                name=f"Demonstration result {letter}",
                position=position,
                reason=REASON,
            )
        except ValidationError, PermissionDenied:
            left_out += 1

    try:
        added[MarkerPanel, "DEMO-PAIR"] = create_marker_panel(
            actor=actor,
            code="DEMO-PAIR",
            name="Demonstration marker pair",
            member_revision_ids=[current_revision(markers[kind]).pk for kind in MARKER_KINDS],
            reason=REASON,
        )
    except ValidationError, PermissionDenied:
        left_out += 1
    if left_out:
        _say(ctx, f"Reference lists: left out {left_out} marker examples the setup refused.")
