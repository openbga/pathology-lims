"""Ordering clinical tests on a specimen and cancelling an order: who may, what is refused, what is
kept, and what the database refuses whatever writes it. Synthetic data only."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cases import corrections
from cases.services import accession_case
from cases.tests import issued
from cases.tests.test_clinical_cases import evidence
from catalog.clinical_models import ClinicalTest, SpecimenType
from catalog.clinical_tests import latest_version, update_test
from clinical import services
from clinical.models import ClinicalOrder
from clinical.selectors import offered_tests
from core.models import AuditEvent
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db
WHY = "The requisition asks for another test."


def place(actor, part, *tests):
    return services.order_tests(
        actor=actor, case_id=part.case_id, part_id=part.pk, test_ids=[test.pk for test in tests]
    )


def cancel(actor, order, why=WHY):
    return services.cancel_order(
        actor=actor, case_id=order.part.case_id, order_id=order.pk, reason=why
    )


def retype(actor, part, specimen_type):
    part = type(part).objects.select_related("case", "clinical_specimen").get(pk=part.pk)
    return corrections.correct_part(
        actor=actor,
        case_id=part.case_id,
        part_id=part.pk,
        shown=evidence(actor, part, label=None),
        reason=WHY,
        specimen_type=specimen_type,
    )


def refused(message, call, *args, **kwargs):
    with pytest.raises(ValidationError) as caught, transaction.atomic():
        call(*args, **kwargs)
    assert any(message in text for text in caught.value.messages), caught.value.messages


# --- Ordering -----------------------------------------------------------------------------------


def test_each_test_is_ordered_at_its_current_version(accessioner, specimen, glucose, protein):
    orders = place(accessioner, specimen, protein, glucose)
    assert [order.ordered["name"] for order in orders] == ["Glucose", "Protein"]
    order = orders[0]
    assert order.test_version == latest_version(glucose) and order.ordered_by == accessioner
    event = AuditEvent.objects.get(object_id=str(order.pk), action="clinical_order.placed")
    assert event.actor == accessioner
    assert event.after == {
        "case": specimen.case_id,
        "specimen": "A",
        "test": "GLU",
        "test_version": order.test_version.sequence,
    }


def test_an_order_reads_as_the_test_was_when_ordered(accessioner, supervisor, specimen, glucose):
    (order,) = place(accessioner, specimen, glucose)
    update_test(
        actor=supervisor,
        test_id=glucose.pk,
        expected_revision=glucose.revision,
        reason=WHY,
        name="Glucose, fasting",
    )
    order = ClinicalOrder.objects.get(pk=order.pk)
    assert order.ordered["name"] == "Glucose"
    assert order.test_version.sequence < latest_version(glucose).sequence


def test_only_accessioning_staff_order_and_cancel(
    make_user, accessioner, supervisor, specimen, glucose, protein
):
    (order,) = place(accessioner, specimen, glucose)
    for role in ("pathologist", "histotechnologist", "billing", "cytotechnologist"):
        person = make_user(f"only-{role}", role)
        with pytest.raises(PermissionDenied):
            place(person, specimen, protein)
        with pytest.raises(PermissionDenied):
            cancel(person, order)
    # An account that lost its role after the page was opened.
    accessioner.groups.clear()
    with pytest.raises(PermissionDenied):
        place(type(accessioner).objects.get(pk=accessioner.pk), specimen, protein)
    assert place(supervisor, specimen, protein)


def test_a_portal_account_orders_nothing(make_user, clinic, specimen, glucose):
    person = make_user("portal-person", client=clinic)
    with pytest.raises(PermissionDenied):
        place(person, specimen, glucose)


def test_one_refused_test_orders_none(accessioner, specimen, glucose, protein, make_test, urine):
    culture = make_test("CULT", "Culture", urine)
    empty = make_test("NEW", "New test", specimen.clinical_specimen.specimen_type, result=False)
    ClinicalTest.objects.filter(pk=protein.pk).update(is_active=False)
    for test, message in (
        (culture, "Culture is not performed on Serum."),
        (empty, "New test has no result fields yet."),
        (protein, "Protein is retired."),
    ):
        refused(message, place, accessioner, specimen, glucose, test)
    refused("Choose tests from the list.", place, accessioner, specimen, ClinicalTest(pk=10**9))
    refused("Choose at least one test.", place, accessioner, specimen)
    assert not ClinicalOrder.objects.exists()
    assert list(offered_tests(specimen.pk)) == [glucose]
    place(accessioner, specimen, glucose)
    refused("Glucose is already ordered on this specimen.", place, accessioner, specimen, glucose)
    assert not offered_tests(specimen.pk).exists()


def test_the_specimen_is_one_of_this_clinical_case(
    accessioner, specimen, glucose, accession_args, clinical_args
):
    other = accession_case(actor=accessioner, **clinical_args())
    tissue = accession_case(actor=accessioner, **accession_args())
    args = {"actor": accessioner, "test_ids": [glucose.pk]}
    refused(
        "Choose parts of this case.",
        services.order_tests,
        case_id=other.pk,
        part_id=specimen.pk,
        **args,
    )
    from cases.models import Part

    part = Part.objects.filter(case_id=tissue.pk).first()
    refused(services.SPECIMEN_MISSING, place, accessioner, part, glucose)


def test_a_closed_case_and_a_rejected_specimen_take_no_order(
    accessioner, supervisor, case, specimen, glucose, protein, reason
):
    (order,) = place(accessioner, specimen, glucose)
    issue = raised(accessioner, case, reason, specimen)
    place(accessioner, specimen, protein)  # a hold does not stop an order
    decided(accessioner, issue, "reject")
    cancel(accessioner, order)
    refused("A rejected part takes no new work.", place, accessioner, specimen, glucose)
    held = ClinicalOrder.objects.get(cancelled_at=None)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    refused("This case is closed", place, accessioner, case.parts.get(designator="B"), protein)
    refused("This case is closed", cancel, accessioner, held)


# --- Cancelling ---------------------------------------------------------------------------------


def test_a_cancelled_order_is_kept_and_the_test_can_be_ordered_again(
    accessioner, supervisor, specimen, glucose, clinical_args
):
    (order,) = place(accessioner, specimen, glucose)
    refused("A reason is required.", cancel, accessioner, order, "  ")
    other = accession_case(actor=accessioner, **clinical_args())
    refused(
        services.ORDER_MISSING,
        services.cancel_order,
        actor=accessioner,
        case_id=other.pk,
        order_id=order.pk,
        reason=WHY,
    )
    cancel(supervisor, order)
    order.refresh_from_db()
    assert (order.cancelled_by, order.cancel_reason) == (supervisor, WHY)
    event = AuditEvent.objects.get(action="clinical_order.cancelled")
    assert (event.actor, event.reason, event.before["test"]) == (supervisor, WHY, "GLU")
    refused(services.ORDER_CANCELLED, cancel, accessioner, order)
    (again,) = place(accessioner, specimen, glucose)
    assert ClinicalOrder.objects.count() == 2 and again.cancelled_at is None


# --- The specimen's type ------------------------------------------------------------------------


def test_a_type_correction_waits_for_the_orders_it_would_contradict(
    accessioner, specimen, urine, glucose, protein
):
    order, _kept = place(accessioner, specimen, glucose, protein)
    refused(
        "Tests ordered on this specimen are not performed on Urine, as ordered: Glucose.",
        retype,
        accessioner,
        specimen,
        urine,
    )
    cancel(accessioner, order)
    retype(accessioner, specimen, urine)
    specimen.clinical_specimen.refresh_from_db()
    assert specimen.clinical_specimen.specimen_type == urine
    refused("Glucose is not performed on Urine.", place, accessioner, specimen, glucose)


# --- What the database refuses ------------------------------------------------------------------


def database_refuses(match, change):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        change()


def test_the_database_keeps_an_order_as_placed(
    accessioner, case, specimen, urine, glucose, protein, make_test, accession_args
):
    (order,) = place(accessioner, specimen, glucose)
    row = ClinicalOrder.objects.filter(pk=order.pk)
    now = timezone.now() + timedelta(seconds=1)
    whole = {"cancelled_at": now, "cancelled_by": accessioner, "cancel_reason": WHY}
    never = "never changes"
    database_refuses(never, lambda: row.update(ordered_at=now))
    database_refuses(never, lambda: row.update(part=case.parts.get(designator="B"), **whole))
    database_refuses(never, lambda: row._raw_delete("default"))
    database_refuses("cancelled_whole", lambda: row.update(**{**whole, "cancel_reason": " "}))
    row.update(**whole)
    database_refuses(never, lambda: row.update(cancel_reason="Another reason"))
    database_refuses(never, lambda: row.update(cancelled_at=None))

    empty = make_test("NEW", "New test", specimen.clinical_specimen.specimen_type, result=False)
    tissue = accession_case(actor=accessioner, **accession_args())
    from cases.models import Part

    def add(**changes):
        return ClinicalOrder.objects.create(
            **{
                "part": specimen,
                "test": protein,
                "test_version": latest_version(protein),
                "ordered_by": accessioner,
                **changes,
            }
        )

    database_refuses("its own test", lambda: add(test=glucose))
    database_refuses(
        "has result fields", lambda: add(test=empty, test_version=latest_version(empty))
    )
    accepts = "a type it accepts"
    database_refuses(accepts, lambda: add(part=Part.objects.filter(case_id=tissue.pk).first()))
    database_refuses(
        accepts,
        lambda: add(
            part=case.parts.get(designator="B"), test=glucose, test_version=latest_version(glucose)
        ),
    )
    database_refuses("placed open", lambda: add(**whole))
    add()
    database_refuses("clinical_order_one_open", add)


def test_the_database_keeps_a_specimen_type_its_orders_accept(accessioner, specimen, glucose):
    """A correction that names the type is recorded, as the rule of cases.0008 asks."""
    from cases.models import CaseCorrection, ClinicalSpecimen

    plasma = SpecimenType.objects.create(code="PLASMA", name="Plasma")
    place(accessioner, specimen, glucose)

    def change():
        CaseCorrection.objects.create(
            case_id=specimen.case_id,
            part=specimen,
            kind="part",
            fields=["specimen_type"],
            reason=WHY,
            recorded_by=accessioner,
            recorded_at=timezone.now(),
            sequence=1,
        )
        ClinicalSpecimen.objects.filter(pk=specimen.pk).update(specimen_type=plasma)

    database_refuses("not performed on that type", change)


def test_the_database_takes_no_order_on_a_rejected_specimen_or_a_cancelled_case(
    accessioner, supervisor, case, specimen, protein, reason
):
    def add(part):
        ClinicalOrder.objects.create(
            part=part, test=protein, test_version=latest_version(protein), ordered_by=accessioner
        )

    issue = raised(accessioner, case, reason, specimen)
    decided(accessioner, issue, "reject")
    database_refuses("take no test order", lambda: add(specimen))
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    database_refuses("take no test order", lambda: add(case.parts.get(designator="B")))


def test_the_rules_are_reversed_and_applied_again_while_no_order_exists(
    accessioner, specimen, glucose
):
    from importlib import import_module

    rules = import_module("clinical.migrations.0002_database_rules")
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(rules.REVERSE)
        cursor.execute(rules.CREATE)
    (order,) = place(accessioner, specimen, glucose)
    row = ClinicalOrder.objects.filter(pk=order.pk)
    database_refuses("never changes", lambda: row._raw_delete("default"))


def test_reversing_the_rules_is_refused_once_an_order_exists(accessioner, specimen, glucose):
    from importlib import import_module

    rules = import_module("clinical.migrations.0002_database_rules")
    place(accessioner, specimen, glucose)
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(rules.REVERSE)
