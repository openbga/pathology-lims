"""The sign page (reports:sign), a version's page (reports:version), and what the case's
Pathologist page and case page show of sign-out and the report: who sees what by role and
capability, each refusal redrawn from a new reading with nothing signed, the stale claim, no
password kept, no patient value in an address or a message, no checksum value without the
capability, and answers never stored. Rendering needs WeasyPrint's libraries (tests/test_pdf.py).
Synthetic data only."""

import re
from html import unescape

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.messages import get_messages
from django.urls import reverse

from accounts.roles import ROLES, effective_roles
from accounts.tests.test_confirm_identity import code_for
from cases.tests.conftest import PASSWORD
from core.models import AccessRecord, RevealConfirmationRule
from reports import rules
from reports.models import ReportFile, ReportVersion
from reports.selectors import preview_content
from reports.services import CHANGED
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, nothing_signed, part_ids, sign
from reports.views import OUT_OF_DATE
from signout.diagnosis import save_diagnosis
from signout.models import Diagnosis
from signout.permissions import can_read_drafts
from signout.tests.test_review_diagnosis_round1_pages import header, more_links, primary_link

pytestmark = pytest.mark.django_db

WRONG = "wrong-guess-729"
PATIENT_VALUES = ("Zzcasefamily", "Qqcasegiven", IDENTIFIER_VALUE)


@pytest.fixture(autouse=True)
def renders(request):
    request.getfixturevalue("renderer")


@pytest.fixture
def holder(make_user):
    """Staff with a role who hold Can view patient information."""
    return make_user("page-holder", "supervisor", grant=True)


@pytest.fixture
def signed(signer, drafted, identified):
    return sign(signer, drafted)


def html(response):
    return unescape(response.content.decode())


def sign_url(case):
    return reverse("reports:sign", args=[case.pk])


def version_url(number):
    return reverse("reports:version", args=[number])


def case_url(case):
    return reverse("signout:case", args=[case.pk])


def seen_on(response):
    return re.search(r'name="seen" value="([^"]*)"', response.content.decode()).group(1)


def no_patient_value(text):
    for value in PATIENT_VALUES:
        assert value not in text, value
    return True


def stored_checksums():
    return {ReportVersion.objects.get().content_sha256, ReportFile.objects.get().pdf_sha256}


def post(client, case, *, password=PASSWORD, seen=None, **extra):
    if seen is None:
        seen = seen_on(client.get(sign_url(case)))
    return client.post(sign_url(case), {"seen": seen, "confirm_password": password, **extra})


def access_kinds(model):
    return sorted(AccessRecord.objects.filter(object_type=model).values_list("kind", flat=True))


# --- The sign page ------------------------------------------------------------------------------


def test_the_sign_page_shows_the_report_to_sign_and_asks_for_the_password(
    client, signer, drafted, identified
):
    client.force_login(signer)
    response = client.get(sign_url(drafted))
    assert response.status_code == 200
    text = html(response)
    preview = preview_content(signer, drafted.pk)
    assert f"Sign out {drafted.number}" in text and f"{drafted.number}-R1" in text
    assert "Signed out" in text and "Compound melanocytic nevus." in text
    assert 'name="confirm_password"' in text and 'type="password"' in text
    assert 'name="confirm_code"' not in text
    assert seen_on(response) == preview.seen
    # The patient's names, identifier value and age are withheld; the identifier's scheme shows.
    assert no_patient_value(text) and "Medical record number" in text
    assert "no-store" in response["Cache-Control"]
    assert access_kinds("cases.case") == ["record"]


def test_a_holder_reveals_the_name_through_the_existing_reveal(
    client, viewer_signer, supervisor, ready_case, identified, lab
):
    from signout.services import assign_case

    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=viewer_signer.pk, seen=None)
    client.force_login(viewer_signer)
    text = html(client.get(sign_url(ready_case)))
    assert reverse("patients:reveal", args=[ready_case.patient_id, "name"]) in text
    assert reverse("cases:collection-age", args=[ready_case.pk]) in text
    assert no_patient_value(text)


def test_a_case_that_cannot_be_signed_yet_says_why_and_asks_for_nothing(
    client, signer, assigned, identified
):
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=part_ids(assigned)[:1], text="A.")
    client.force_login(signer)
    text = html(client.get(sign_url(assigned)))
    assert rules.NOT_COVERED.format(parts="B") in text
    assert 'name="confirm_password"' not in text


@pytest.mark.parametrize("role", ROLES)
def test_who_opens_the_sign_page(client, make_user, drafted, role):
    reader = make_user(f"sign-reader-{role}", role)
    client.force_login(reader)
    response = client.get(sign_url(drafted))
    if can_read_drafts(effective_roles(reader)):
        assert response.status_code == 200
        # Not the case's pathologist: the reasons, and no password field.
        assert 'name="confirm_password"' not in html(response)
    else:
        assert response.status_code == 403
        assert not AccessRecord.objects.exists()


def test_a_portal_account_or_an_unknown_case_is_refused(client, make_user, clinic, drafted):
    client.force_login(make_user("portal-sign", client=clinic))
    for response in (client.get(sign_url(drafted)), post(client, drafted, seen="0" * 64)):
        assert response.status_code in (302, 403, 404)
    client.force_login(make_user("sign-super", "supervisor"))
    assert client.get(reverse("reports:sign", args=[drafted.pk + 1000])).status_code == 404
    assert nothing_signed()


def test_the_sign_page_needs_a_signed_in_get_or_post(client, signer, drafted):
    response = client.get(sign_url(drafted))
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    client.force_login(signer)
    assert client.put(sign_url(drafted)).status_code == 405


# --- Signing ------------------------------------------------------------------------------------


def test_signing_issues_the_version_and_goes_to_its_page(client, signer, drafted, identified):
    client.force_login(signer)
    response = post(client, drafted)
    version = ReportVersion.objects.get()
    assert response.status_code == 302
    assert response["Location"] == version_url(version.number)
    assert "no-store" in response["Cache-Control"]
    (message,) = [str(message) for message in get_messages(response.wsgi_request)]
    assert message == f"Case {drafted.number} signed out. Report {version.number} is issued."
    # Nothing of the patient, the password or a checksum in the address or the message.
    for text in (response["Location"], message):
        assert no_patient_value(text) and PASSWORD not in text
        for value in stored_checksums():
            assert value not in text


def test_a_wrong_password_is_named_and_nothing_is_signed_or_kept(
    client, signer, drafted, identified
):
    client.force_login(signer)
    response = post(client, drafted, password=WRONG)
    assert response.status_code == 200
    text = html(response)
    assert "Incorrect password." in text and WRONG not in text and PASSWORD not in text
    assert 'name="confirm_password"' in text
    assert seen_on(response) == preview_content(signer, drafted.pk).seen
    assert "no-store" in response["Cache-Control"]
    assert nothing_signed()


def test_no_password_is_asked_for_again(client, signer, drafted):
    client.force_login(signer)
    text = html(post(client, drafted, password=""))
    assert "Enter your password to sign out this case." in text
    assert nothing_signed()


def test_a_case_changed_since_the_page_was_drawn_shows_the_new_report(
    client, signer, drafted, identified
):
    client.force_login(signer)
    seen = seen_on(client.get(sign_url(drafted)))
    draft = Diagnosis.objects.filter(case=drafted).order_by("pk").first()
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        parts=[part_ids(drafted)[0]],
        text="Dysplastic nevus, mild atypia.",
        diagnosis_id=draft.pk,
        expected_revision=draft.revision,
    )
    response = post(client, drafted, seen=seen)
    text = html(response)
    assert response.status_code == 200 and CHANGED in text
    assert "Dysplastic nevus, mild atypia." in text
    new = seen_on(response)
    assert new != seen and new == preview_content(signer, drafted.pk).seen
    assert PASSWORD not in text
    assert nothing_signed()
    # Signing again with the new claim signs the case as it now stands.
    assert post(client, drafted, seen=new).status_code == 302
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("seen", ["", "0" * 64, "not-a-claim", "A" * 64])
def test_a_claim_the_page_did_not_make_is_refused_as_out_of_date(client, signer, drafted, seen):
    client.force_login(signer)
    response = post(client, drafted, seen=seen)
    text = html(response)
    assert OUT_OF_DATE in text and CHANGED not in text
    assert seen_on(response) == preview_content(signer, drafted.pk).seen
    assert nothing_signed()


def test_a_code_is_asked_where_the_account_has_an_authenticator(client, signer, drafted):
    secret = generate_totp_secret()
    TOTP.activate(signer, secret)
    client.force_login(signer)
    response = client.get(sign_url(drafted))
    assert 'name="confirm_code"' in html(response)
    refused = post(client, drafted, seen=seen_on(response))
    assert "Enter a code from your authenticator app" in html(refused)
    assert nothing_signed()
    code = code_for(secret)
    done = post(client, drafted, seen=seen_on(refused), confirm_code=code)
    assert done.status_code == 302 and ReportVersion.objects.exists()
    assert code not in done["Location"]


def test_a_colleague_is_told_whose_case_it_is_and_nothing_is_signed(
    client, make_user, drafted, signer
):
    colleague = grant_sign_out(make_user("colleague-page", "pathologist"))
    client.force_login(colleague)
    seen = preview_content(signer, drafted.pk).seen
    text = html(post(client, drafted, seen=seen))
    assert "assigned to signer" in text and "only the case's pathologist" in text
    assert nothing_signed()


def test_the_case_pathologist_without_the_capability_is_told_so(
    client, make_user, supervisor, ready_case, lab
):
    from signout.services import assign_case

    plain = make_user("plain-page-patho", "pathologist")
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=plain.pk, seen=None)
    for pk in part_ids(ready_case):
        save_diagnosis(actor=plain, case_id=ready_case.pk, parts=[pk], text="Nevus.")
    client.force_login(plain)
    text = html(client.get(sign_url(ready_case)))
    assert rules.NO_CAPABILITY in text and 'name="confirm_password"' not in text
    response = post(client, ready_case, seen=preview_content(plain, ready_case.pk).seen)
    assert rules.NO_CAPABILITY in html(response)
    assert nothing_signed()


def test_a_role_that_does_not_read_drafts_cannot_post(client, make_user, drafted):
    from accounts.models import SignInEvent

    client.force_login(make_user("sign-histo", "histotechnologist"))
    assert post(client, drafted, password=WRONG, seen="0" * 64).status_code == 403
    # Refused before the password was checked: no failed re-authentication counted.
    assert not SignInEvent.objects.filter(kind=SignInEvent.Kind.REAUTHENTICATION_FAILED).exists()
    assert nothing_signed()


def test_a_signed_case_says_so_on_the_sign_page(client, signer, signed, drafted):
    """A signed case's sign page leads to its issued version (review round 1, SO05)."""
    client.force_login(signer)
    response = client.get(sign_url(drafted), follow=True)
    assert response.redirect_chain == [(reverse("reports:version", args=[signed.number]), 302)]
    text = html(response)
    assert rules.ALREADY.format(number=signed.number) in text
    assert 'name="confirm_password"' not in text


# --- What is recorded of a sign page: what was served, once -------------------------------------


def test_a_refused_post_records_the_one_page_it_draws(client, signer, drafted, identified):
    client.force_login(signer)
    shown = seen_on(client.get(sign_url(drafted)))
    assert access_kinds("cases.case") == ["record"]
    response = post(client, drafted, password=WRONG, seen=shown)
    assert response.status_code == 200
    assert access_kinds("cases.case") == ["record", "record"]
    assert not AccessRecord.objects.exclude(object_type="cases.case").exists()


def test_a_signature_records_no_sign_page_and_the_version_page_its_own(
    client, signer, drafted, identified
):
    client.force_login(signer)
    shown = seen_on(client.get(sign_url(drafted)))
    response = post(client, drafted, seen=shown)
    assert response.status_code == 302 and access_kinds("cases.case") == ["record"]
    client.get(response["Location"])
    # The signer without Can view patient information was served the version's facts only.
    assert access_kinds("reports.reportversion") == ["record"]
    assert not AccessRecord.objects.exclude(
        object_type__in=["reports.reportversion", "cases.case"]
    ).exists()


def test_the_claim_carries_ids_counts_and_a_keyed_digest_only(client, signer, drafted, identified):
    from reports.seen import read

    client.force_login(signer)
    shown = seen_on(client.get(sign_url(drafted)))
    assert no_patient_value(shown)
    claim = read(shown)
    assert {type(value) for value in vars(claim).values()} <= {int, str}
    assert len(claim.content) == 64


def test_a_damaged_content_records_the_page_and_no_reveal(client, holder, signed, caplog):
    from reports.tests.test_readers import tamper

    tamper("UPDATE reports_reportversion SET content = %s", ["{}"])
    client.force_login(holder)
    response = client.get(version_url(signed.number))
    assert response.status_code == 200 and "does not match the checksum" in html(response)
    assert access_kinds("reports.reportversion") == ["record"]
    (record,) = [r for r in caplog.records if r.name == "reports.views"]
    assert record.getMessage() == "Report version content does not match its checksum."
    assert record.exc_info is None


# --- A version's page ---------------------------------------------------------------------------


def test_a_holder_reads_the_version_as_signed(client, holder, signed, drafted):
    client.force_login(holder)
    response = client.get(version_url(signed.number))
    assert response.status_code == 200
    text = html(response)
    assert "Zzcasefamily" in text and IDENTIFIER_VALUE in text
    assert re.search(r"<main[^>]*\bdata-vr-forget-content\b", text)
    assert "Compound melanocytic nevus." in text and "Signed out" in text
    assert reverse("reports:download", args=[signed.number]) in text
    for value in stored_checksums():
        assert value in text
    assert "no-store" in response["Cache-Control"]
    assert access_kinds("reports.reportversion") == ["record", "revealed"]


def test_the_version_page_shows_the_content_as_signed_not_the_live_case(
    client, holder, signer, signed, drafted, supervisor
):
    from patients.services import update_patient

    # A signed-out case takes no correction of its own (cases.corrections); its patient's record
    # still changes, and the version shows the name as it was signed.
    patient = drafted.patient
    patient.refresh_from_db()
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name="Zzchangedaftersigning",
        reason="Synthetic spelling correction.",
    )
    client.force_login(holder)
    text = html(client.get(version_url(signed.number)))
    assert "Zzchangedaftersigning" not in text and "Zzcasefamily" in text


@pytest.mark.parametrize("role", ROLES)
def test_staff_without_the_capability_see_the_facts_and_no_checksum_value(
    client, make_user, signed, drafted, role
):
    client.force_login(make_user(f"version-{role}", role))
    response = client.get(version_url(signed.number))
    assert response.status_code == 200
    text = html(response)
    assert signed.number in text and "signer" in text and "Checksum recorded" in text
    assert "data-vr-forget-content" not in text
    assert no_patient_value(text) and "Compound melanocytic nevus." not in text
    for value in stored_checksums():
        assert value not in text
    assert reverse("reports:download", args=[signed.number]) not in text
    assert access_kinds("reports.reportversion") == ["record"]


def test_a_portal_account_or_an_unknown_version_is_not_found(
    client, make_user, clinic, holder, signed
):
    client.force_login(make_user("portal-version", client=clinic))
    assert client.get(version_url(signed.number)).status_code in (302, 404)
    client.force_login(holder)
    assert client.get(version_url("S26-999999-R1")).status_code == 404
    assert client.get(f"/reports/{signed.number.lower()}/").status_code == 404
    assert not AccessRecord.objects.exists()


@pytest.mark.confirmation
def test_with_the_confirmation_rule_a_holder_confirms_before_the_content(client, holder, signed):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(holder)
    text = html(client.get(version_url(signed.number)))
    assert reverse("account-confirm-reveal") in text
    assert no_patient_value(text)
    assert access_kinds("reports.reportversion") == ["record"]


# --- The Pathologist page and the case page -----------------------------------------------------


def test_the_case_pathologist_is_offered_sign_out(client, signer, drafted):
    client.force_login(signer)
    response = client.get(case_url(drafted))
    text = html(response)
    assert re.search(rf'<a class="btn btn-primary" href="{sign_url(drafted)}">Sign out</a>', text)
    actions = header(response)
    assert more_links(actions) == [("Call log", reverse("reports:call_log", args=[drafted.pk]))]
    assert primary_link(actions) == ("Sign out", sign_url(drafted))


def test_where_signing_is_not_possible_yet_the_pathologist_page_says_why(
    client, signer, make_user, assigned
):
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=part_ids(assigned)[:1], text="A.")
    client.force_login(signer)
    text = html(client.get(case_url(assigned)))
    assert sign_url(assigned) not in text
    assert "Not ready to sign out" in text and rules.NOT_COVERED.format(parts="B") in text
    colleague = grant_sign_out(make_user("colleague-case", "pathologist"))
    client.force_login(colleague)
    assert "assigned to signer" in html(client.get(case_url(assigned)))
    client.force_login(make_user("plain-case-patho", "pathologist"))
    assert rules.NO_CAPABILITY in html(client.get(case_url(assigned)))


def test_slides_still_to_check_are_named(client, signer, slide_case, histotechnologist):
    from histology.checking import reject_slide

    case, slide = slide_case
    client.force_login(signer)
    assert sign_url(case) in html(client.get(case_url(case)))
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=True,
    )
    text = html(client.get(case_url(case)))
    assert sign_url(case) not in text
    assert "only a case that is Ready for review (every slide checked" in text


def test_a_signed_out_case_offers_no_work_and_lists_its_version(
    client, signer, supervisor, signed, drafted
):
    client.force_login(supervisor)
    text = html(client.get(case_url(drafted)))
    assert "Signed out" in text and version_url(signed.number) in text
    for route in ("signout:assign", "signout:take", "signout:diagnosis-new", "signout:preview"):
        assert reverse(route, args=[drafted.pk]) not in text, route
    assert sign_url(drafted) not in text
    for value in stored_checksums():
        assert value not in text


@pytest.mark.parametrize("role", ROLES)
def test_the_case_page_lists_the_versions_for_every_staff_role(
    client, make_user, signed, drafted, role
):
    client.force_login(make_user(f"case-{role}", role))
    response = client.get(reverse("cases:detail", args=[drafted.pk]))
    text = html(response)
    assert 'id="report-versions-heading"' in text and version_url(signed.number) in text
    assert no_patient_value(text)
    for value in stored_checksums():
        assert value not in text


def test_a_case_without_a_version_lists_none(client, supervisor, drafted):
    client.force_login(supervisor)
    text = html(client.get(reverse("cases:detail", args=[drafted.pk])))
    assert 'id="report-versions-heading"' not in text
