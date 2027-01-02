"""Synthetic accession examples for organizations created by this demonstration run, and two
corrections of them (DEMO_CORRECTIONS): DEMO-REQ-004's clinical history corrected with a reason,
and DEMO-REQ-008 cancelled, so the case's page shows a correction and a cancelled case leaves the
grossing queue."""

import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from catalog.models import CaseKind, CaseType, Fixative, Priority, Procedure
from clients.models import ClinicianAffiliation

from .days import laboratory_date
from .services import accession_receipt


@dataclass(frozen=True)
class DemoPart:
    site: str
    procedure: str
    fixative: str = "NBF"
    laterality: str = ""
    containers: int = 1
    # Where the requisition gives it: how long before receipt the tissue went into fixative.
    fixed_hours_before_receipt: int | None = None


@dataclass(frozen=True)
class DemoCase:
    patient_index: int
    account: str
    case_type: str
    priority: str
    hours_ago: int
    parts: tuple[DemoPart, ...]
    received_via: str = "courier"
    clinical_history: str = "Demonstration requisition."
    clinical_diagnosis: str = ""
    clinician_slot: int = 0
    gynecology: dict | None = None


DEMO_NONGYN_CASE = "DEMO-REQ-018"
DEMO_NONGYN_SOURCE = "Pleural fluid, left"
DEMO_OUTSIDE_MIXED = "DEMO-REQ-007"
DEMO_OUTSIDE_WORDING = {
    DEMO_OUTSIDE_MIXED: "Synthetic outside wording for the soft-tissue example.",
    "DEMO-REQ-020": "Synthetic outside wording for the skin and lymph node example.",
}

# The original twenty cases cover the five active client organizations, five active case types,
# four priorities, eight procedures, five fixatives and four arrival methods. The first three keep
# the exact shapes expected by the grossing, microtomy and browser journeys; the remaining cases
# exercise every filter and workflow queue.
DEMO_CASES = (
    DemoCase(
        patient_index=0,
        account="EXDERM",
        case_type="SURG",
        priority="ROUTINE",
        hours_ago=1,
        parts=(
            DemoPart("Skin, left forearm", "PUNCH", "NBF", "left"),
            DemoPart("Skin, right shoulder", "PUNCH", "NBF", "right"),
        ),
    ),
    DemoCase(
        patient_index=1,
        account="EXGI",
        case_type="SURG",
        priority="RUSH",
        hours_ago=2,
        parts=(
            DemoPart(
                "Gastric antrum", "EXC", "NBF", "not_applicable", fixed_hours_before_receipt=1
            ),
        ),
    ),
    DemoCase(
        patient_index=2,
        account="EXDERM",
        case_type="SURG",
        priority="ROUTINE",
        hours_ago=3,
        parts=(DemoPart("Skin, upper back", "PUNCH", "NBF", "midline"),),
        clinician_slot=1,
    ),
    DemoCase(
        patient_index=3,
        account="EXDERM",
        case_type="DERM",
        priority="STAT",
        hours_ago=4,
        parts=(DemoPart("Skin, left cheek", "SHAVE", "NBF", "left", fixed_hours_before_receipt=2),),
        received_via="hand",
        clinical_history="Demonstration requisition. Rapidly enlarging pigmented lesion.",
        clinical_diagnosis="Pigmented lesion, rule out atypia",
    ),
    DemoCase(
        patient_index=4,
        account="EXCH",
        case_type="SURG",
        priority="ASAP",
        hours_ago=6,
        parts=(
            DemoPart("Colon, ascending polyp", "ENDO", "NBF", "right"),
            DemoPart("Colon, sigmoid polyp", "ENDO", "NBF", "left"),
        ),
        received_via="internal",
        clinical_history="Demonstration requisition. Screening colonoscopy polyps.",
        clinical_diagnosis="Colonic polyps",
    ),
    DemoCase(
        patient_index=5,
        account="EXWHC",
        case_type="GYN",
        priority="ROUTINE",
        hours_ago=8,
        parts=(DemoPart("Cervix, liquid-based cytology", "CURET", "LBC", "not_applicable"),),
        clinical_history="Demonstration requisition. Routine cervical cytology screen.",
        gynecology={
            "preparations": ("liquid_based",),
            "prior_abnormal_reports": "Synthetic requisition mentions a prior abnormal report.",
            "adjunct_tests": "Synthetic request for adjunct marker testing.",
            "other_history": (
                {"label": "Previous report supplied", "value": "Synthetic response. Summary only."},
                {"label": "Additional requisition context", "value": ""},
            ),
        },
    ),
    DemoCase(
        patient_index=6,
        account="EXREF",
        case_type="CONSULT",
        priority="RUSH",
        hours_ago=10,
        parts=(DemoPart("Soft tissue, right thigh", "EXC", "NBF", "right"),),
        received_via="mail",
        clinical_history="Demonstration requisition. Outside consultation on soft-tissue excision.",
        clinical_diagnosis="Subcutaneous nodule",
    ),
    DemoCase(
        patient_index=7,
        account="EXCH",
        case_type="NONGYN",
        priority="STAT",
        hours_ago=12,
        parts=(DemoPart("Thyroid, right lobe", "FNA", "ETOH", "right"),),
        received_via="internal",
        clinical_history=(
            "Demonstration requisition. Ultrasound-guided aspiration of solitary nodule."
        ),
        clinical_diagnosis="Thyroid nodule",
        clinician_slot=1,
    ),
    DemoCase(
        patient_index=8,
        account="EXCH",
        case_type="SURG",
        priority="RUSH",
        hours_ago=16,
        parts=(
            DemoPart("Gallbladder", "RESECT", "NBF", "not_applicable"),
            DemoPart(
                "Cystic duct margin", "EXC", "NBF", "not_applicable", fixed_hours_before_receipt=10
            ),
        ),
        received_via="internal",
        clinical_history="Demonstration requisition. Symptomatic cholelithiasis.",
        clinical_diagnosis="Chronic cholecystitis",
    ),
    DemoCase(
        patient_index=9,
        account="EXGI",
        case_type="SURG",
        priority="ASAP",
        hours_ago=20,
        parts=(
            DemoPart("Duodenum, second portion", "ENDO", "NBF", "not_applicable"),
            DemoPart("Gastric body", "ENDO", "NBF", "not_applicable"),
            DemoPart(
                "Distal esophagus", "ENDO", "NBF", "not_applicable", fixed_hours_before_receipt=1
            ),
        ),
        clinical_history="Demonstration requisition. Upper endoscopy for chronic dyspepsia.",
        clinical_diagnosis="Gastritis and reflux esophagitis",
    ),
    DemoCase(
        patient_index=10,
        account="EXDERM",
        case_type="DERM",
        priority="ROUTINE",
        hours_ago=24,
        parts=(
            DemoPart("Skin, left ear helix", "EXC", "NBF", "left"),
            DemoPart("Skin, right dorsal hand", "PUNCH", "MICHEL", "right"),
        ),
        clinical_history="Demonstration requisition. Crusting papule and perilesional biopsy.",
        clinician_slot=1,
    ),
    DemoCase(
        patient_index=11,
        account="EXDERM",
        case_type="DERM",
        priority="ROUTINE",
        hours_ago=28,
        parts=(DemoPart("Skin, right nasal ala", "SHAVE", "NBF", "right"),),
        clinical_history="Demonstration requisition. Pearly papule on sun-exposed skin.",
        clinical_diagnosis="Rule out basal cell carcinoma",
    ),
    DemoCase(
        patient_index=12,
        account="EXGI",
        case_type="SURG",
        priority="ROUTINE",
        hours_ago=34,
        parts=(
            DemoPart("Cecum, mucosal biopsy", "ENDO", "NBF", "right"),
            DemoPart("Rectum, polyp", "ENDO", "NBF", "midline"),
        ),
        clinical_history="Demonstration requisition. Surveillance colonoscopy.",
    ),
    DemoCase(
        patient_index=13,
        account="EXWHC",
        case_type="SURG",
        priority="RUSH",
        hours_ago=40,
        parts=(DemoPart("Endometrium", "CURET", "NBF", "not_applicable"),),
        clinical_history="Demonstration requisition. Abnormal uterine bleeding.",
        clinical_diagnosis="Endometrial thickening",
    ),
    DemoCase(
        patient_index=14,
        account="EXCH",
        case_type="SURG",
        priority="STAT",
        hours_ago=46,
        parts=(DemoPart("Lymph node, left axillary", "CORE", "FRESH", "left"),),
        received_via="internal",
        clinical_history="Demonstration requisition. Enlarged axillary lymph node.",
        clinical_diagnosis="Lymphadenopathy",
        clinician_slot=1,
    ),
    DemoCase(
        patient_index=0,
        account="EXCH",
        case_type="SURG",
        priority="ASAP",
        hours_ago=52,
        parts=(DemoPart("Liver, right lobe", "CORE", "NBF", "right"),),
        received_via="internal",
        clinical_history="Demonstration requisition. Elevated transaminases, medical liver biopsy.",
        clinical_diagnosis="Chronic hepatitis, stage and grade",
    ),
    DemoCase(
        patient_index=3,
        account="EXCH",
        case_type="SURG",
        priority="ROUTINE",
        hours_ago=58,
        parts=(DemoPart("Lung, left upper lobe", "CORE", "NBF", "left"),),
        received_via="internal",
        clinical_history="Demonstration requisition. Solitary pulmonary nodule on imaging.",
        clinical_diagnosis="Pulmonary mass",
        clinician_slot=1,
    ),
    DemoCase(
        patient_index=7,
        account="EXCH",
        case_type="NONGYN",
        priority="RUSH",
        hours_ago=64,
        parts=(DemoPart(DEMO_NONGYN_SOURCE, "FNA", "LBC", "left"),),
        received_via="internal",
        clinical_history="Demonstration requisition. Recurrent unilateral pleural effusion.",
        clinical_diagnosis="Pleural effusion",
    ),
    DemoCase(
        patient_index=8,
        account="EXCH",
        case_type="SURG",
        priority="ROUTINE",
        hours_ago=70,
        parts=(DemoPart("Iliac crest, bone biopsy", "CORE", "NBF", "right"),),
        received_via="hand",
        clinical_history="Demonstration requisition. Marrow and trabecular bone evaluation.",
    ),
    DemoCase(
        patient_index=10,
        account="EXREF",
        case_type="CONSULT",
        priority="ROUTINE",
        hours_ago=22 * 24,  # The oldest receipt, past the demo case delay limit.
        parts=(
            DemoPart("Skin, mid-back", "EXC", "NBF", "midline"),
            DemoPart("Sentinel lymph node, left", "EXC", "NBF", "left"),
        ),
        received_via="mail",
        clinical_history=(
            "Demonstration requisition. Secondary review of excision and nodal status."
        ),
    ),
)


# Only the first seed of an empty laboratory adds screening work. Keep the original
# numbering, including DEMO-REQ-006 awaiting its first slide.
DEMO_CONFIRMATION = "DEMO-REQ-021"
DEMO_RELEASE = "DEMO-REQ-022"
DEMO_RESCREEN_WAITING = "DEMO-REQ-023"
DEMO_RESCREEN_CHANGED = "DEMO-REQ-024"
DEMO_SCREENING_CASES = {
    DEMO_CONFIRMATION: DemoCase(
        patient_index=10,
        account="EXWHC",
        case_type="GYN",
        priority="RUSH",
        hours_ago=7,
        parts=(DemoPart("Demonstration source A", "CURET", "LBC"),),
        gynecology={"preparations": ("smear",)},
    ),
    DEMO_RELEASE: DemoCase(
        patient_index=14,
        account="EXWHC",
        case_type="GYN",
        priority="ROUTINE",
        hours_ago=5,
        parts=(DemoPart("Demonstration source B", "CURET", "LBC"),),
        gynecology={"preparations": ("liquid_based",)},
    ),
    DEMO_RESCREEN_WAITING: DemoCase(
        patient_index=10,
        account="EXWHC",
        case_type="GYN",
        priority="ROUTINE",
        hours_ago=4,
        parts=(DemoPart("Demonstration source C", "CURET", "LBC"),),
        gynecology={"preparations": ("liquid_based",)},
    ),
    DEMO_RESCREEN_CHANGED: DemoCase(
        patient_index=14,
        account="EXWHC",
        case_type="GYN",
        priority="RUSH",
        hours_ago=3,
        parts=(DemoPart("Demonstration source D", "CURET", "LBC"),),
        gynecology={"preparations": ("smear",)},
    ),
}

# Only the first seed of an empty laboratory adds it, with the referral laboratory its block goes
# to: received 12 days ago, so its send-out is past the demonstration's limit.
DEMO_LATE_SEND_OUT = "DEMO-REQ-025"
DEMO_SEND_OUT_CASES = {
    DEMO_LATE_SEND_OUT: DemoCase(
        patient_index=9,
        account="EXCH",
        case_type="SURG",
        priority="RUSH",
        hours_ago=12 * 24,
        parts=(DemoPart("Soft tissue, right thigh", "CORE", "NBF", "right"),),
        received_via="internal",
        clinical_history="Demonstration requisition. Slowly enlarging deep soft-tissue mass.",
    ),
}


# A demonstration case's own identity, which no visitor can change: its submission id, derived from
# its example's key (DEMO-REQ-005) and fixed by the database once the case is accessioned (cases
# migration 0002). A key is not the case's submitter's reference, which a visitor may correct.
DEMO_NAMESPACE = uuid.UUID("6f1c2d0e-9b4a-5c3e-8d71-2a5e0b9c4f10")


def demo_key(index):
    return f"DEMO-REQ-{index:03d}"


def demo_submission(key):
    """The submission id of the demonstration case seeded as example `key`."""
    return uuid.uuid5(DEMO_NAMESPACE, key)


def demo_cases(keys):
    """{key: Case} of the demonstration cases seeded as examples `keys` (DEMO-REQ-003, ...), found
    by their own identity alone (demo_submission), never by the submitter's reference a visitor may
    have corrected: the one lookup every demonstration seed uses (histology, signout and emergency
    finish only their own examples). A case a release before this one seeded has a random
    submission id: it is no example, and no seed adds anything to it (an example missing here is
    skipped); the daily reset seeds the demonstration again with its examples."""
    from .models import Case

    keys = list(keys)
    seeded = {demo_submission(key): key for key in keys}
    return {
        seeded[case.submission_id]: case
        for case in Case.objects.filter(is_demonstration=True, submission_id__in=list(seeded))
    }


def seeded_by_an_earlier_release():
    """Whether the demonstration's cases were seeded by a release before examples had their own
    identity: it holds demonstration cases and none of them is an example. The seeds then add no
    case and no work to it until the daily reset seeds it again (reset_demo)."""
    from .models import Case

    every = [demo_submission(demo_key(index)) for index in range(1, len(DEMO_CASES) + 1)]
    every.extend(demo_submission(key) for key in (*DEMO_SCREENING_CASES, *DEMO_SEND_OUT_CASES))
    cases = Case.objects.filter(is_demonstration=True)
    return cases.exists() and not cases.filter(submission_id__in=every).exists()


def seed_setup(ctx):
    pass


def seed_records(ctx):
    from .models import Case

    actor = User.objects.filter(username="demo_client_services", is_active=True).first()
    if actor is None:
        return
    if seeded_by_an_earlier_release():
        if ctx.stdout:
            ctx.stdout.write(
                "The demonstration's cases were seeded by an earlier release: no case is added and "
                "none is changed until the demonstration is reset."
            )
        return
    organizations = ctx.created.get("clients", {})
    patients = ctx.created.get("patients", ())
    if not organizations or not patients:
        return
    affiliations = {}
    examples = {demo_key(index): spec for index, spec in enumerate(DEMO_CASES, start=1)}
    examples.update({key: DEMO_SCREENING_CASES[key] for key in ctx.created.get("gynecology", {})})
    if ctx.created.get("referrals"):
        examples.update(DEMO_SEND_OUT_CASES)
    submissions = {key: demo_submission(key) for key in examples}
    existing = set(
        Case.objects.filter(submission_id__in=submissions.values()).values_list(
            "submission_id", flat=True
        )
    )
    for index, (key, spec) in enumerate(examples.items(), start=1):
        submission = submissions[key]
        if submission in existing or spec.patient_index >= len(patients):
            continue
        client = organizations.get(spec.account)
        if client is None:
            continue
        if client.pk not in affiliations:
            affiliations[client.pk] = list(
                ClinicianAffiliation.objects.filter(
                    client=client, is_active=True, clinician__is_active=True
                ).order_by("pk")
            )
        links = affiliations[client.pk]
        link = links[spec.clinician_slot % len(links)] if links else None
        received = timezone.now() - timedelta(hours=spec.hours_ago)
        try:
            case_type = CaseType.objects.get(code=spec.case_type, is_active=True)
            priority = Priority.objects.get(code=spec.priority, is_active=True)
            parts = [
                {
                    "site_text": part.site,
                    "laterality": part.laterality,
                    "procedure": Procedure.objects.get(code=part.procedure, is_active=True),
                    "fixative": Fixative.objects.get(code=part.fixative, is_active=True),
                    "container_label": f"Demo container {number}",
                    "containers": part.containers,
                    **(
                        {"fixed_at": received - timedelta(hours=part.fixed_hours_before_receipt)}
                        if part.fixed_hours_before_receipt is not None
                        else {}
                    ),
                }
                for number, part in enumerate(spec.parts, start=1)
            ]
            site_id = link.site_id if link else None
            outside = {}
            if case_type.kind == CaseKind.CONSULTATION:
                site_id, consultation = _outside_receipt(ctx, actor, key, client, link, parts)
                outside["consultation"] = consultation
            case, created = accession_receipt(
                actor=actor,
                patient=patients[spec.patient_index],
                client=client,
                site=site_id,
                ordering_clinician=link.clinician_id if link else None,
                case_type=case_type,
                priority=priority,
                submitter_reference=key,
                submission_id=submission,
                clinical_history=spec.clinical_history,
                clinical_diagnosis=spec.clinical_diagnosis,
                collected_on=laboratory_date(received),
                received_at=received,
                received_via=spec.received_via,
                demonstration=True,
                parts=parts,
                gynecology=spec.gynecology if case_type.kind == CaseKind.GYN_CYTOLOGY else None,
                **outside,
            )
            if created:
                ctx.created.setdefault("cases", {})[key] = case
        except (
            CaseType.DoesNotExist,
            Fixative.DoesNotExist,
            Priority.DoesNotExist,
            Procedure.DoesNotExist,
            PermissionDenied,
            ValidationError,
        ):
            if ctx.stdout:
                ctx.stdout.write(
                    f"Skipped demonstration case {index}: an accession choice is unavailable."
                )
    _seed_corrections(ctx, actor)


def _outside_receipt(ctx, actor, key, client, link, parts):
    from consultations.models import ReceiptKind
    from consultations.selectors import intake_locations, source_party
    from custody.seed import BENCH

    wording = DEMO_OUTSIDE_WORDING.get(key)
    bench = ctx.created.get("custody", {}).get(BENCH)
    site = client.sites.filter(code="LAB", is_active=True).first()
    if not (wording and bench and link and site):
        raise ValidationError("The demonstration consultation choices are unavailable.")
    location = intake_locations(actor).filter(location_id=bench.pk, revision=bench.revision).first()
    party = source_party(actor, client.pk, site.pk, link.clinician_id)
    if location is None or party is None:
        raise ValidationError("The demonstration consultation choices are unavailable.")

    items = []
    for sequence, part in enumerate(parts, start=1):
        part.pop("containers")
        items.append(
            {
                "key": f"container-{sequence}",
                "part_sequence": sequence,
                "kind": ReceiptKind.TISSUE,
                "marking": part.pop("container_label"),
            }
        )
    if key == DEMO_OUTSIDE_MIXED:
        parts.append({"site_text": "Demonstration outside block and slides"})
        sequence = len(parts)
        items.extend(
            (
                {
                    "key": "outside-block",
                    "part_sequence": sequence,
                    "kind": ReceiptKind.BLOCK,
                    "marking": "Demo outside block 1",
                },
                {
                    "key": "linked-slide",
                    "part_sequence": sequence,
                    "kind": ReceiptKind.SLIDE,
                    "parent_key": "outside-block",
                    "marking": "Demo outside slide 1",
                },
                {
                    "key": "independent-slide",
                    "part_sequence": sequence,
                    "kind": ReceiptKind.SLIDE,
                    "unmarked": True,
                },
            )
        )
    return site.pk, {
        "diagnosis": wording,
        "location_revision": location.pk,
        "party": party,
        "items": items,
    }


# Corrections of cases the grossing queue keeps waiting (histology.seed leaves them untouched):
# (submitter's reference, what is done, reason).
DEMO_CORRECTIONS = (
    (
        "DEMO-REQ-004",
        "history",
        "Demonstration correction: the requisition's second page gave more history.",
    ),
    (
        "DEMO-REQ-008",
        "cancel",
        "Demonstration cancellation: the clinic withdrew the request before grossing.",
    ),
)
CORRECTED_HISTORY = (
    "Demonstration requisition. Corrected from the requisition's second page: lesion present "
    "for three months."
)


def _seed_corrections(ctx, actor):
    """A corrected and a cancelled demonstration case, through the audited services, each in its
    own savepoint, once: a case already corrected or cancelled is left alone."""
    from django.db import transaction

    from .corrections import CASE_COLUMNS, cancel_case, case_choices, correct_case, issue
    from .models import CaseCorrection

    skipped = 0
    cases = demo_cases(reference for reference, _what, _reason in DEMO_CORRECTIONS)
    for reference, what, reason in DEMO_CORRECTIONS:
        case = cases.get(reference)
        if case is None or CaseCorrection.objects.filter(case=case).exists():
            continue
        # The case as this seed read it is what it corrects: its evidence (corrections.issue).
        values = {key: getattr(case, column) for column, key in CASE_COLUMNS.items()}
        values.update(
            case_choices(
                site_id=case.site_id,
                ordering_clinician_id=case.ordering_clinician_id,
                priority_id=case.priority_id,
                received_by_id=case.received_by_id,
            )
        )
        shown = issue(
            actor=actor,
            form="cancel" if what == "cancel" else "case",
            case_id=case.pk,
            revision=case.revision,
            patient=case.patient_id,
            values=None if what == "cancel" else values,
        )
        try:
            with transaction.atomic():
                if what == "cancel":
                    cancel_case(actor=actor, case_id=case.pk, shown=shown, reason=reason)
                else:
                    correct_case(
                        actor=actor,
                        case_id=case.pk,
                        shown=shown,
                        reason=reason,
                        site=case.site_id,
                        ordering_clinician=case.ordering_clinician_id,
                        submitter_reference=case.submitter_reference,
                        priority=case.priority_id,
                        collected_on=case.collected_on,
                        collected_time=case.collected_time,
                        received_at=case.received_at,
                        received_by=case.received_by_id,
                        received_via=case.received_via,
                        clinical_history=CORRECTED_HISTORY,
                        clinical_diagnosis=case.clinical_diagnosis,
                        requisition_codes=case.requisition_codes,
                    )
        except PermissionDenied, ValidationError:
            skipped += 1
    if skipped and ctx.stdout:
        ctx.stdout.write(f"Skipped {skipped} demonstration corrections: the setup refused them.")
