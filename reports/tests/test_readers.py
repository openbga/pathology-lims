"""Who reads a signed version (reports.selectors) and its download (reports.views.download), and
the sign page's preview: every staff role sees that a version exists; only staff with a role who
hold Can view patient information read its content and PDF, each download an access record; the
stored bytes are checked against their checksums. Synthetic data only."""

import hashlib
import json
from dataclasses import fields

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.urls import reverse

from accounts.roles import ROLES
from cases.models import Case
from core.models import AccessRecord, RevealConfirmationRule
from reports import rules, selectors
from reports.content import build, canonical, checksum, seen_claim
from reports.models import ReportFile, ReportVersion
from reports.seen import read as read_claim
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, part_ids, sign
from signout.diagnosis import save_diagnosis
from signout.services import assign_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed(renderer, signer, drafted, identified):
    return sign(signer, drafted)


@pytest.fixture
def holder(make_user):
    """Staff with a role who hold Can view patient information."""
    return make_user("holder", "client_services", grant=True)


def tamper(sql, params):
    """Change a stored row the way only someone who controls the database can: with the rules'
    triggers disabled for this transaction (the test's, rolled back)."""
    table = sql.split()[1]
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        cursor.execute(sql, params)
        cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


# --- Who sees that a version exists -------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_every_staff_role_sees_that_the_version_exists(make_user, signed, drafted, role):
    reader = make_user(f"reader-{role}", role)
    (facts,) = selectors.case_versions(reader, drafted.pk)
    assert facts == signed
    assert (facts.number, facts.sequence, facts.kind_label) == (
        f"{drafted.number}-R1",
        1,
        "Original",
    )
    assert facts.signer == "signer" and facts.signed_at == ReportVersion.objects.get().signed_at
    # That the checksums are recorded, never their values, nor the PDF's size.
    assert (facts.content_sha256, facts.pdf_sha256, facts.size) == (None, None, None)
    assert not facts.checksums_shown
    assert selectors.version_facts(reader, facts.number) == facts
    # The facts hold no content.
    assert "content" not in {field.name for field in fields(selectors.VersionFacts)}


def stored_checksums():
    return {ReportVersion.objects.get().content_sha256, ReportFile.objects.get().pdf_sha256}


@pytest.mark.parametrize("role", ROLES)
def test_no_selector_answer_carries_a_checksum_to_a_reader_without_the_capability(
    make_user, signed, drafted, signer, role
):
    reader = make_user(f"no-sums-{role}", role)
    answers = [
        selectors.case_versions(reader, drafted.pk),
        selectors.version_facts(reader, signed.number),
        selectors.facts_by_pk(signed.pk, reader),
        signed,  # what the sign-out returned to its signer, who lacks the capability too
    ]
    try:  # the roles that read drafts: the preview carries a keyed claim, never a checksum
        answers.append(selectors.preview_content(reader, drafted.pk))
    except PermissionDenied:
        pass
    text = repr(answers)
    for value in stored_checksums():
        assert value not in text


def test_a_holder_of_the_capability_sees_the_checksums(holder, signed, drafted):
    (facts,) = selectors.case_versions(holder, drafted.pk)
    assert facts.checksums_shown
    assert facts.content_sha256 == ReportVersion.objects.get().content_sha256
    assert facts.pdf_sha256 == ReportFile.objects.get().pdf_sha256
    assert selectors.version_facts(holder, signed.number) == facts
    assert selectors.readable_version(holder, signed.number) == facts


def test_a_portal_account_or_an_account_without_a_role_reads_no_version(
    make_user, clinic, signed, drafted
):
    for reader in (make_user("portal-reader", client=clinic), make_user("no-role", grant=True)):
        with pytest.raises(PermissionDenied):
            selectors.case_versions(reader, drafted.pk)
        with pytest.raises(ReportVersion.DoesNotExist):
            selectors.version_content(reader, signed.number)
        with pytest.raises(ReportVersion.DoesNotExist):
            selectors.version_pdf(reader, signed.number)


def test_a_version_is_found_by_its_number_only(holder, signed):
    for number in (signed.number.lower(), f"{signed.number} ", str(signed.pk), None, 7):
        with pytest.raises(ReportVersion.DoesNotExist):
            selectors.version_facts(holder, number)


# --- Who reads the content and the PDF ----------------------------------------------------------


def test_a_holder_of_the_capability_reads_the_content(holder, signed):
    content = selectors.version_content(holder, signed.number)
    assert content["patient"]["family_name"] == "Zzcasefamily"
    assert content["patient"]["identifier"]["value"] == IDENTIFIER_VALUE
    assert selectors.may_read_content(holder)


@pytest.mark.parametrize("role", ROLES)
def test_staff_without_the_capability_read_neither_content_nor_pdf(make_user, signed, role):
    reader = make_user(f"plain-{role}", role)
    assert not selectors.may_read_content(reader)
    with pytest.raises(PermissionDenied):
        selectors.version_content(reader, signed.number)
    with pytest.raises(PermissionDenied):
        selectors.version_pdf(reader, signed.number)


def test_the_signer_without_the_capability_does_not_read_what_they_signed(signer, signed):
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, signed.number)


def test_a_holder_downloads_the_pdf_as_stored(holder, signed):
    facts, data = selectors.version_pdf(holder, signed.number)
    assert facts.restricted() == signed
    assert data == bytes(ReportFile.objects.with_pdf().get().pdf)
    assert hashlib.sha256(data).hexdigest() == facts.pdf_sha256


def test_a_damaged_content_is_not_shown(holder, signed):
    tamper(
        "UPDATE reports_reportversion SET content = %s WHERE id = %s",
        [json.dumps({"case": "changed"}), signed.pk],
    )
    with pytest.raises(selectors.Damaged, match=signed.number):
        selectors.version_content(holder, signed.number)


def test_a_damaged_pdf_is_not_sent(holder, signed):
    tamper(
        "UPDATE reports_reportfile SET pdf = %s WHERE version_id = %s",
        [b"%PDF-1.7 changed", signed.pk],
    )
    with pytest.raises(selectors.Damaged, match=signed.number):
        selectors.version_pdf(holder, signed.number)


def test_lists_never_load_the_content_or_the_pdf(signed):
    version = ReportVersion.objects.get()
    assert "content" in version.get_deferred_fields()
    assert "pdf" in ReportFile.objects.get().get_deferred_fields()


# --- The download -------------------------------------------------------------------------------


def download(client, user, number):
    client.force_login(user)
    return client.get(reverse("reports:download", args=[number]))


def test_the_address_and_the_file_name_carry_the_version_number_only(signed):
    assert reverse("reports:download", args=[signed.number]) == f"/reports/{signed.number}/pdf/"
    assert signed.filename == f"{signed.number}.pdf"


def test_a_holder_downloads_it_and_the_download_is_recorded(client, holder, signed):
    response = download(client, holder, signed.number)
    assert response.status_code == 200
    assert response.content == bytes(ReportFile.objects.with_pdf().get().pdf)
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == f'attachment; filename="{signed.number}.pdf"'
    assert response["Content-Length"] == str(ReportFile.objects.get().size)
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert response["X-Content-Type-Options"] == "nosniff"
    record = AccessRecord.objects.get()
    assert (record.kind, record.object_type, record.object_id, record.account_id) == (
        "file",
        "reports.reportversion",
        str(signed.pk),
        holder.pk,
    )
    assert record.capacity == "laboratory"


def test_staff_without_the_capability_are_refused_and_nothing_is_recorded(
    client, make_user, signed
):
    response = download(client, make_user("plain-patho", "pathologist"), signed.number)
    assert response.status_code == 403
    assert not AccessRecord.objects.exists()


def test_a_portal_account_or_an_unknown_version_is_not_found(client, make_user, clinic, signed):
    assert download(client, make_user("portal-dl", client=clinic), signed.number).status_code == 404
    holder = make_user("holder-dl", "supervisor", grant=True)
    assert download(client, holder, "S26-999999-R1").status_code == 404
    assert not AccessRecord.objects.exists()


def test_the_download_needs_a_signed_in_get(client, holder, signed):
    url = reverse("reports:download", args=[signed.number])
    response = client.get(url)
    assert response.status_code == 302 and "/accounts/login/" in response["Location"]
    client.force_login(holder)
    assert client.post(url).status_code == 405
    assert not AccessRecord.objects.exists()


@pytest.mark.confirmation
def test_the_first_reveal_confirmation_is_asked_before_the_download(client, holder, signed):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    response = download(client, holder, signed.number)
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account-confirm-reveal"))
    assert not AccessRecord.objects.exists()


def test_a_damaged_pdf_is_refused_and_not_recorded(client, holder, signed, caplog):
    tamper(
        "UPDATE reports_reportfile SET pdf = %s WHERE version_id = %s",
        [b"%PDF-1.7 changed", signed.pk],
    )
    response = download(client, holder, signed.number)
    assert response.status_code == 500
    assert b"does not match" in response.content and b"%PDF" not in response.content
    assert not AccessRecord.objects.exists()
    (record,) = [r for r in caplog.records if r.name == "reports.views"]
    assert record.getMessage() == "Report version PDF does not match its checksum."
    assert record.exc_info is None


# --- The sign page's preview --------------------------------------------------------------------


def test_the_preview_withholds_the_patient_and_checksums_everything(signer, drafted, identified):
    preview = selectors.preview_content(signer, drafted.pk)
    patient = preview.content["patient"]
    assert (patient["family_name"], patient["given_names"], patient["age"]) == (None, None, None)
    assert patient["identifier"] == {
        "scheme": "Medical record number",
        "issuer": "Example General Hospital",
        "value": None,
    }
    assert patient["number"] and patient["sex"] == "Female"
    assert not preview.revealed and preview.blockers == ()
    assert preview.number == f"{drafted.number}-R1"
    claim = read_claim(preview.seen)
    assert claim.content == seen_claim(build(drafted.pk))
    assert claim.content != checksum(canonical(build(drafted.pk)))
    assert checksum(canonical(build(drafted.pk))) not in preview.seen
    assert IDENTIFIER_VALUE not in json.dumps(preview.content)


def test_a_holder_reveals_the_patient_in_the_preview(viewer_signer, supervisor, ready_case, lab):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=viewer_signer.pk, seen=None)
    preview = selectors.preview_content(viewer_signer, ready_case.pk, reveal=True)
    assert preview.revealed and preview.content["patient"]["family_name"] == "Zzcasefamily"
    assert preview.seen == selectors.preview_content(viewer_signer, ready_case.pk).seen


def test_revealing_needs_the_capability(signer, drafted):
    with pytest.raises(PermissionDenied):
        selectors.preview_content(signer, drafted.pk, reveal=True)
    for flag in ("yes", 1, None):
        with pytest.raises(TypeError):
            selectors.preview_content(signer, drafted.pk, reveal=flag)


@pytest.mark.parametrize("role", ["histotechnologist", "client_services", "billing"])
def test_roles_that_do_not_read_drafts_have_no_preview(make_user, drafted, role):
    with pytest.raises(PermissionDenied):
        selectors.preview_content(make_user(f"no-drafts-{role}", role), drafted.pk)


@pytest.mark.parametrize("case_id", ["1", 1.0, True, None, 0, 2**63])
def test_an_id_that_is_not_one_names_no_case(signer, drafted, case_id):
    with pytest.raises(Case.DoesNotExist):
        selectors.preview_content(signer, case_id)
    with pytest.raises(Case.DoesNotExist):
        selectors.case_versions(signer, case_id)


def test_a_case_that_cannot_be_opened_has_no_preview(signer, drafted, make_user, clinic):
    with pytest.raises(Case.DoesNotExist):
        selectors.preview_content(signer, drafted.pk + 1000)
    with pytest.raises(PermissionDenied):
        selectors.preview_content(make_user("portal-pv", client=clinic), drafted.pk)


def test_the_preview_says_why_the_reader_cannot_sign(
    make_user, supervisor, signer, assigned, pathologist
):
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=part_ids(assigned)[:1], text="B.")
    preview = selectors.preview_content(signer, assigned.pk)
    assert preview.blockers == (rules.NOT_COVERED.format(parts="B"),)
    # Another pathologist without the capability: neither theirs nor allowed.
    other = selectors.preview_content(pathologist, assigned.pk)
    assert rules.NO_CAPABILITY in other.blockers
    assert any("assigned to signer" in blocker for blocker in other.blockers)
    # A supervisor reads it, and is no pathologist.
    assert rules.NOT_ALLOWED in selectors.preview_content(supervisor, assigned.pk).blockers


def test_the_preview_of_a_signed_case_says_so(signer, drafted, signed):
    preview = selectors.preview_content(signer, drafted.pk)
    assert preview.blockers == (rules.ALREADY.format(number=signed.number),)


def test_the_preview_says_whether_a_code_is_asked(signer, drafted, make_user):
    assert not selectors.preview_content(signer, drafted.pk).asks_code
    TOTP.activate(signer, generate_totp_secret())
    assert selectors.preview_content(signer, drafted.pk).asks_code


def test_without_the_laboratory_profile_the_preview_says_so(signer, drafted, lab):
    lab.delete()
    preview = selectors.preview_content(signer, drafted.pk)
    assert preview.content is None and preview.seen == ""
    assert rules.NO_LABORATORY in preview.blockers


def test_a_colleague_with_the_capability_is_told_whose_case_it_is(make_user, drafted):
    colleague = grant_sign_out(make_user("colleague-pv", "pathologist"))
    (blocker,) = selectors.preview_content(colleague, drafted.pk).blockers
    assert "assigned to signer" in blocker
