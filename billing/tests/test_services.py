"""Recording a case's bill-to party and coverage details."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from billing import services
from billing.models import BillingDetails
from cases.tests.issued import cancel_case
from core.models import AuditEvent
from core.patient_information import PATIENT_VALUE

pytestmark = pytest.mark.django_db

COVERAGE = {
    "bill_to": "payer",
    "payer": "Synthetic Health Plan",
    "member_number": "ZZMBR-41",
    "group_number": "GRP-7",
    "subscriber_name": "Zzsubscriber Example",
    "subscriber_relationship": "Spouse",
    "effective_from": datetime.date(2026, 1, 1),
    "effective_to": datetime.date(2026, 12, 31),
    "secondary_payer": "Synthetic Supplemental Plan",
    "secondary_member_number": "ZZSEC-9",
    "authorization_reference": "ZZAUTH-3",
}


def record(actor, case, revision=0, reason="", **data):
    return services.record_details(
        actor=actor, case_id=case.pk, expected_revision=revision, reason=reason, **data
    )


def events():
    return list(
        AuditEvent.objects.filter(object_type="billing.billingdetails").order_by(
            "occurred_at", "id"
        )
    )


def test_billing_records_details_and_the_audit_withholds_patient_information(viewer_biller, case):
    details = record(viewer_biller, case, **COVERAGE)
    assert details.revision == 1 and details.recorded_by == viewer_biller
    assert details.member_number == "ZZMBR-41" and details.bill_to_label == "Payer"
    [event] = events()
    assert event.action == "billingdetails.recorded" and event.actor == viewer_biller
    assert event.after["payer"] == "Synthetic Health Plan"
    assert event.after["group_number"] == "GRP-7"
    for name in (
        "member_number",
        "subscriber_name",
        "subscriber_relationship",
        "secondary_member_number",
        "authorization_reference",
    ):
        assert event.after[name] == PATIENT_VALUE
    serialized = str(event.before) + str(event.after)
    assert "ZZ" not in serialized and "Spouse" not in serialized

    changed = record(
        viewer_biller, case, revision=1, reason="Card corrected", member_number="ZZMBR-42"
    )
    assert changed.revision == 2 and changed.member_number == "ZZMBR-42"
    assert changed.payer == "Synthetic Health Plan"  # a field not given keeps its value
    last = events()[-1]
    assert last.action == "billingdetails.changed" and last.reason == "Card corrected"
    assert "ZZMBR" not in str(last.before) + str(last.after)
    # A marked value is withheld on both sides: the event names the field that changed.
    assert last.after["changed"] == ["member_number"]
    assert events()[0].after["changed"] == sorted(COVERAGE)


def test_only_billing_staff_record_details(case, pathologist, supervisor, accessioner, portal_user):
    for actor in (pathologist, supervisor, accessioner, portal_user):
        with pytest.raises(PermissionDenied):
            record(actor, case, bill_to="client")
    assert not BillingDetails.objects.exists()


def test_an_administrator_records_details_through_the_operational_roles(make_user, case):
    admin = make_user("billing-admin", "admin")
    assert record(admin, case, bill_to="client").bill_to == "client"


def test_without_the_capability_patient_information_is_neither_given_nor_changed(
    biller, viewer_biller, case
):
    with pytest.raises(PermissionDenied, match="Can view patient information"):
        record(biller, case, bill_to="payer", member_number="ZZMBR-1")
    record(viewer_biller, case, **COVERAGE)
    details = record(biller, case, revision=1, reason="Client pays", bill_to="client")
    assert details.bill_to == "client" and details.member_number == "ZZMBR-41"
    assert details.changed_by == biller and details.recorded_by == viewer_biller


def test_a_change_needs_a_reason_the_current_revision_and_a_difference(biller, case):
    record(biller, case, bill_to="client")
    with pytest.raises(ValidationError) as refused:
        record(biller, case, revision=1, bill_to="patient")
    assert "reason" in refused.value.message_dict
    with pytest.raises(ValidationError, match="changed"):
        record(biller, case, revision=0, reason="Again", bill_to="patient")
    with pytest.raises(ValidationError, match="Change at least one detail"):
        record(biller, case, revision=1, reason="Same", bill_to="client")
    assert BillingDetails.objects.get().revision == 1


def test_the_first_record_needs_at_least_one_detail(biller, case):
    with pytest.raises(ValidationError, match="at least one detail"):
        record(biller, case, bill_to="", payer="  ")
    assert not BillingDetails.objects.exists()


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"bill_to": "employer"}, "bill_to"),
        ({"bill_to": "other"}, "bill_to_other"),
        ({"bill_to": "other", "bill_to_other": "   "}, "bill_to_other"),
        (
            {
                "effective_from": datetime.date(2026, 5, 2),
                "effective_to": datetime.date(2026, 5, 1),
            },
            "effective_to",
        ),
        (
            {
                "secondary_effective_from": datetime.date(2026, 5, 2),
                "secondary_effective_to": datetime.date(2026, 5, 1),
            },
            "secondary_effective_to",
        ),
        ({"payer": "x" * 201}, "payer"),
        ({"group_number": "x" * 101}, "group_number"),
        ({"effective_from": "2026-05-01"}, "effective_from"),
        ({"payer": "nul\x00"}, "payer"),
    ],
)
def test_invalid_details_are_refused_with_the_field_named(viewer_biller, case, data, field):
    with pytest.raises(ValidationError) as refused:
        record(viewer_biller, case, **data)
    assert field in refused.value.message_dict
    assert not BillingDetails.objects.exists()


def test_other_names_the_party_and_another_choice_clears_it(biller, case):
    details = record(biller, case, bill_to="other", bill_to_other=" Research study ")
    assert details.bill_to_other == "Research study"
    assert details.bill_to_label == "Research study"
    details = record(biller, case, revision=1, reason="Client pays", bill_to="client")
    assert details.bill_to_other == ""


def test_unknown_fields_and_cases_are_refused(biller, case):
    with pytest.raises(TypeError):
        record(biller, case, revision=0, recorded_by=biller)
    with pytest.raises(ValidationError, match="Choose a case"):
        services.record_details(actor=biller, case_id=10**9, expected_revision=0, bill_to="client")
    with pytest.raises(ValidationError, match="revision"):
        services.record_details(actor=biller, case_id=case.pk, expected_revision="1")


def test_a_cancelled_case_takes_no_details(biller, supervisor, case):
    record(biller, case, bill_to="client")
    cancel_case(actor=supervisor, case_id=case.pk, reason="Received in error")
    with pytest.raises(ValidationError, match="cancelled"):
        record(biller, case, revision=1, reason="Patient pays", bill_to="patient")
    assert BillingDetails.objects.get().bill_to == "client"


def test_a_role_taken_away_while_the_change_waits_refuses_it(biller, case, monkeypatch):
    from accounts import acting

    held = acting.hold_actor

    def without_role(actor):
        current = held(actor)
        current.groups.clear()
        return held(actor)

    monkeypatch.setattr(services, "hold_actor", without_role)
    with pytest.raises(PermissionDenied):
        record(biller, case, bill_to="client")
    assert not BillingDetails.objects.exists()
