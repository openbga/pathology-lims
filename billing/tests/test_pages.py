"""The case page's Bill-to and coverage panel, the Bill-to and coverage page, the case list's
Bill-to party filter and Billing's dashboard figure."""

import html

import pytest
from django.urls import reverse

from billing import services
from billing.models import BillingDetails
from cases.dashboard import FIGURES
from cases.tests.conftest import PASSWORD
from cases.tests.issued import cancel_case
from core.dashboards import Reading
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule

pytestmark = pytest.mark.django_db

MEMBER = "ZZMBR-77"
SUBSCRIBER = "Qqsubscriber Example"
AUTHORIZATION = "ZZAUTH-5"
FORM = {
    "expected_revision": "0",
    "bill_to": "payer",
    "bill_to_other": "",
    "payer": "Synthetic Health Plan",
    "member_number": MEMBER,
    "group_number": "GRP-1",
    "subscriber_name": SUBSCRIBER,
    "subscriber_relationship": "Self",
    "effective_from": "2026-01-01",
    "effective_to": "",
    "secondary_payer": "",
    "secondary_member_number": "",
    "secondary_group_number": "",
    "secondary_subscriber_name": "",
    "secondary_subscriber_relationship": "",
    "secondary_effective_from": "",
    "secondary_effective_to": "",
    "authorization_reference": AUTHORIZATION,
    "reason": "",
}
MARKED_VALUES = (MEMBER, SUBSCRIBER, AUTHORIZATION)


def page(case):
    return reverse("billing:details", args=[case.pk])


def detail(case):
    return reverse("cases:detail", args=[case.pk])


def text(response):
    return html.unescape(response.content.decode())


def panel(response):
    [shown] = [
        extra["panel"]
        for extra in response.context["case_panels"]
        if extra["template"] == "billing/_case_panel.html"
    ]
    return shown


def revealed(account):
    return AccessRecord.objects.filter(
        kind=AccessKind.REVEALED, object_type="billing.billingdetails", account=account
    )


def recorded(viewer_biller, case, **data):
    return services.record_details(
        actor=viewer_biller,
        case_id=case.pk,
        expected_revision=0,
        **{
            "bill_to": "payer",
            "payer": "Synthetic Health Plan",
            "member_number": MEMBER,
            "subscriber_name": SUBSCRIBER,
            "authorization_reference": AUTHORIZATION,
            **data,
        },
    )


def test_billing_records_details_with_patient_information_as_a_reveal(client, viewer_biller, case):
    client.force_login(viewer_biller)
    response = client.get(page(case))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert "member_number" in response.context["form"].fields
    assert not revealed(viewer_biller).exists()  # nothing recorded yet: nothing to reveal
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).exists()

    response = client.post(page(case), FORM)
    assert response.status_code == 302 and response["Location"] == detail(case)
    details = BillingDetails.objects.get()
    assert details.member_number == MEMBER and details.effective_from.isoformat() == "2026-01-01"
    [event] = AuditEvent.objects.filter(action="billingdetails.recorded")
    assert not any(value in str(event.after) for value in MARKED_VALUES)

    response = client.get(page(case))
    assert all(value in text(response) for value in MARKED_VALUES)
    assert revealed(viewer_biller).count() == 1
    assert revealed(viewer_biller).get().patient_at_read_id == case.patient_id
    assert "Details recorded" in text(response)


def test_a_change_needs_a_reason_and_keeps_the_typing(client, viewer_biller, case):
    recorded(viewer_biller, case)
    client.force_login(viewer_biller)
    form = {**FORM, "expected_revision": "1", "payer": "Synthetic Second Plan"}
    response = client.post(page(case), form)
    assert response.status_code == 200
    assert response.context["form"].errors["reason"] == ["A reason is required."]
    assert "Synthetic Second Plan" in text(response)
    response = client.post(page(case), {**form, "reason": "New card"})
    assert response.status_code == 302
    assert BillingDetails.objects.get().payer == "Synthetic Second Plan"
    response = client.get(page(case))
    assert "Details changed" in text(response) and "New card" in text(response)


def test_a_stale_form_is_refused_and_keeps_the_typing(client, viewer_biller, biller, case):
    recorded(viewer_biller, case)
    client.force_login(viewer_biller)
    stale = {**FORM, "expected_revision": "1", "payer": "Typed plan", "reason": "Card"}
    services.record_details(
        actor=biller, case_id=case.pk, expected_revision=1, reason="Client pays", bill_to="client"
    )
    response = client.post(page(case), stale)
    assert response.status_code == 200
    assert services.CHANGED in response.context["form"].non_field_errors()
    assert "Typed plan" in text(response)
    assert BillingDetails.objects.get().payer == "Synthetic Health Plan"
    # Refused by its own checks too: the page still says the details changed meanwhile.
    response = client.post(page(case), {**stale, "reason": ""})
    assert services.CHANGED in response.context["form"].non_field_errors()


def test_without_the_capability_billing_sees_no_patient_information(
    client, biller, viewer_biller, case
):
    recorded(viewer_biller, case)
    client.force_login(biller)
    response = client.get(page(case))
    body = text(response)
    assert response.status_code == 200
    assert not any(value in body for value in MARKED_VALUES)
    assert "member_number" not in response.context["form"].fields
    assert "Member number: recorded" in body and "Group number" in body
    assert not revealed(biller).exists()
    form = {
        name: value
        for name, value in FORM.items()
        if name
        not in {
            "member_number",
            "subscriber_name",
            "subscriber_relationship",
            "secondary_member_number",
            "secondary_subscriber_name",
            "secondary_subscriber_relationship",
            "authorization_reference",
        }
    }
    response = client.post(
        page(case), {**form, "expected_revision": "1", "bill_to": "client", "reason": "Client"}
    )
    assert response.status_code == 302
    details = BillingDetails.objects.get()
    assert details.bill_to == "client" and details.member_number == MEMBER
    # A member number posted anyway is not on the form: it is ignored, never saved.
    response = client.post(
        page(case),
        {**form, "expected_revision": "2", "member_number": "ZZMBR-0", "reason": "Patient"},
    )
    assert response.status_code == 302
    assert BillingDetails.objects.get().member_number == MEMBER


def test_other_roles_and_portal_accounts_are_refused(
    client, case, pathologist, supervisor, accessioner, portal_user
):
    assert client.get(page(case)).status_code == 302  # to sign in
    for account in (pathologist, supervisor, accessioner, portal_user):
        client.force_login(account)
        assert client.get(page(case)).status_code == 403
        assert client.post(page(case), FORM).status_code == 403
    assert not BillingDetails.objects.exists()


def test_a_missing_case_is_not_found(client, biller, case):
    client.force_login(biller)
    assert client.get(reverse("billing:details", args=[case.pk + 1000])).status_code == 404


def test_a_cancelled_case_shows_its_details_without_a_form(
    client, biller, viewer_biller, supervisor, case
):
    recorded(viewer_biller, case)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Received in error")
    client.force_login(viewer_biller)
    response = client.get(page(case))
    assert response.status_code == 200 and response.context["form"] is None
    assert "This case is cancelled" in text(response)
    assert not any(value in text(response) for value in MARKED_VALUES)
    assert not revealed(viewer_biller).exists()
    response = client.post(page(case), {**FORM, "expected_revision": "1", "reason": "Patient"})
    assert response.status_code == 200 and "This case is cancelled" in text(response)
    assert BillingDetails.objects.get().revision == 1
    response = client.get(detail(case))
    assert panel(response).recorded and not panel(response).can_change


@pytest.mark.confirmation
def test_with_the_rule_on_opening_recorded_details_asks_first(client, make_user, case):
    holder = make_user("biller-confirming", "billing", grant=True)
    recorded(holder, case)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    response = client.post(
        reverse("account_login"), {"login": holder.username, "password": PASSWORD}
    )
    assert response.status_code == 302
    response = client.get(page(case))
    assert response.status_code == 302
    assert response["Location"].startswith("/account/confirm-reveal/")
    assert not revealed(holder).exists()


def test_the_case_panel_says_whether_details_exist_and_billing_reads_the_party(
    client, biller, viewer_biller, pathologist, case
):
    client.force_login(pathologist)
    response = client.get(detail(case))
    assert not panel(response).recorded
    assert "No bill-to or coverage details recorded." in text(response)
    client.force_login(biller)
    response = client.get(detail(case))
    assert panel(response).can_change and "Record details" in text(response)

    recorded(viewer_biller, case)
    client.force_login(pathologist)
    response = client.get(detail(case))
    shown = panel(response)
    assert shown.recorded and not shown.can_change and shown.payer == ""
    assert "Synthetic Health Plan" not in text(response)
    assert page(case) not in text(response)
    client.force_login(biller)
    response = client.get(detail(case))
    shown = panel(response)
    assert shown.bill_to == "Payer" and shown.payer == "Synthetic Health Plan"
    assert "Change details" in text(response)
    assert not any(value in text(response) for value in MARKED_VALUES)


def test_the_list_filter_and_the_figure_count_cases_without_a_bill_to_party(
    client, biller, viewer_biller, case, accessioner, accession_args
):
    from histology.tests.helpers import accession_case

    second = accession_case(actor=accessioner, **accession_args())
    third = accession_case(actor=accessioner, **accession_args())
    recorded(viewer_biller, case)  # a bill-to party: off the count
    services.record_details(  # coverage without a party: still counted
        actor=biller, case_id=second.pk, expected_revision=0, payer="Synthetic Health Plan"
    )
    client.force_login(biller)
    listed = client.get(reverse("cases:list"), {"status": "open", "bill_to": "none"})
    numbers = {row["case_number"] for row in listed.context["page_obj"].object_list}
    assert numbers == {second.number, third.number}

    figure = FIGURES["cases_without_bill_to"]
    from django.utils import timezone

    reading = Reading(reader=biller, roles=frozenset({"billing"}), now=timezone.now())
    assert figure.rows(reading).count() == 2
    dashboard = client.get(reverse("dashboard"))
    assert "Cases without a bill-to party" in text(dashboard)
    assert "status=open&amp;bill_to=none" in dashboard.content.decode()


def test_a_refused_save_is_drawn_again_with_the_typing_and_reveals_nothing(
    client, viewer_biller, case
):
    recorded(viewer_biller, case)
    client.force_login(viewer_biller)
    response = client.post(page(case), {**FORM, "expected_revision": "1", "member_number": "ZZT-1"})
    assert response.status_code == 200 and "reason" in response.context["form"].errors
    assert "ZZT-1" in text(response) and MEMBER not in text(response)
    assert not revealed(viewer_biller).exists()
    assert AccessRecord.objects.filter(kind=AccessKind.RECORD, object_type="cases.case").exists()


def test_the_history_names_the_fields_that_changed(client, viewer_biller, case):
    recorded(viewer_biller, case)
    services.record_details(
        actor=viewer_biller,
        case_id=case.pk,
        expected_revision=1,
        reason="New card",
        member_number="ZZMBR-78",
        secondary_payer="Synthetic Supplemental Plan",
    )
    client.force_login(viewer_biller)
    body = text(client.get(page(case)))
    assert "Changed: Member number, Secondary payer" in body


def test_a_capability_that_ended_before_the_save_draws_the_form_again(
    client, viewer_biller, case, monkeypatch
):
    from billing import views

    recorded(viewer_biller, case)
    client.force_login(viewer_biller)
    calls = iter([True])  # the form is drawn with the capability; the account then has none
    monkeypatch.setattr(views, "may_view", lambda user: next(calls, False))
    monkeypatch.setattr(services, "may_view", lambda user: False)
    response = client.post(page(case), {**FORM, "expected_revision": "1", "reason": "Card"})
    assert response.status_code == 200
    assert response.context["refused"] == views.CAPABILITY_CHANGED
    assert views.CAPABILITY_CHANGED in text(response)
    assert "member_number" not in response.context["form"].fields
    assert MEMBER not in text(response) and not revealed(viewer_biller).exists()
    assert BillingDetails.objects.get().revision == 1
