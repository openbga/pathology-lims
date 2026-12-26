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

Clinical tests: a clinical case type, six sections, specimen types and units under ordinary names,
and a few tests with numeric, choice and text result fields, one of them changed once and one
retired. Some numbers have reference intervals, by sex and age or for every patient, whose source
says they are invented. All demonstration values; the software ships none. Added only while the
laboratory has none of these sections, specimen types, units or tests.
"""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from core import demo
from core.models import Lab

from .clinical_tests import add_field, create_test, update_field, update_test
from .models import (
    MARKER_KINDS,
    CaseKind,
    CaseType,
    ClinicalSection,
    ClinicalTest,
    Fixative,
    MarkerChoice,
    MarkerPanel,
    Priority,
    Procedure,
    ReportTemplate,
    ResultKind,
    SexValue,
    SpecimenType,
    Stain,
    StainKind,
    TurnaroundTarget,
    Unit,
    WorkingCalendar,
)
from .reference_intervals import add_interval, retire_interval
from .report_templates import Condition, Item, Kind, Option, Section, create_template
from .selectors import current_revision
from .services import (
    MARKS,
    create_case_type,
    create_clinical_section,
    create_fixative,
    create_marker_choice,
    create_marker_panel,
    create_priority,
    create_procedure,
    create_specimen_type,
    create_stain,
    create_unit,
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
    _seed_clinical(ctx, actor)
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


# Demonstration values: the case type and the clinical test catalog of the synthetic laboratory.
CLINICAL_CASE_TYPE = {
    "code": "CLIN",
    "name": "Clinical laboratory",
    "kind": CaseKind.CLINICAL,
    "prefix": "L",
}
SECTIONS = (
    ("CHEM", "Chemistry"),
    ("HEME", "Hematology"),
    ("COAG", "Coagulation"),
    ("UA", "Urinalysis"),
    ("MICRO", "Microbiology"),
    ("SERO", "Serology"),
)
SPECIMEN_TYPES = (
    ("SERUM", "Serum", "Gel separator tube"),
    ("WB-EDTA", "EDTA whole blood", "Lavender-top tube"),
    ("PL-CIT", "Citrated plasma", "Light-blue-top tube"),
    ("PL-HEP", "Heparin plasma", "Green-top tube"),
    ("URINE", "Urine", "Sterile cup"),
)
UNITS = (
    ("MMOL-L", "Millimoles per liter", "mmol/L"),
    ("G-L", "Grams per liter", "g/L"),
    ("E9-L", "Billions per liter", "10⁹/L"),
    ("SEC", "Seconds", "s"),
    ("MM-H", "Millimeters per hour", "mm/h"),
)
AMOUNTS = ("Negative", "Trace", "1+", "2+", "3+")
# (code, name, section, specimen types, ((code, name, type, unit, decimal places, choices), ...))
CLINICAL_TESTS = (
    (
        "GLU",
        "Glucose",
        "CHEM",
        ("SERUM", "PL-HEP"),
        (("GLU", "Glucose", "numeric", "MMOL-L", 1, ()),),
    ),
    (
        "CBC",
        "Complete blood count",
        "HEME",
        ("WB-EDTA",),
        (
            ("WBC", "White blood cells", "numeric", "E9-L", 1, ()),
            ("HGB", "Hemoglobin", "numeric", "G-L", 0, ()),
            ("PLT", "Platelets", "numeric", "E9-L", 0, ()),
            ("SMEAR", "Smear comment", "text", None, None, ()),
        ),
    ),
    (
        "PT",
        "Prothrombin time",
        "COAG",
        ("PL-CIT",),
        (
            ("PT", "Prothrombin time", "numeric", "SEC", 1, ()),
            ("INR", "International normalized ratio", "numeric", None, 1, ()),
        ),
    ),
    (
        "UA",
        "Urinalysis",
        "UA",
        ("URINE",),
        (
            ("COLOR", "Color", "choice", None, None, ("Colorless", "Yellow", "Amber", "Red")),
            ("UGLU", "Glucose", "choice", None, None, AMOUNTS),
            ("UPRO", "Protein", "choice", None, None, AMOUNTS),
        ),
    ),
    (
        "URCX",
        "Urine culture",
        "MICRO",
        ("URINE",),
        (
            ("GROWTH", "Growth", "choice", None, None, ("No growth", "Growth")),
            ("ORG", "Organisms", "text", None, None, ()),
        ),
    ),
    (
        "RUB-G",
        "Rubella IgG",
        "SERO",
        ("SERUM",),
        (("RUB-G", "Rubella IgG", "choice", None, None, ("Nonreactive", "Reactive")),),
    ),
    (
        "ESR",
        "Erythrocyte sedimentation rate (old method)",
        "HEME",
        ("WB-EDTA",),
        (("ESR", "Sedimentation rate", "numeric", "MM-H", 0, ()),),
    ),
)
# (test, result field, sex, from age, under age, lower limit, upper limit). Invented, as the source
# each is saved with says.
INVENTED = "Invented for the demonstration. Not for patient care."
INTERVALS = (
    ("GLU", "GLU", None, None, None, "4.0", "6.0"),
    ("CBC", "WBC", None, None, (1, "months"), "8.0", "20.0"),
    ("CBC", "WBC", None, (1, "months"), (18, "years"), "5.0", "14.0"),
    ("CBC", "WBC", None, (18, "years"), None, "4.0", "10.0"),
    ("CBC", "HGB", None, None, (18, "years"), "100", "160"),
    ("CBC", "HGB", "F", (18, "years"), None, "115", "155"),
    ("CBC", "HGB", "M", (18, "years"), None, "130", "170"),
    ("CBC", "PLT", None, None, None, "150", "400"),
    ("PT", "PT", None, None, None, "10.0", "13.0"),
    ("PT", "INR", None, None, None, None, "1.2"),
)


def _seed_interval(field, sex, age_from, age_under, low, high, by):
    (start, start_unit), (end, end_unit) = age_from or (None, ""), age_under or (None, "")
    return add_interval(
        field_id=field.pk,
        expected_revision=field.revision,
        sex=sex,
        age_from=start,
        age_from_unit=start_unit,
        age_under=end,
        age_under_unit=end_unit,
        low=low and Decimal(low),
        high=high and Decimal(high),
        source=INVENTED,
        **by,
    )


def _seed_clinical(ctx, actor):
    """Every record or none, and none beside records of the laboratory's own."""
    if any(m.objects.exists() for m in (ClinicalSection, SpecimenType, Unit, ClinicalTest)):
        return
    by = {"actor": actor, "reason": REASON}
    try:
        with transaction.atomic():
            sections = {
                code: create_clinical_section(code=code, name=name, **by) for code, name in SECTIONS
            }
            types = {
                code: create_specimen_type(code=code, name=name, container=container, **by)
                for code, name, container in SPECIMEN_TYPES
            }
            units = {
                code: create_unit(code=code, name=name, symbol=symbol, **by)
                for code, name, symbol in UNITS
            }
            create_case_type(**CLINICAL_CASE_TYPE, **by)
            tests, fields = {}, {}
            for code, name, section, accepted, lines in CLINICAL_TESTS:
                tests[code] = create_test(
                    code=code,
                    name=name,
                    section=sections[section],
                    specimen_types=[types[key] for key in accepted],
                    **by,
                )
                for field_code, field_name, kind, unit, decimals, choices in lines:
                    fields[code, field_code] = add_field(
                        test_id=tests[code].pk,
                        code=field_code,
                        name=field_name,
                        kind=ResultKind(kind),
                        unit=units.get(unit),
                        decimals=decimals,
                        choices=choices,
                        **by,
                    )
            serology = fields["RUB-G", "RUB-G"]
            update_field(
                actor=actor,
                field_id=serology.pk,
                expected_revision=serology.revision,
                reason="Demonstration seed: borderline results are reported",
                choices=["Nonreactive", "Equivocal", "Reactive"],
            )
            update_test(
                actor=actor,
                test_id=tests["ESR"].pk,
                expected_revision=tests["ESR"].revision,
                reason="Demonstration seed: sent out instead",
                is_active=False,
            )
            earlier = _seed_interval(fields["PT", "PT"], None, None, None, "11.0", "14.0", by)
            retire_interval(
                actor=actor,
                interval_id=earlier.pk,
                reason="Demonstration seed: replaced after a new study",
            )
            sexes = {
                row.code: row
                for row in SexValue.objects.filter(is_active=True, means_unknown=False)
            }
            for test, field, sex, *limits in INTERVALS:
                if sex is None or sex in sexes:
                    _seed_interval(fields[test, field], sexes.get(sex), *limits, by)
    except ValidationError, PermissionDenied:
        _say(ctx, "Clinical tests: left out the demonstration tests the setup refused.")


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
