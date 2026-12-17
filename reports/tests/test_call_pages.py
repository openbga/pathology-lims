"""Staff call log requests and projections on synthetic orders."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from cases.tests.test_correction_services import cancel, correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from clients.models import ClientSite, ClinicianAffiliation
from clients.services import update_client, update_contact, update_site
from histology.tests.helpers import accession_case
from reports import calls
from reports.call_forms import CommunicationForm
from reports.call_models import CallEntry, CallKind
from reports.call_selectors import call_review
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_call_history import events, raising, recording, retracting, voiding
from reports.tests.test_delivery_pages import assert_private, html, noted, seen, url

pytestmark = pytest.mark.django_db
DESCRIPTION = "Synthetic review of part B."
MESSAGE = "Synthetic exchange about the reviewed part."
REASON = "Synthetic entry checked against the conversation."


def checked(response, case, actor, *, patient_id=None):
    assert_private(response)
    assert noted(response).count() == 1
    row = noted(response).get()
    assert row.account_id == actor.pk
    assert row.kind == "record" and row.capacity == "laboratory"
    assert row.object_type == "cases.case" and row.object_id == str(case.pk)
    assert row.patient_at_read_id == (patient_id if patient_id is not None else case.patient_id)
    return html(response)


def local_input(instant):
    return timezone.localtime(instant, ZoneInfo("America/New_York")).strftime("%Y-%m-%dT%H:%M:%S")


def submitted(case, actor, recipient, **changes):
    return {
        "finding_id": "ordinary",
        "speaker_id": actor.pk,
        "contact_id": recipient.pk,
        "method": "phone",
        "occurred_at": local_input(case.received_at.replace(microsecond=0)),
        "message": MESSAGE,
        "read_back": "no",
    } | changes


def test_general_history_never_projects_any_of_the_five_call_events(
    client,
    assigned,
    signer,
    accessioner,
    supervisor,
    assistant,
    billing,
    histotechnologist,
    recipient,
    make_user,
    clinic,
):
    flag = calls.raise_finding(**raising(signer, assigned, DESCRIPTION))
    old = calls.record_call(
        **recording(accessioner, assigned, recipient, flag=flag, message=MESSAGE)
    )
    current = calls.record_call(
        **recording(accessioner, assigned, recipient, prior=old, reason=REASON, read_back=True)
    )
    calls.void_call(**(voiding(accessioner, current) | {"reason": "Synthetic void reason"}))
    calls.retract_finding(**(retracting(signer, flag) | {"reason": "Synthetic retraction reason"}))
    assert set(events().values_list("action", flat=True)) == set(calls.ACTIONS.values())
    reasons = (DESCRIPTION, MESSAGE, REASON, "Synthetic void reason", "Synthetic retraction reason")
    log = url("call_log", assigned.pk)
    for actor in (signer, accessioner, supervisor, assistant, billing, histotechnologist):
        client.force_login(actor)
        allowed = actor in (signer, accessioner, supervisor)
        for route in ("cases:detail", "signout:case"):
            body = html(client.get(reverse(route, args=[assigned.pk])))
            assert (log in body) == allowed
            assert recipient.name not in body
            assert all(text not in body for text in reasons)
            if route == "cases:detail":
                for action in calls.ACTIONS.values():
                    assert action.replace(".", " ").replace("_", " ").capitalize() not in body
        page = client.get(log)
        if allowed:
            body = checked(page, assigned, actor)
            assert recipient.name in body and all(text in body for text in reasons)
        else:
            assert page.status_code == 403 and not noted(page).exists()
            assert client.post(url("call_record", assigned.pk), {}).status_code == 403
    client.force_login(make_user("example-portal", "pathologist", client=clinic))
    assert client.get(log).status_code == 403
    assert client.get(url("finding_raise", assigned.pk)).status_code == 403


def test_lookup_options_require_call_scope_and_use_the_exact_archived_order(
    client,
    case,
    accessioner,
    supervisor,
    billing,
    clinic,
    clinic_site,
    clinician,
    other_clinic,
    accession_args,
):
    other_site = ClientSite.objects.create(
        client=clinic, code="SECOND", name="Example second office"
    )
    same = person(clinic, "Example Local Desk", site=clinic_site)
    wrong = person(clinic, "Example Other Desk", site=other_site)
    general = person(clinic, "Example Main Desk")
    remote = person(other_clinic, "Example Remote Desk")
    other_order = accession_case(actor=accessioner, **accession_args(client=other_clinic))
    person(clinic, "Example Departed Desk", active=False)
    all_link = clinician.affiliations.get()
    local_link = ClinicianAffiliation.objects.create(
        clinician=clinician, client=clinic, site=clinic_site
    )
    lookup = reverse("lookup", args=["call-contacts"])
    clinician_lookup = reverse("lookup", args=["call-clinicians"])
    client.force_login(accessioner)
    assert [row["value"] for row in client.post(lookup, {"case": case.pk}).json()["results"]] == [
        str(general.pk)
    ]
    correct(supervisor, case, details={"site": clinic_site.pk, "ordering_clinician": clinician.pk})
    update_site(
        actor=supervisor,
        site_id=clinic_site.pk,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    update_client(
        actor=supervisor, client_id=clinic.pk, expected_revision=1, reason=REASON, is_active=False
    )
    selected = client.post(lookup, {"case": case.pk, "q": "example desk"})
    response = checked(selected, case, accessioner)
    choices = selected.json()["results"]
    assert {row["value"] for row in choices} == {str(same.pk), str(general.pk)}
    assert all(set(row) == {"value", "text"} for row in choices)
    assert all(row.name not in response for row in (wrong, remote))
    assert same.email not in response
    other_page = client.post(lookup, {"case": other_order.pk, "q": "example desk"})
    checked(other_page, other_order, accessioner)
    assert [row["value"] for row in other_page.json()["results"]] == [str(remote.pk)]
    choices = client.post(clinician_lookup, {"case": case.pk}).json()["results"]
    assert {row["value"] for row in choices} == {str(all_link.pk), str(local_link.pk)}
    assert client.post(lookup, {"case": case.pk + 100}).status_code == 404
    assert client.post(lookup, {"case": [case.pk, case.pk]}).status_code == 404
    form_url = url("call_record", case.pk)
    token = seen(client.get(form_url))
    for update in (
        {"contact_id": wrong.pk},
        {"contact_id": remote.pk},
        {"affiliation_id": local_link.pk},
    ):
        form = client.post(form_url, submitted(case, accessioner, same, seen=token, **update))
        checked(form, case, accessioner)
    assert not CallEntry.objects.exists()
    client.force_login(billing)
    refused = client.post(lookup, {"case": case.pk})
    assert refused.status_code == 403 and same.name not in html(refused)
    assert not noted(refused).exists()


def test_call_lookups_require_protected_post_bodies_and_keep_pagination(
    case, accessioner, clinic, settings
):
    for index in range(23):
        person(clinic, f"Pagination desk {index:02}")

    browser = Client(enforce_csrf_checks=True)
    browser.force_login(accessioner)
    form = browser.get(url("call_record", case.pk))
    headers = {"X-CSRFToken": browser.cookies[settings.CSRF_COOKIE_NAME].value}
    data = {"case": case.pk, "q": "pagination desk", "page": 1}
    body = checked(form, case, accessioner)
    for name in ("call-contacts", "call-clinicians", "call-speakers"):
        address = reverse("lookup", args=[name])
        assert f'data-vr-lookup="{address}"' in body
        assert f'data-vr-lookup-post="{{"case": "{case.pk}"}}"' in body
        refused_get = browser.get(address, data)
        assert refused_get.status_code == 405 and refused_get["Allow"] == "POST"
        assert not noted(refused_get).exists()
        missing_csrf = browser.post(address, data)
        assert missing_csrf.status_code == 403 and not noted(missing_csrf).exists()
        cross_origin = browser.post(
            address, data, headers=headers | {"Origin": "https://outside.example.invalid"}
        )
        assert cross_origin.status_code == 403 and not noted(cross_origin).exists()

    contact = reverse("lookup", args=["call-contacts"])
    url_parameters = browser.post(f"{contact}?case={case.pk}", data, headers=headers)
    assert url_parameters.status_code == 400 and not noted(url_parameters).exists()
    for bad_case in ("", [case.pk, case.pk], 2**63):
        refused_case = browser.post(contact, data | {"case": bad_case}, headers=headers)
        assert refused_case.status_code == 404 and not noted(refused_case).exists()

    first = browser.post(contact, data, headers=headers)
    checked(first, case, accessioner)
    assert [row["text"].split(" (contact")[0] for row in first.json()["results"]] == [
        f"Pagination desk {index:02}" for index in range(20)
    ]
    assert first.json()["more"]
    second = browser.post(contact, data | {"page": 2}, headers=headers)
    checked(second, case, accessioner)
    assert [row["text"].split(" (contact")[0] for row in second.json()["results"]] == [
        f"Pagination desk {index:02}" for index in range(20, 23)
    ]
    assert not second.json()["more"]
    assert browser.post(contact, data | {"page": 3}, headers=headers).json() == {
        "results": [],
        "more": False,
    }
    assert browser.post(contact, {"case": case.pk}, headers=headers).json() == first.json()


def test_call_picker_serializes_a_large_case_key_as_exact_text(case, accessioner):
    case_id = 2**53 + 1
    review = call_review(accessioner, case.pk, "record")
    review = replace(review, case=review.case | {"pk": case_id})
    form = CommunicationForm(reader=accessioner, review=review)

    for name in ("speaker_id", "affiliation_id", "contact_id"):
        widget = form.fields[name].widget
        scope = widget.build_attrs(widget.attrs)["data-vr-lookup-post"]
        assert json.loads(scope) == {"case": str(case_id)}


def test_form_round_trip_keeps_exact_flag_time_and_freezes_both_parties(
    client,
    assigned,
    signer,
    accessioner,
    supervisor,
    recipient,
    monkeypatch,
):
    client.force_login(signer)
    raising_url = url("finding_raise", assigned.pk)
    evidence = seen(client.get(raising_url))
    # Take a database time after the assignment and first form read. Keep the test's
    # fractional instant on the past side of the database trigger's clock check.
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        when = cursor.fetchone()[0]
    if when.microsecond % 1_000 == 0:
        when -= timedelta(microseconds=1)
    fractions = f"{when.microsecond:06d}"
    monkeypatch.setattr(calls, "_now", lambda: when)
    raised = client.post(raising_url, {"seen": evidence, "description": DESCRIPTION})
    assert raised.status_code == 302
    flag = CallEntry.objects.get(kind=CallKind.RAISED)
    assert flag.recorded_at == when

    client.force_login(accessioner)
    record = url("call_record", assigned.pk)
    body = checked(client.get(record), assigned, accessioner)
    assert "Use the finding’s exact flag time" in body and fractions in body
    before = seen(client.get(record))
    data = submitted(
        assigned,
        signer,
        recipient,
        finding_id=flag.pk,
        seen=before,
        occurred_at="",
        use_flag_time="on",
    )
    for invalid in ({"finding_id": ""}, {"read_back": ""}, {"contact_id": ""}):
        response = client.post(record, data | invalid)
        checked(response, assigned, accessioner)
        assert MESSAGE in html(response)
        assert CallEntry.objects.count() == 1
    assert client.post(record, data).status_code == 302
    call = CallEntry.objects.get(kind=CallKind.RECORDED)
    assert call.occurred_at == flag.recorded_at
    assert call.speaker_id == signer.pk and call.recorded_by_id == accessioner.pk
    assert call.finding_id == flag.pk and not call.read_back

    fix = url("call_correct", assigned.pk, call.pk)
    body = checked(client.get(fix), assigned, accessioner)
    assert "Original receipt at" in body and fractions in body and 'name="finding_id"' not in body
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=1,
        reason=REASON,
        name="Renamed Example Desk",
    )
    current_seen = seen(client.get(fix))
    correction = {
        "seen": current_seen,
        "speaker_id": signer.pk,
        "contact_id": recipient.pk,
        "method": "phone",
        "occurred_at": local_input(call.occurred_at),
        "message": MESSAGE,
        "read_back": "yes",
        "reason": REASON,
    }
    wrong_link = client.post(fix, correction | {"finding_id": "ordinary"})
    assert "To change the linked finding" in checked(wrong_link, assigned, accessioner)
    assert client.post(fix, correction).status_code == 302
    corrected = CallEntry.objects.get(kind=CallKind.CORRECTED)
    assert (
        corrected.occurred_at == call.occurred_at
        and corrected.occurred_at.microsecond == when.microsecond
    )
    assert corrected.finding_id == flag.pk and corrected.read_back
    assert corrected.recipient_name == "Renamed Example Desk"
    body = checked(client.get(url("call_log", assigned.pk)), assigned, accessioner)
    assert recipient.name in body and corrected.recipient_name in body
    assert MESSAGE in body and REASON in body
    assert client.get(fix).status_code == 404


def test_move_reattributes_a_refused_form_and_keeps_the_historical_scope(
    client, assigned, signer, accessioner, supervisor, recipient, patient, other_patient
):
    flag = calls.raise_finding(**raising(signer, assigned, DESCRIPTION))
    old = calls.record_call(**recording(accessioner, assigned, recipient))
    client.force_login(accessioner)
    record = url("call_record", assigned.pk)
    first = client.get(record, HTTP_HX_REQUEST="true")
    checked(first, assigned, accessioner)
    move(supervisor, assigned, patient, other_patient)
    stale = client.post(
        record, submitted(assigned, accessioner, recipient, seen=seen(first), use_flag_time="")
    )
    body = checked(stale, assigned, accessioner, patient_id=other_patient.pk)
    assert "Nothing was saved" in body and 'name="seen"' not in body
    history = checked(
        client.get(url("call_log", assigned.pk)), assigned, accessioner, patient_id=other_patient.pk
    )
    assert "Earlier patient or ordering site" in history and DESCRIPTION in history
    assert url("call_void", assigned.pk, old.pk) in history
    assert url("call_correct", assigned.pk, old.pk) not in history
    assert client.get(url("call_correct", assigned.pk, old.pk)).status_code == 404
    assert str(flag.pk) not in dict(client.get(record).context["form"].fields["finding_id"].choices)
    assert CallEntry.objects.count() == 2


def test_cancelled_history_links_read_only_and_denies_old_routes(
    client,
    assigned,
    signer,
    supervisor,
    accessioner,
    recipient,
    billing,
):
    flag = calls.raise_finding(**raising(signer, assigned, DESCRIPTION))
    call = calls.record_call(**recording(accessioner, assigned, recipient, flag=flag))
    cancel(supervisor, assigned)
    log = url("call_log", assigned.pk)
    destinations = [
        url("finding_raise", assigned.pk),
        url("finding_retract", assigned.pk, flag.pk),
        url("call_record", assigned.pk),
        url("call_correct", assigned.pk, call.pk),
        url("call_void", assigned.pk, call.pk),
    ]
    client.force_login(signer)
    assert log in html(client.get(reverse("cases:detail", args=[assigned.pk])))
    body = checked(client.get(log), assigned, signer)
    assert "Cancelled" in body and DESCRIPTION in body and recipient.name in body
    for action in destinations:
        assert action not in body and client.get(action).status_code == 404
    lookup = reverse("lookup", args=["call-contacts"])
    assert client.post(lookup, {"case": assigned.pk}).status_code == 404
    client.force_login(billing)
    public = client.get(reverse("cases:detail", args=[assigned.pk]))
    assert public.status_code == 200 and log not in html(public) and DESCRIPTION not in html(public)
    assert client.get(log).status_code == 403


@pytest.mark.usefixtures("synthetic_pdf")
def test_even_a_different_pathologist_can_flag_a_signed_case(
    client, drafted, signer, pathologist, recipient
):
    signed = sign(signer, drafted)
    client.force_login(pathologist)
    log = url("call_log", drafted.pk)
    review = client.get(reverse("signout:case", args=[drafted.pk]))
    assert log in html(review)
    assert "Signed out" in checked(client.get(log), drafted, pathologist)
    raising_url = url("finding_raise", drafted.pk)
    page = client.get(raising_url)
    checked(page, drafted, pathologist)
    assert (
        client.post(raising_url, {"seen": seen(page), "description": DESCRIPTION}).status_code
        == 302
    )
    assert CallEntry.objects.get().latest_issue_id == signed.pk


def test_repeated_hour_choice_and_gap_are_required_at_the_interface(
    client,
    accession_args,
    accessioner,
    recipient,
):
    receipt = datetime(2025, 3, 8, 12, tzinfo=UTC)
    case = accession_case(
        actor=accessioner, **accession_args(collected_on=receipt.date(), received_at=receipt)
    )
    client.force_login(accessioner)
    record = url("call_record", case.pk)
    data = submitted(case, accessioner, recipient, seen=seen(client.get(record)))
    gap = client.post(record, data | {"occurred_at": "2025-03-09T02:30:00"})
    assert gap.context["form"].has_error("occurred_at")
    repeated = "2025-11-02T01:30:18"
    ambiguous = client.post(record, data | {"occurred_at": repeated})
    body = checked(ambiguous, case, accessioner)
    assert "First (UTC-0400)" in body and "Second (UTC-0500)" in body
    assert ambiguous.context["form"].has_error("occurrence")
    assert (
        client.post(record, data | {"occurred_at": repeated, "occurrence": "second"}).status_code
        == 302
    )
    assert CallEntry.objects.get().occurred_at == datetime(2025, 11, 2, 6, 30, 18, tzinfo=UTC)


def test_a_case_with_no_eligible_directory_shows_the_blocker_and_void_still_works(
    client, case, accessioner, supervisor, recipient
):
    old = calls.record_call(**recording(accessioner, case, recipient, message=MESSAGE))
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    client.force_login(accessioner)
    record = url("call_record", case.pk)
    fix = url("call_correct", case.pk, old.pk)
    for action in (record, fix):
        body = checked(client.get(action), case, accessioner)
        assert "No eligible recipients" in body and 'name="seen"' not in body
    void = url("call_void", case.pk, old.pk)
    assert client.post(void, {"seen": seen(client.get(void)), "reason": REASON}).status_code == 302
    assert CallEntry.objects.get(kind=CallKind.VOIDED).supersedes_id == old.pk


def test_repeated_hour_renders_both_exact_instants_on_history_and_actions(
    client, accession_args, accessioner, supervisor, signer, recipient, monkeypatch
):
    from signout.services import assign_case

    receipt = datetime(2025, 11, 2, 4, 45, 17, 654321, tzinfo=UTC)
    case = accession_case(
        actor=accessioner, **accession_args(collected_on=receipt.date(), received_at=receipt)
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)

    early = datetime(2025, 11, 2, 5, 30, 18, 123456, tzinfo=UTC)
    late = early.replace(hour=6)
    display = [
        (
            "2025-11-02T01:30:18.123-04:00",
            "2025-11-02T01:30:18.123456-04:00",
            "2025-11-02 01:30:18.123456 EDT -0400",
        ),
        (
            "2025-11-02T01:30:18.123-05:00",
            "2025-11-02T01:30:18.123456-05:00",
            "2025-11-02 01:30:18.123456 EST -0500",
        ),
    ]
    clocks = [
        f'<time datetime="{value}" data-vr-exact-instant="{exact}">{label}</time>'
        for value, exact, label in display
    ]
    client.force_login(accessioner)
    entries = []
    for instant in (early, late):
        monkeypatch.setattr(calls, "_now", lambda instant=instant: instant)
        flag = calls.raise_finding(**raising(signer, case))
        entry = calls.record_call(**recording(accessioner, case, recipient, flag=flag))
        entries.append((flag, entry))

    history = checked(client.get(url("call_log", case.pk)), case, accessioner)
    record = checked(client.get(url("call_record", case.pk)), case, accessioner)
    for clock, (_, _, label) in zip(clocks, display, strict=True):
        assert history.count(clock) >= 5
        assert label in record

    for (flag, entry), clock, occurrence in zip(entries, clocks, ("first", "second"), strict=True):
        fix = url("call_correct", case.pk, entry.pk)
        page = client.get(fix)
        correction = checked(page, case, accessioner)
        assert correction.count(clock) == 4
        assert (
            '<time datetime="2025-11-02T00:45:17.654-04:00" '
            'data-vr-exact-instant="2025-11-02T00:45:17.654321-04:00">'
        ) in correction
        assert page.context["form"]["occurrence"].value() == occurrence
        assert 'value="2025-11-02T01:30:18"' in str(page.context["form"]["occurred_at"])
        assert seen(page)
        void = checked(client.get(url("call_void", case.pk, entry.pk)), case, accessioner)
        assert void.count(clock) == 4
        client.force_login(signer)
        retract = checked(client.get(url("finding_retract", case.pk, flag.pk)), case, signer)
        assert clock in retract
        client.force_login(accessioner)

    last_flag, last_entry = entries[-1]
    fix = url("call_correct", case.pk, last_entry.pk)
    data = submitted(
        case,
        accessioner,
        recipient,
        seen=seen(client.get(fix)),
        occurred_at="2025-11-02T01:30:18",
        occurrence="second",
        reason=REASON,
        read_back="yes",
    )
    data.pop("finding_id")
    assert client.post(fix, data).status_code == 302
    corrected = CallEntry.objects.get(supersedes=last_entry)
    assert corrected.occurred_at == corrected.first_recorded_at == last_flag.recorded_at == late
    void = url("call_void", case.pk, corrected.pk)
    assert client.post(void, {"seen": seen(client.get(void)), "reason": REASON}).status_code == 302
    history = checked(client.get(url("call_log", case.pk)), case, accessioner)
    assert "Communication corrected" in history and "Communication voided" in history
    for clock in clocks:
        assert history.count(clock) >= 5


def test_call_page_keeps_a_historical_offset_with_seconds(
    client, accession_args, accessioner, recipient, settings
):
    settings.TIME_ZONE = "Africa/Monrovia"
    receipt = datetime(1970, 1, 2, 12, 0, 0, 234567, tzinfo=UTC)
    case = accession_case(
        actor=accessioner, **accession_args(collected_on=receipt.date(), received_at=receipt)
    )
    calls.record_call(**recording(accessioner, case, recipient))
    client.force_login(accessioner)
    history = checked(client.get(url("call_log", case.pk)), case, accessioner)
    assert (
        '<time datetime="1970-01-02T12:00:00.234+00:00" '
        'data-vr-exact-instant="1970-01-02T11:15:30.234567-00:44:30">'
        "1970-01-02 11:15:30.234567 MMT -004430</time>" in history
    )
