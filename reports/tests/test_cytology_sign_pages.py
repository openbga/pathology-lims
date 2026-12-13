"""The current staff screening is read with the sign page and stays outside the report."""

import pytest

from accounts.models import KeptDraft
from accounts.tests.test_confirm_identity import code_for, with_authenticator
from core.models import AccessRecord, AuditEvent
from core.signoffs import name_of
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import details, screen
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from jobs.models import Notice
from reports import rules, services
from reports.models import ReportVersion
from reports.selectors import version_pdf
from reports.tests.conftest import PASSWORD, nothing_signed
from reports.tests.test_amendment_document import poppler
from reports.tests.test_cytology_release import FIRST, NOTE, REASON, REVISED, SECOND
from reports.tests.test_cytology_release import ready as ready
from reports.tests.test_pages import html, no_patient_value, post, seen_on, sign_url, version_url
from reports.tests.test_staff_signing_call_log import hidden
from signout.tests.test_review_diagnosis_round1_interface import content, main, panel

pytestmark = pytest.mark.django_db


def checked(response, reader, case, *, patient=None):
    assert "no-store" in response["Cache-Control"]
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert "data-vr-forget-content" in dict(main(response).attributes)
    assert list(
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).values_list(
            "account_id", "kind", "object_type", "object_id", "patient_at_read_id", "capacity"
        )
    ) == [
        (reader.pk, "record", "cases.case", str(case.pk), patient or case.patient_id, "laboratory")
    ]
    body = html(response)
    assert no_patient_value(body)
    for value in (PASSWORD, "318.00700", "Synthetic block.", "data-vr-kept"):
        assert value not in body
    return body


@pytest.mark.confirmation
def test_current_roster_is_read_only_and_the_signature_covers_the_printed_review(
    client, ready, identified, signer, screener, viewer_signer, renderer
):
    secret = with_authenticator(signer)
    client.force_login(signer)
    response = client.get(sign_url(ready))
    body = checked(response, signer, ready)
    staff = content(panel(response, "Cytology screening"))
    printed = content(panel(response, "Cytology preparations"))
    for text in (staff, printed):
        for fact in ("A-1", "A1", "A1-2", "A1-3", "B-1", *FIRST.splitlines(), SECOND):
            assert fact in text
        assert "A1-1" not in text
    for private in (NOTE, name_of(screener), "Recorded by", "Recorded at"):
        assert private in staff and private not in printed
    assert "your review of all listed preparations" in body
    assert "report-gross-heading" not in body
    assert set(hidden(response)) == {"csrfmiddlewaretoken", "seen"}
    assert NOTE not in str((response.context["doc"], response.context["preview"].content))
    assert "review" not in response.context["doc"]["cytology"]

    blocked = post(client, ready, seen=seen_on(response))
    assert "Enter a code" in checked(blocked, signer, ready)
    assert nothing_signed()
    issued = post(client, ready, seen=seen_on(blocked), confirm_code=code_for(secret))
    original = ReportVersion.objects.get()
    assert issued.url == version_url(original.number)
    assert client.get(sign_url(ready)).url == issued.url
    restricted = html(client.get(issued.url))
    assert no_patient_value(restricted)
    for private in (NOTE, SECOND, original.content_sha256):
        assert private not in restricted
    _, pdf = version_pdf(viewer_signer, original.number)
    text = poppler(pdf, "-layout").decode()
    for value in ("Original review", "Reviewed by", name_of(signer), SECOND, "A1-2", "A1-3"):
        assert value in text
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    assert event.actor_id == signer.pk
    for private in (NOTE, "318.00700", name_of(screener)):
        assert private not in text
    for value in (NOTE, SECOND, identified.family_name):
        assert value not in str((event.before, event.after, list(Notice.objects.values())))
    assert not KeptDraft.objects.exists()


def test_draft_reader_can_review_but_a_screener_or_portal_user_cannot_open_sign_out(
    client, ready, assistant, screener, make_user, clinic, identified
):
    client.force_login(assistant)
    response = client.get(sign_url(ready))
    text = checked(response, assistant, ready)
    assert NOTE in text and rules.NOT_ALLOWED in text
    assert 'name="confirm_password"' not in text
    for denied in (screener, make_user("example-portal", client=clinic)):
        client.force_login(denied)
        for answer in (client.get(sign_url(ready)), post(client, ready, seen="missing")):
            assert answer.status_code in {403, 404}
            assert NOTE not in html(answer) and SECOND not in html(answer)
            assert not AccessRecord.objects.filter(request_ref=answer["X-Request-ID"]).exists()
    assert nothing_signed()


def test_capability_loss_then_role_loss_remove_signing_then_the_entire_reading(
    client, ready, signer
):
    client.force_login(signer)
    old = seen_on(client.get(sign_url(ready)))
    signer.user_permissions.clear()
    refused = checked(post(client, ready, seen=old), signer, ready)
    assert rules.NO_CAPABILITY in refused and 'name="confirm_password"' not in refused
    signer.groups.clear()
    for response in (post(client, ready, seen=old), client.get(sign_url(ready))):
        assert response.status_code == 403
        assert NOTE not in html(response) and SECOND not in html(response)
        assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
    assert nothing_signed()


def test_a_reversed_note_change_requires_the_new_review_even_with_identical_report_text(
    client, ready, signer, screener, renderer
):
    client.force_login(signer)
    first = client.get(sign_url(ready))
    interim = "Superseded synthetic staff note."
    for notes in (interim, NOTE):
        screen(screener, ready, action="correct", notes=notes, reason=REASON)
    stale = post(client, ready, seen=seen_on(first))
    body = checked(stale, signer, ready)
    assert "screening, histology or further work changed" in body
    assert interim not in body and REASON not in body
    assert first.context["doc"] == stale.context["doc"]
    assert seen_on(first) != seen_on(stale)
    assert nothing_signed()
    assert post(client, ready, seen=seen_on(stale)).url == version_url(f"{ready.number}-R1")


def test_incomplete_review_names_missing_material_and_hides_obsolete_screening(
    client, ready, signer, screener, cyto_parts
):
    client.force_login(signer)
    previous = "Obsolete assessment note."
    screen(screener, ready, "B-1", action="correct", notes=previous, reason=REASON)
    first = client.get(sign_url(ready))
    assert previous in html(first)
    details(screener, cyto_parts[1], REVISED, REASON)
    stale = post(client, ready, seen=seen_on(first))
    for response in (stale, client.get(sign_url(ready))):
        body = checked(response, signer, ready)
        assert "Cannot sign yet" in body and "Screening out of date" in body
        assert "needs current screening" in body and REVISED.splitlines()[0] in body
        assert previous not in body and SECOND not in body
        assert "report-cytology-heading" not in body and "report-gross-heading" not in body
        assert 'name="confirm_password"' not in body and not hidden(response)
    assert nothing_signed()


def test_patient_move_redraws_only_the_new_reading_without_old_notes_or_identifiers(
    client, ready, signer, supervisor, other_patient, identified
):
    client.force_login(signer)
    original = client.get(sign_url(ready))
    assert NOTE in checked(original, signer, ready)
    move(supervisor, ready.pk, other_patient)
    refused = post(client, ready, seen=seen_on(original))
    for response in (refused, client.get(sign_url(ready))):
        body = checked(response, signer, ready, patient=other_patient.pk)
        assert other_patient.number in body and identified.number not in body
        assert other_patient.family_name not in body and NOTE not in body
        assert "Screening out of date" in body and 'name="confirm_password"' not in body
    assert nothing_signed()


def test_an_ordinary_sign_page_keeps_its_gross_description_and_original_actions(
    client, drafted, signer
):
    client.force_login(signer)
    response = client.get(sign_url(drafted))
    assert not response.context["cytology_review"]
    body = content(main(response))
    assert "Gross description" in body and "Cytology" not in body
    assert 'name="confirm_password"' in html(response)
