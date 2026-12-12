"""The report copy and manual delivery pages, using synthetic cases and staff."""

import re
import time
from datetime import UTC, date, datetime, timedelta
from html import unescape
from types import SimpleNamespace

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from cases.tests import issued as case_changes
from cases.tests.conftest import PASSWORD
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation
from core.models import AccessRecord, AuditEvent
from patients.services import create_patient, update_patient
from reports import delivery_selectors
from reports.delivery_forms import DeliveryForm
from reports.models import CopyRecipient, CopyWithdrawal, ManualDelivery, ReportDestination
from reports.tests.conftest import IDENTIFIER_VALUE, nothing_signed, sign
from reports.tests.test_delivery import add, affiliation

pytestmark = pytest.mark.django_db

ENDPOINT = "Example handoff desk, level 3"
FAX = "Example fax 001"
REASON = "Corrected the synthetic delivery instruction."


def url(name, *args):
    return reverse(f"reports:{name}", args=args)


def html(page):
    return unescape(page.content.decode())


def seen(page):
    return re.search(r'name="seen" value="([^"]+)"', html(page))[1]


def case_seen(page):
    return re.search(r'name="case_seen" value="([a-f0-9]{64})"', html(page))[1]


def assert_private(page):
    assert page.status_code == 200
    assert "no-store" in page["Cache-Control"]
    for value in ("Zzcasefamily", "Qqcasegiven", IDENTIFIER_VALUE, "Compound melanocytic nevus."):
        assert value not in html(page)
    assert "data-vr-kept-fields=" not in html(page)


def noted(page):
    return AccessRecord.objects.filter(request_ref=page["X-Request-ID"])


@pytest.fixture
def link(other_clinic):
    site = ClientSite.objects.create(client=other_clinic, name="Synthetic Annex")
    clinician = Clinician.objects.create(family_name="Zzrecipient", given_names="Qqcopy")
    return ClinicianAffiliation.objects.create(clinician=clinician, client=other_clinic, site=site)


@pytest.fixture
def issued(link, accessioner, signer, drafted, identified, renderer):
    for method in ("portal", "print", "fax"):
        add(accessioner, drafted, link, method)
    return sign(signer, drafted)


def test_only_keepers_see_links_and_open_pages_or_lookup(
    client, accessioner, supervisor, make_user, billing, signer, issued, drafted, link
):
    portal = make_user("copy-client", "supervisor", client=link.client)
    admin = make_user("copy-admin", "admin")
    dest = ReportDestination.objects.get(method="print")
    copy = CopyRecipient.objects.get(method="portal")
    record = url("delivery_record", issued.number, dest.pk)
    copies = url("copies", drafted.pk)
    detail = url("delivery", issued.number)
    lookup = reverse("lookup", args=["report-affiliations"])
    for user in (accessioner, supervisor, admin, billing, signer):
        client.force_login(user)
        permitted = user in (accessioner, supervisor, admin)
        assert (copies in html(client.get(reverse("cases:detail", args=[drafted.pk])))) == permitted
        assert (detail in html(client.get(url("version", issued.number)))) == permitted
        if permitted:
            for route in (detail, record, copies):
                assert_private(client.get(route))
    for user in (portal, billing, signer):
        client.force_login(user)
        for route in (
            detail,
            record,
            copies,
            lookup,
            url("copy_add", drafted.pk),
            url("copy_withdraw", drafted.pk, copy.pk),
            url("delivery_void", issued.number, dest.pk),
        ):
            for request in (client.get, client.post):
                answer = request(route)
                assert answer.status_code in (403, 404, 405)
                assert link.clinician.display_name not in html(answer)
                assert not noted(answer).exists()
    assert not ManualDelivery.objects.exists() and not CopyWithdrawal.objects.exists()


def test_lookup_pages_exact_active_links_and_validates_selection(
    client, accessioner, drafted, link, supervisor
):
    client.force_login(accessioner)
    org = ClinicianAffiliation.objects.create(client=link.client, clinician=link.clinician)
    for i in range(20):
        site = ClientSite.objects.create(client=link.client, name=f"Space {i}")
        ClinicianAffiliation.objects.create(client=link.client, site=site, clinician=link.clinician)
    url_lookup = reverse("lookup", args=["report-affiliations"])
    first = client.get(url_lookup, {"q": "Zzrecipient Other"}).json()
    last = client.get(url_lookup, {"q": "Zzrecipient Other", "page": 2}).json()
    assert first["more"] and not last["more"]
    results = {row["value"]: row["text"] for row in first["results"] + last["results"]}
    assert len(results) == 22
    assert results[str(org.pk)] == (
        f"{link.clinician.display_name} (record {link.clinician_id}) · "
        f"{link.client.name} (record {link.client_id}) · Whole organization"
    )
    assert results[str(link.pk)].endswith(f" · {link.site.name} (record {link.site_id})")
    assert len(client.get(url_lookup, {"q": "Annex"}).json()["results"]) == 1
    affiliation(supervisor, link, False)
    assert client.get(url_lookup, {"q": "Annex"}).json()["results"] == []
    adding = url("copy_add", drafted.pk)
    evidence = case_seen(client.get(adding))
    for pk in (link.pk, "invalid", "9" * 40):
        response = client.post(
            adding, {"case_seen": evidence, "affiliation_id": pk, "method": "portal"}
        )
        assert response.context["form"].has_error("affiliation_id")
    assert not CopyRecipient.objects.exists()


def test_identical_directory_names_stay_distinct_from_selection_through_signed_delivery(
    client, accessioner, drafted, signer, renderer, link
):
    organization = Client.objects.create(name=link.client.name)
    matching = ClinicianAffiliation.objects.create(
        clinician=Clinician.objects.create(family_name="Zzrecipient", given_names="Qqcopy"),
        client=organization,
        site=ClientSite.objects.create(client=organization, name=link.site.name),
    )
    elsewhere = "Other synthetic site"
    ClinicianAffiliation.objects.create(
        clinician=link.clinician,
        client=link.client,
        site=ClientSite.objects.create(client=link.client, name=elsewhere),
    )

    def references(item):
        return [
            f"{item.clinician.display_name} (record {item.clinician_id})",
            f"{item.client.name} (record {item.client_id})",
            f"{item.site.name} (record {item.site_id})",
        ]

    def check(page, *links):
        body = " ".join(strip_tags(html(page)).split())
        assert elsewhere not in body
        for selected in links:
            assert all(label in body for label in references(selected))

    client.force_login(accessioner)
    picker = reverse("lookup", args=["report-affiliations"])
    options = client.get(picker, {"q": "Zzrecipient Annex"}).json()["results"]
    assert {row["text"] for row in options} == {
        " · ".join(references(item)) for item in (link, matching)
    }
    adding = url("copy_add", drafted.pk)
    for item in (link, matching):
        choice = {
            "case_seen": case_seen(client.get(adding)),
            "affiliation_id": item.pk,
            "method": "print",
        }
        review = client.post(adding, choice)
        check(review, item)
        assert client.post(adding, choice | {"seen": seen(review)}).status_code == 302
    check(client.get(url("copies", drafted.pk)), link, matching)
    client.force_login(signer)
    check(client.get(url("sign", drafted.pk)), link, matching)
    signed = sign(signer, drafted)
    client.force_login(accessioner)
    check(client.get(url("delivery", signed.number)), link, matching)
    for item in (link, matching):
        row = ReportDestination.objects.get(version_id=signed.pk, site_id=item.site_id)
        check(client.get(url("delivery_record", signed.number, row.pk)), item)


def test_review_then_confirm_exact_case_and_destination_with_fresh_evidence(
    client, accessioner, drafted, identified, link
):
    client.force_login(accessioner)
    detail = url("copies", drafted.pk)
    new = url("copy_add", drafted.pk)
    assert "No copy recipients" in html(client.get(detail))
    choose = client.get(new)
    assert_private(choose)
    assert "report-affiliations" in html(choose)
    assert link.clinician.display_name not in html(choose)
    access = noted(choose).get()
    assert (access.kind, access.object_id, access.patient_at_read_id) == (
        "record",
        str(drafted.pk),
        drafted.patient_id,
    )
    selecting = {"case_seen": case_seen(choose), "affiliation_id": link.pk, "method": "portal"}
    review = client.post(new, selecting)
    assert case_seen(review) == case_seen(choose)
    assert_private(review)
    for label in (
        link.clinician.display_name,
        link.client.name,
        link.site.name,
        "Share this case now",
        "the signed report and future addenda and amendments",
        "An amendment may include corrected patient identification.",
        "the signed report and later addenda and amendments in the portal",
        "ordering clinician",
        "immediately",
        "confirm_portal",
    ):
        assert label in html(review)
    assert review.context["form"]["confirm_portal"].label == (
        "I confirm this organization may see the case, the signed report and later addenda "
        "and amendments in the portal."
    )
    assert not CopyRecipient.objects.exists()
    checked = selecting | {"seen": seen(review)}
    for value in ("", "false", "0"):
        refused = client.post(new, checked | {"confirm_portal": value})
        assert refused.context["form"].has_error("confirm_portal")
        assert not CopyRecipient.objects.exists()
    checked["confirm_portal"] = "on"
    other = ClinicianAffiliation.objects.create(client=link.client, clinician=link.clinician)
    changed = client.post(new, checked | {"affiliation_id": other.pk})
    assert "Whole organization" in html(changed) and "out of date" in html(changed)
    assert (
        'name="confirm_portal"' in html(changed)
        and " checked" not in re.search(r'<input[^>]*name="confirm_portal"[^>]*>', html(changed))[0]
    )
    assert not CopyRecipient.objects.exists()
    changed = client.post(new, checked | {"method": "fax"})
    assert "out of date" in html(changed)
    assert not CopyRecipient.objects.exists()
    accepted = client.post(new, checked)
    assert accepted.url == detail
    assert CopyRecipient.objects.get().affiliation_id == link.pk
    repeated = client.post(new, checked)
    assert "already receives" in html(repeated)
    assert CopyRecipient.objects.count() == 1
    page = client.get(detail)
    assert_private(page)
    assert "Copy recipient added" in html(page) and accessioner.username in html(page)
    assert link.clinician.display_name not in str(
        AuditEvent.objects.get(action="case.copy_added").after
    )


def assert_stopped(page, case):
    assert_private(page)
    assert "Check the case again" in html(page)
    assert "moved to another patient" in html(page)
    assert "Return to case" in html(page)
    assert reverse("cases:detail", args=[case.pk]) in html(page)
    for control in ("case_seen", "seen", "confirm_portal", "affiliation_id", "method"):
        assert f'name="{control}"' not in html(page)
    assert not CopyRecipient.objects.exists()
    assert not delivery_selectors.open_portal_copies().exists()
    assert not AuditEvent.objects.filter(action="case.copy_added").exists()


@pytest.mark.parametrize("when", ["choosing", "correcting", "confirming", "saving"])
def test_move_after_chooser_opens_blocks_review_and_confirmation(
    client, accessioner, supervisor, drafted, female, link, when, monkeypatch
):
    from reports import delivery

    client.force_login(accessioner)
    new = url("copy_add", drafted.pk)
    detail = client.get(url("copies", drafted.pk))
    chooser_link = re.search(r'href="([^"]+/copies/add/[^"]*)"', html(detail))[1]
    assert chooser_link == f"{new}?revision={drafted.revision}"
    chooser = client.get(chooser_link)
    choice = {"case_seen": case_seen(chooser), "affiliation_id": link.pk, "method": "portal"}
    if when == "correcting":
        incomplete = client.post(new, choice | {"method": ""})
        assert incomplete.context["form"].has_error("method")
        assert case_seen(incomplete) == choice["case_seen"]
        assert link.clinician.display_name in html(incomplete)
    if when in {"confirming", "saving"}:
        review = client.post(new, choice)
        choice.update(seen=seen(review), confirm_portal="on")
    other = create_patient(
        actor=supervisor, sex=female, family_name="Zzrecipientmove", birth_date=date(1980, 2, 1)
    )

    def move():
        case_changes.move_case(
            actor=supervisor, case_id=drafted.pk, to_patient=other.pk, reason=REASON
        )

    if when == "saving":
        add_copy = delivery.add_copy

        def move_before_service(**values):
            move()
            return add_copy(**values)

        monkeypatch.setattr(delivery, "add_copy", move_before_service)
    else:
        move()
    refused = client.post(new, choice, HTTP_X_VR_FORM="1")
    assert_stopped(refused, drafted)
    assert "Zzrecipientmove" not in html(refused)
    assert noted(refused).get().patient_at_read_id == other.pk
    assert_stopped(client.get(chooser_link), drafted)
    assert_stopped(client.post(new, choice | {"method": ""}), drafted)
    case_changes.move_case(
        actor=supervisor, case_id=drafted.pk, to_patient=drafted.patient_id, reason=REASON
    )
    assert_stopped(client.post(new, choice), drafted)
    assert case_seen(client.get(new)) != choice["case_seen"]


def test_chooser_rejects_changed_patient_or_missing_forged_and_transplanted_evidence(
    client, accessioner, supervisor, drafted, another_case, patient, link
):
    client.force_login(accessioner)
    new = url("copy_add", drafted.pk)
    chooser = client.get(new)
    original = case_seen(chooser)
    selection = {"affiliation_id": link.pk, "method": "print"}
    assert_stopped(client.post(new, selection), drafted)
    assert_stopped(client.post(new, selection | {"case_seen": "0" * 64}), drafted)
    selection["case_seen"] = original
    assert_stopped(client.post(url("copy_add", another_case.pk), selection), another_case)
    client.force_login(supervisor)
    assert_stopped(client.post(new, selection), drafted)
    client.force_login(accessioner)
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        reason=REASON,
        family_name="Zzprivatecorrection",
    )
    refused = client.post(new, selection)
    assert_stopped(refused, drafted)
    assert "Zzprivatecorrection" not in html(refused)
    assert case_seen(client.get(new)) != original


def test_cancellation_ends_copy_actions_including_a_review_already_in_progress(
    client, accessioner, drafted, link
):
    client.force_login(accessioner)
    recipient = add(accessioner, drafted, link)
    adding = url("copy_add", drafted.pk)
    removing = url("copy_withdraw", drafted.pk, recipient.pk)
    choice = {
        "case_seen": case_seen(client.get(adding)),
        "affiliation_id": link.pk,
        "method": "print",
    }
    reviewed = seen(client.post(adding, choice))
    withdrawal = seen(client.get(removing))
    case_changes.cancel_case(actor=accessioner, case_id=drafted.pk, reason=REASON)
    detail = url("copies", drafted.pk)
    assert detail not in html(client.get(reverse("cases:detail", args=[drafted.pk])))
    assert client.get(detail).status_code == 404
    assert client.post(adding, choice | {"seen": reviewed}).status_code == 404
    assert client.post(removing, {"seen": withdrawal, "reason": REASON}).status_code == 404
    assert CopyRecipient.objects.count() == CopyWithdrawal.objects.count() == 1


def test_print_review_obsolete_link_blocks_signature_until_withdrawn(
    client, accessioner, supervisor, signer, drafted, link
):
    client.force_login(accessioner)
    adding = url("copy_add", drafted.pk)
    selection = {
        "case_seen": case_seen(client.get(adding)),
        "affiliation_id": link.pk,
        "method": "print",
    }
    review = client.post(adding, selection)
    assert "confirm_portal" not in html(review)
    assert "manual delivery after signing" in html(review)
    assert client.post(adding, selection | {"seen": seen(review)}).url == url("copies", drafted.pk)
    row = CopyRecipient.objects.get()
    withdrawal = url("copy_withdraw", drafted.pk, row.pk)
    stale = seen(client.get(withdrawal))
    affiliation(supervisor, link, False)
    assert "Unavailable" in html(client.get(url("copies", drafted.pk)))
    client.force_login(signer)
    signing = client.get(url("sign", drafted.pk))
    assert link.clinician.display_name in html(signing) and "Unavailable" in html(signing)
    assert 'name="confirm_password"' not in html(signing)
    assert url("copies", drafted.pk) not in html(signing)
    client.force_login(accessioner)
    refused = client.post(withdrawal, {"seen": stale, "reason": REASON})
    assert "out of date" in html(refused) and REASON in html(refused)
    assert not CopyWithdrawal.objects.exists()
    assert client.post(withdrawal, {"seen": seen(refused), "reason": REASON}).url == url(
        "copies", drafted.pk
    )
    page = html(client.get(url("copies", drafted.pk)))
    timeline = page.split('id="history-heading"')[1]
    assert timeline.index("Copy recipient added") < timeline.index("Copy recipient withdrawn")
    assert REASON in page
    client.force_login(signer)
    assert 'name="confirm_password"' in html(client.get(url("sign", drafted.pk)))


def test_changed_recipient_redraws_sign_out_and_is_not_part_of_the_report(
    client, signer, drafted, accessioner, link, renderer, identified
):
    client.force_login(signer)
    signing = url("sign", drafted.pk)
    original = seen(client.get(signing))
    add(accessioner, drafted, link, "fax")
    posted = client.post(signing, {"seen": original, "confirm_password": PASSWORD})
    assert "copy recipients" in html(posted) and "Changed" in html(posted)
    assert link.clinician.display_name in html(posted)
    assert noted(posted).get().patient_at_read_id == drafted.patient_id
    assert nothing_signed()
    signed = client.post(signing, {"seen": seen(posted), "confirm_password": PASSWORD})
    assert signed.status_code == 302
    client.force_login(accessioner)
    version = client.get(signed.url)
    assert_private(version)
    assert link.clinician.display_name not in html(version)
    assert url("download", f"{drafted.number}-R1") not in html(version)
    assert "Report delivery" in html(version)
    assert link.clinician.display_name in html(client.get(url("delivery", f"{drafted.number}-R1")))


def test_after_signing_only_portal_can_be_withdrawn(
    client, accessioner, drafted, issued, another_case, link
):
    client.force_login(accessioner)
    copies = url("copies", drafted.pk)
    detail = url("delivery", issued.number)
    assert detail in html(client.get(copies))
    assert client.get(url("copy_add", drafted.pk)).status_code == 404
    for delivery_method in ("fax", "print"):
        row = CopyRecipient.objects.get(method=delivery_method)
        assert client.get(url("copy_withdraw", drafted.pk, row.pk)).status_code == 404
    row = CopyRecipient.objects.get(method="portal")
    assert client.get(url("copy_withdraw", another_case.pk, row.pk)).status_code == 404
    withdraw = url("copy_withdraw", drafted.pk, row.pk)
    opened = client.get(withdraw)
    assert "Withdraw portal access" in html(opened)
    assert "for the case and every report version, including future addenda and amendments" in html(
        opened
    )
    assert "The order or another active copy can still give access" in html(opened)
    assert link.site.name in html(opened)
    invalid = client.post(withdraw, {"seen": seen(opened), "reason": " "})
    assert invalid.context["form"].has_error("reason")
    assert not CopyWithdrawal.objects.exists()
    posted = client.post(withdraw, {"seen": seen(opened), "reason": REASON})
    assert posted.url == copies and CopyWithdrawal.objects.get().recipient_id == row.pk
    assert "Withdrawn" in html(client.get(detail))
    assert client.get(withdraw).status_code == 404
    assert ReportDestination.objects.count() == 3


def _record(client, issued, method, endpoint, **extra):
    row = ReportDestination.objects.get(method=method)
    record = url("delivery_record", issued.number, row.pk)
    data = {
        "seen": seen(client.get(record)),
        "sent_at": timezone.localtime(issued.signed_at + timedelta(seconds=1)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        ),
        "endpoint": endpoint,
        "confirm_endpoint": "on",
        **extra,
    }
    return record, data


@pytest.fixture
def later(issued):
    # The date control records whole seconds. Wait only for the first representable
    # instant after sign-out. PostgreSQL also checks actual time when recording.
    earliest = issued.signed_at.replace(microsecond=0) + timedelta(seconds=1)
    if (wait := (earliest - timezone.now()).total_seconds()) > 0:
        time.sleep(wait)


def test_manual_delivery_keeps_the_version_waiting_until_complete_and_retains_each_change(
    client, accessioner, supervisor, issued, later, link
):
    client.force_login(accessioner)
    detail = url("delivery", issued.number)
    page = client.get(detail)
    assert_private(page)
    assert noted(page).get().object_id == str(issued.pk)
    assert page.context["pending"] == 2
    assert "2 remaining" in html(page) and "Portal designated" in html(page)
    fax_url, fax = _record(client, issued, "fax", FAX, sender_id=supervisor.pk)
    submitted = client.post(fax_url, fax)
    assert submitted.url == detail
    assert client.get(detail).context["pending"] == 1
    row = ManualDelivery.objects.get()
    assert row.sender == supervisor and row.recorded_by == accessioner
    assert row.endpoint == FAX
    stale = client.post(fax_url, fax)
    assert "out of date" in html(stale) and FAX in html(stale)
    assert ManualDelivery.objects.count() == 1
    correction = client.get(fax_url)
    assert_private(correction)
    assert "Correct delivery" in html(correction)
    assert FAX in html(correction) and "Current delivery" in html(correction)
    corrected = fax | {"seen": seen(correction), "endpoint": "Corrected fax 002"}
    assert client.post(fax_url, corrected).context["form"].has_error("reason")
    assert client.post(fax_url, corrected | {"reason": REASON}).url == detail
    replacement = ManualDelivery.objects.get(supersedes=row)
    assert replacement.sender == supervisor and replacement.sent_at == row.sent_at
    print_url, printed = _record(client, issued, "print", ENDPOINT)
    assert client.post(print_url, printed).url == detail
    assert ManualDelivery.objects.get(endpoint=ENDPOINT).sender == accessioner
    page = client.get(detail)
    assert page.context["pending"] == 0
    assert "Manual delivery complete" in html(page)
    assert "Sent by super" in html(page) and "Recorded by accessioner" in html(page)
    assert (
        html(page).index(FAX) < html(page).index("Corrected fax 002") < html(page).index(ENDPOINT)
    )
    assert not delivery_selectors.pending_versions(accessioner).exists()
    void = url("delivery_void", issued.number, replacement.destination_id)
    data = {"seen": seen(client.get(void)), "reason": "Wrong copy recorded."}
    assert client.post(void, data).url == detail
    reopened = client.get(detail)
    assert reopened.context["pending"] == 1
    assert "Delivery voided" in html(reopened) and FAX in html(reopened)
    assert delivery_selectors.pending_versions(accessioner).get().pk == issued.pk
    assert client.get(void).status_code == 404
    _, again = _record(client, issued, "fax", FAX)
    assert client.post(fax_url, again).context["form"].has_error("reason")
    assert client.post(fax_url, again | {"reason": REASON}).url == detail
    assert not delivery_selectors.pending_versions(accessioner).exists()
    assert ManualDelivery.objects.count() == 5
    for event in AuditEvent.objects.filter(action__startswith="report.delivery_"):
        assert not any(
            value in str(event.after) for value in (ENDPOINT, FAX, link.clinician.display_name)
        )


def test_refused_manual_input_is_kept_locally_without_being_saved_or_logged(
    client, accessioner, make_user, issued, link
):
    client.force_login(accessioner)
    recipient = ReportDestination.objects.get(method="portal")
    for route in ("delivery_record", "delivery_void"):
        assert client.get(url(route, issued.number, recipient.pk)).status_code == 404
        assert client.get(url(route, issued.number, 2**64)).status_code == 404
    print_url, printed = _record(client, issued, "print", ENDPOINT)
    fax_url, _ = _record(client, issued, "fax", FAX)
    wrong_destination = client.post(fax_url, printed)
    assert "out of date" in html(wrong_destination)
    assert not wrong_destination.context["form"]["confirm_endpoint"].value()
    # A second refusal must also clear the old checkbox before asking for corrected details.
    refused = client.post(fax_url, printed | {"seen": seen(wrong_destination), "sent_at": ""})
    assert refused.context["form"].has_error("sent_at")
    assert ENDPOINT in html(refused)
    assert not refused.context["form"]["confirm_endpoint"].value()
    without_check = printed | {"seen": seen(refused)}
    del without_check["confirm_endpoint"]
    assert client.post(fax_url, without_check).context["form"].has_error("confirm_endpoint")
    assert not ManualDelivery.objects.exists()
    sender = make_user("demo-sender", "client_services", first_name="Example", last_name="Staff")
    invalid_time = client.post(print_url, printed | {"sender_id": sender.pk, "sent_at": ""})
    assert "Example Staff (demo-sender)" in html(invalid_time)
    inactive = make_user("inactive-sender", "client_services", is_active=False)
    portal = make_user("portal-sender", client=link.client)
    for name, value in (
        ("endpoint", "  "),
        ("confirm_endpoint", "0"),
        ("sender_id", inactive.pk),
        ("sender_id", portal.pk),
        ("sent_at", "2001-01-01T00:00:00"),
        ("sent_at", "2099-01-01T00:00:00"),
    ):
        refused = client.post(print_url, printed | {name: value}, HTTP_X_VR_FORM="1")
        assert_private(refused)
        assert refused.context["form"].has_error(name)
        assert not refused.context["form"]["confirm_endpoint"].value()
        if name != "endpoint":
            assert ENDPOINT in html(refused)
        assert "data-vr-form-page" in html(refused)
        assert refused.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert not ManualDelivery.objects.exists()
    accessioner.groups.clear()
    assert client.post(print_url, printed).status_code == 403
    assert not ManualDelivery.objects.exists()


@override_settings(TIME_ZONE="America/New_York")
def test_repeated_and_missing_wall_times_require_an_exact_valid_choice(accessioner):
    destination = SimpleNamespace(latest=None, party=SimpleNamespace(method="fax"))
    values = {"seen": "a" * 64, "confirm_endpoint": "on", "endpoint": FAX}

    def bound(time, **extra):
        return DeliveryForm(
            values | {"sent_at": time, **extra}, reader=accessioner, destination=destination
        )

    with timezone.override("Pacific/Auckland"):
        assert bound("2025-03-09T02:30").has_error("sent_at")
        ambiguous = "2025-11-02T01:16:25"
        assert bound(ambiguous).has_error("occurrence")
        for hour, occurrence in ((5, "first"), (6, "second")):
            form = bound(ambiguous, occurrence=occurrence)
            assert form.is_valid(), form.errors
            actual = form.cleaned_data["sent_at"]
            assert actual.astimezone(UTC) == datetime(2025, 11, 2, hour, 16, 25, tzinfo=UTC)
        original = datetime(2025, 11, 2, 6, 16, 25, 541002, tzinfo=UTC)
        destination.latest = SimpleNamespace(
            voided=False, sender_id=accessioner.pk, sent_at=original, endpoint=FAX
        )
        edit = DeliveryForm(reader=accessioner, destination=destination)
        assert edit.initial["occurrence"] == "second"
        changed = bound(ambiguous, occurrence="second", sender_id=accessioner.pk, reason=REASON)
        assert changed.is_valid()
        assert changed.cleaned_data["sent_at"] == original
