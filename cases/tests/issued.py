"""The correction services (cases.corrections) as a test calls them, for what a page would show.

A service takes the evidence its page was issued with (corrections.issue), never plain claims. Each
wrapper here issues that evidence for the record as it stands now, as a page drawn now would, with
the claims a test gives instead where it gives one (a revision or a patient the page showed before
someone else's change, say), then calls the service. The `*_evidence` functions give the evidence
alone, for a test that calls the service itself. Synthetic data only."""

from cases import corrections
from cases.models import Case, Part
from patients.models import Patient

NOW = object()  # a claim as the record stands now


def _row(model, pk, *fields):
    try:
        return model.objects.filter(pk=pk).values(*fields).first()
    except TypeError, ValueError:
        return None


def case_evidence(actor, case_id, *, form="case", revision=NOW, patient=NOW):
    """The evidence a case's correction (form "case") or cancellation (form "cancel") page drawn
    now would carry for `actor`: the case's revision, its patient and, for a correction, its
    details; `revision` and `patient` instead where given."""
    columns = list(corrections.CASE_COLUMNS)
    row = _row(Case, case_id, "revision", "patient_id", *columns) or {}
    values = None
    if form == "case":
        values = {key: row.get(column) for column, key in corrections.CASE_COLUMNS.items()}
        values.update(
            corrections.case_choices(
                site_id=row.get("site_id"),
                ordering_clinician_id=row.get("ordering_clinician_id"),
                priority_id=row.get("priority_id"),
                received_by_id=row.get("received_by_id"),
            )
        )
    return corrections.issue(
        actor=actor,
        form=form,
        case_id=case_id,
        revision=row.get("revision") if revision is NOW else revision,
        patient=row.get("patient_id") if patient is NOW else patient,
        values=values,
    )


PART_COLUMNS = {
    "site_text": "site_text",
    "laterality": "laterality",
    "procedure_id": "procedure",
    "fixative_id": "fixative",
    "containers": "containers",
    "pieces": "pieces",
    "removed_at": "removed_at",
    "fixed_at": "fixed_at",
}


def part_evidence(
    actor, case_id, part_id, *, revision=NOW, case_revision=NOW, patient=NOW, label=NOW
):
    """The evidence a part's correction page drawn now would carry for `actor`, a holder's (with
    the stored container label, or `label`): the case's revision and patient, the part's revision
    and details; the claims instead where given."""
    case = _row(Case, case_id, "revision", "patient_id") or {}
    part = _row(Part, part_id, "revision", "container_label", *PART_COLUMNS) or {}
    return corrections.issue(
        actor=actor,
        form="part",
        case_id=case_id,
        revision=case.get("revision") if case_revision is NOW else case_revision,
        patient=case.get("patient_id") if patient is NOW else patient,
        part_id=part_id,
        part_revision=part.get("revision") if revision is NOW else revision,
        values={
            **{key: part.get(column) for column, key in PART_COLUMNS.items()},
            **corrections.part_choices(
                procedure_id=part.get("procedure_id"), fixative_id=part.get("fixative_id")
            )[0],
        },
        label=part.get("container_label", "") if label is NOW else label,
    )


def move_evidence(
    actor,
    case_id,
    *,
    to,
    revision=NOW,
    patient=NOW,
    patient_revision=NOW,
    to_revision=NOW,
):
    """The evidence a move's comparison drawn now would carry for `actor`, moving the case to
    patient `to`: the case's revision, its patient and both patients' revisions; the claims
    instead where given."""
    case = _row(Case, case_id, "revision", "patient_id") or {}
    patient = case.get("patient_id") if patient is NOW else patient
    if patient_revision is NOW:
        patient_revision = (_row(Patient, patient, "revision") or {}).get("revision")
    if to_revision is NOW:
        to_revision = (_row(Patient, to, "revision") or {}).get("revision")
    sexes = (
        {
            pk: sex or ""
            for pk, sex in Patient.objects.filter(pk__in=[patient, to]).values_list(
                "pk", "sex__name"
            )
        }
        if type(patient) is int and type(to) is int
        else {}
    )
    return corrections.issue(
        actor=actor,
        form="move",
        values=corrections.move_choices(
            patient_sex=sexes.get(patient, ""), to_sex=sexes.get(to, "")
        ),
        case_id=case_id,
        revision=case.get("revision") if revision is NOW else revision,
        patient=patient,
        patient_revision=patient_revision,
        to=to,
        to_revision=to_revision,
    )


def correct_case(*, actor, case_id, reason, expected_revision=NOW, expected_patient=NOW, **details):
    shown = case_evidence(actor, case_id, revision=expected_revision, patient=expected_patient)
    return corrections.correct_case(
        actor=actor, case_id=case_id, shown=shown, reason=reason, **details
    )


def correct_part(
    *,
    actor,
    case_id,
    part_id,
    reason,
    expected_revision=NOW,
    expected_case_revision=NOW,
    expected_patient=NOW,
    **details,
):
    shown = part_evidence(
        actor,
        case_id,
        part_id,
        revision=expected_revision,
        case_revision=expected_case_revision,
        patient=expected_patient,
    )
    return corrections.correct_part(
        actor=actor, case_id=case_id, part_id=part_id, shown=shown, reason=reason, **details
    )


def cancel_case(*, actor, case_id, reason, expected_revision=NOW, expected_patient=NOW):
    shown = case_evidence(
        actor, case_id, form="cancel", revision=expected_revision, patient=expected_patient
    )
    return corrections.cancel_case(actor=actor, case_id=case_id, shown=shown, reason=reason)


def move_case(
    *,
    actor,
    case_id,
    to_patient,
    reason,
    expected_revision=NOW,
    from_patient=NOW,
    from_revision=NOW,
    to_revision=NOW,
):
    shown = move_evidence(
        actor,
        case_id,
        to=to_patient,
        revision=expected_revision,
        patient=from_patient,
        patient_revision=from_revision,
        to_revision=to_revision,
    )
    return corrections.move_case(actor=actor, case_id=case_id, shown=shown, reason=reason)
