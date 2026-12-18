"""Database guards for the complete gynecologic history and its attributed events."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.acting import holding
from cases.models import Case, Part
from cases.tests.test_correction_services import cancel
from catalog.selectors import current_revision
from catalog.services import create_reason
from core.audit import record_event
from core.models import AuditEvent
from core.signoffs import name_of
from cytology import gynecology
from cytology.gynecology import history_for_case, latest_preparations, record_history
from cytology.models import GynecologyHistory, GynecologyWorkflow
from histology.checking import reject_slide
from histology.models import Slide
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from requisitions.tests.helpers import decided, raised

from .test_gynecology_history import events, form
from .test_gynecology_history import gynecology_case as gynecology_case

pytestmark = pytest.mark.django_db


def initial(actor, case):
    return {
        "case_id": case.pk,
        "case_revision": case.revision,
        "patient_id": case.patient_id,
        "recorded_by_id": actor.pk,
        "recorder": name_of(actor),
        "number": 1,
        "preparations": {str(part.pk): "smear" for part in case.parts.all()},
    }


def refused(values, **changes):
    # The row must fail on insertion, before its deferred audit is checked.
    with pytest.raises(IntegrityError), transaction.atomic():
        GynecologyHistory.objects.create(**(values | changes))


def test_storage_checks_current_case_actor_preparations_and_complete_answers(
    accessioner, gynecology_case, cyto_case, screener, accession_args
):
    case = gynecology_case
    ordinary = accession_case(actor=accessioner, **accession_args())
    for other in (ordinary, cyto_case):
        refused(initial(accessioner, other))
    values = initial(accessioner, case)
    methods = values["preparations"]
    a, b = methods
    for changes in (
        {"recorded_by_id": screener.pk, "recorder": name_of(screener)},
        {"recorder": "Another recorder"},
        {"case_revision": case.revision + 1},
        {"patient_id": case.patient_id + 10},
        {"recorded_at": timezone.now() - timedelta(hours=1)},
        {"number": 2},
        {"reason": "Not a correction"},
        {"treatment": "x" * 2001},
        {"adjunct_tests": "\u00a0"},
        {"preparations": [a, b]},
        {"preparations": {a: "smear"}},
        {"preparations": {**methods, a: None}},
        {"preparations": {**methods, b: ["smear"]}},
        {"preparations": {**methods, b: "cytospin"}},
        {"preparations": {**methods, str(ordinary.parts.get().pk): "smear"}},
        {"preparations": {**methods, "0" + a: "smear"}},
        {"other_history": {"label": "label"}},
        {"other_history": [{"label": "label"}]},
        {"other_history": [{"label": "", "value": "Missing label"}]},
        {"other_history": [{"label": "x", "value": 0}]},
        {"other_history": [{"label": "x", "value": "", "extra": True}]},
        {"other_history": [{"label": "x", "value": "  "}]},
        {"other_history": [{"label": "x" * 121, "value": ""}]},
        {"other_history": [{"label": "x", "value": "A" * 2001}]},
        {"other_history": [{"label": "x", "value": ""}] * 51},
    ):
        refused(values, **changes)
    assert not GynecologyHistory.objects.exists() and not events().exists()


def test_direct_writes_cannot_edit_fork_or_skip_a_revision(accessioner, gynecology_case):
    case = gynecology_case
    first = record_history(**form(accessioner, case), biopsy="Entered")
    proposal = initial(accessioner, case) | {
        "number": 2,
        "previous_id": first.pk,
        "reason": "New answer.",
    }
    for changes in (
        {"biopsy": "Entered"},
        {"previous_id": None},
        {"number": 3},
        {"number": 1},
        {"reason": ""},
        {"reason": "\t "},
    ):
        refused(proposal, **changes)
    with (
        pytest.raises(IntegrityError, match="attributed history"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        GynecologyHistory.objects.create(**proposal)
        cursor.execute("SET CONSTRAINTS cytology_gynecology_audited IMMEDIATE")
    second = record_history(**form(accessioner, case), reason="Remove mistaken answer.")
    refused(proposal, biopsy="Other correction")
    rows = GynecologyHistory.objects.filter(pk=second.pk)
    for operation in (lambda: rows.update(biopsy="Changed"), rows.delete):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            operation()
    assert GynecologyHistory.objects.get(successor=None) == second and events().count() == 2


def test_missing_or_inexact_audit_aborts_the_correction(
    accessioner, gynecology_case, supervisor, monkeypatch
):
    original = record_history(**form(accessioner, gynecology_case))
    data = form(accessioner, gynecology_case)
    for changed in (
        None,
        {"actor": supervisor},
        {"reason": ""},
        {"action": "cytology.gynecology_recorded"},
        {"before": {"previous": original.pk}},
        {"after": {"biopsy": "Different wording"}},
        {"after": {"preparations": {}}},
        {"after": {"extra": True}},
    ):

        def altered(*, changed=changed, **values):
            if changed is None:
                return
            if "after" in changed:
                values["after"].update(changed["after"])
            else:
                values.update(changed)
            return record_event(**values)

        monkeypatch.setattr(gynecology, "record_event", altered)
        with pytest.raises(IntegrityError, match="attributed history"):
            record_history(**data, biopsy="Unknown", reason="New wording.")
    assert GynecologyHistory.objects.get() == original and events().count() == 1


def test_nested_history_failure_rolls_back_the_accession(
    accessioner, gynecology_case, accession_args, monkeypatch
):
    def unavailable(**values):
        raise RuntimeError("Unavailable")

    before = AuditEvent.objects.count()
    monkeypatch.setattr(gynecology, "record_event", unavailable)
    with (
        pytest.raises(RuntimeError, match="Unavailable"),
        transaction.atomic(),
        holding(accessioner),
    ):
        case = accession_case(
            actor=accessioner, **accession_args(case_type=gynecology_case.case_type)
        )
        record_history(**form(accessioner, case))
    assert not Case.objects.filter(pk=case.pk).exists()
    assert not GynecologyWorkflow.objects.filter(case_id=case.pk).exists()
    assert not GynecologyHistory.objects.exists() and AuditEvent.objects.count() == before


def test_new_part_needs_a_method_before_another_revision(accessioner, gynecology_case):
    case = gynecology_case
    first = record_history(**form(accessioner, case))
    old = form(accessioner, case)
    part = case.parts.first()
    added = Part.objects.create(
        case=case,
        created_by=accessioner,
        sequence=3,
        designator="C",
        site_text="Additional source",
        procedure=part.procedure,
        fixative=part.fixative,
    )
    assert added.pk not in latest_preparations(case.pk)[1]
    with pytest.raises(ValidationError) as stale:
        record_history(**old, reason="New part.")
    assert stale.value.code == "stale"
    fresh = form(accessioner, case)
    with pytest.raises(ValidationError, match="preparation"):
        record_history(**(fresh | {"preparations": old["preparations"]}), reason="New part.")
    refused(
        initial(accessioner, case),
        previous_id=first.pk,
        number=2,
        reason="New part.",
        preparations=first.preparations,
        treatment="New wording",
    )
    saved = record_history(**fresh, reason="Added part.")
    assert latest_preparations(case.pk) == (saved.pk, fresh["preparations"])


def test_any_issued_slide_fixes_only_its_part_even_after_rejection(
    accessioner, gynecology_case, he, screener, histotechnologist
):
    case = gynecology_case
    first = record_history(**form(accessioner, case))
    old = form(accessioner, case)
    a, b = case.parts.all()
    slide = Slide.objects.create(
        part=a, kind="smear", number=1, cut_by=screener, stain_revision=current_revision(he)
    )
    with pytest.raises(ValidationError) as stale:
        record_history(**old, biopsy="New answer", reason="A slide was added.")
    assert stale.value.code == "stale"
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=1,
        reason="Recorded in error.",
        to_cut_again=True,
    )
    read = history_for_case(accessioner, case.pk)
    assert read.parts[0].fixed and read.parts[0].has_slides and not read.parts[1].fixed
    data = form(accessioner, case)
    methods = data["preparations"]
    with pytest.raises(ValidationError, match="keeps its preparation"):
        record_history(
            **(data | {"preparations": methods | {a.pk: "liquid_based"}}), reason="Change method."
        )
    refused(
        initial(accessioner, case),
        number=2,
        previous_id=first.pk,
        reason="Change method.",
        preparations=first.preparations | {str(a.pk): "liquid_based"},
    )
    second = record_history(
        **(data | {"preparations": methods | {b.pk: "liquid_based"}}), reason="Correct part B."
    )
    assert second.preparations == {str(a.pk): "smear", str(b.pk): "liquid_based"}


def test_storage_protects_rejected_parts_and_closed_cases(accessioner, gynecology_case, supervisor):
    case = gynecology_case
    first = record_history(**form(accessioner, case))
    a, b = case.parts.all()
    reason = create_reason(actor=supervisor, code="REQUEST", name="Review requested")
    issue = raised(accessioner, case, reason, a)
    decided(accessioner, issue, "reject", reviewed_material=True)
    next_entry = initial(accessioner, case) | {
        "previous_id": first.pk,
        "number": 2,
        "reason": "Another answer.",
        "biopsy": "No",
    }
    refused(next_entry, preparations={str(b.pk): "smear"})
    refused(next_entry, preparations=first.preparations | {str(a.pk): "liquid_based"})
    cancel(accessioner, case)
    case.refresh_from_db()
    refused(next_entry, case_revision=case.revision)


@pytest.mark.parametrize("audit_only", [True, False])
def test_reversal_keeps_history_and_its_access_trail(accessioner, gynecology_case, audit_only):
    guard = import_module("cytology.migrations.0005_gynecology_history").REVERSE_GUARD
    if audit_only:
        AuditEvent.objects.create(
            actor=accessioner,
            object_type="cytology.gynecologyhistory",
            action="cytology.gynecology_recorded",
            object_id="1",
        )
    else:
        record_history(**form(accessioner, gynecology_case))
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply cytology.0005"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_an_old_snapshot_cannot_authorize_history(accessioner, gynecology_case):
    data = form(accessioner, gynecology_case)
    values = initial(accessioner, gynecology_case)
    for error, writer in (
        (ValidationError, lambda: record_history(**data)),
        (IntegrityError, lambda: GynecologyHistory.objects.create(**values)),
    ):
        with pytest.raises(error, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            writer()
    assert not GynecologyHistory.objects.exists() and not events().exists()
