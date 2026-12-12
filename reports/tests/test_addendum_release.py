"""Authorized signing, review evidence and preservation of a synthetic signed case."""

import hashlib
import json
import subprocess
from datetime import timedelta

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import CapabilityEnd, SignInEvent, SignInFactor, User
from accounts.roles import SIGN_OUT_CAPABILITY
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from cases.status import status_of
from core import signoffs
from core.audit import record_event
from core.models import AuditEvent, SignOff
from core.pdf import RenderError
from patients.services import update_patient
from reports import content, services
from reports.models import (
    ADDENDUM_RESULTS_MAX,
    ADDENDUM_TEXT_MAX,
    Report,
    ReportFile,
    ReportVersion,
)
from reports.selectors import version_content, version_pdf
from reports.stage import SIGNED_OUT
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import (
    IDENTIFIER_VALUE,
    PASSWORD,
    grant_sign_out,
    poppler_program,
    sign,
    signed_in,
)
from reports.tests.test_readers import tamper
from reports.tests.test_seen import cancelled

pytestmark = pytest.mark.django_db

TEXT = "Additional findings."
RESULTS = "Further work completed."


@pytest.fixture
def original(synthetic_pdf, signer, drafted, identified):
    return sign(signer, drafted)


def assert_only_original():
    assert Report.objects.count() == ReportVersion.objects.count() == 1
    assert SignOff.objects.count() == ReportFile.objects.count() == 1
    assert not AuditEvent.objects.filter(action="report.addendum_signed").exists()


def review(signer, case, target, **changes):
    return services.preview_addendum(signer, case.pk, target.pk, **({"text": TEXT} | changes))


def test_a_real_release_keeps_both_signed_files_and_attributes_each_section(
    signer, viewer_signer, drafted, identified, renderer
):
    first = sign(signer, drafted)
    first_facts, first_pdf = version_pdf(viewer_signer, first.number)
    first_body = ReportVersion.objects.with_content().get(pk=first.pk).content
    with pytest.raises(ValidationError) as unsupported:
        addendum(viewer_signer, drafted, first, results="Private \ue000")
    assert unsupported.value.code == "unprintable"
    assert "further-work results" in str(unsupported.value)
    assert "Private" not in str(unsupported.value)
    assert_only_original()
    second = addendum(viewer_signer, drafted, first, text=TEXT, results=RESULTS)
    second_facts, second_pdf = version_pdf(viewer_signer, second.number)
    assert second_facts.pdf_sha256 == hashlib.sha256(second_pdf).hexdigest()
    assert first_facts.pdf_sha256 != second_facts.pdf_sha256
    assert version_pdf(viewer_signer, first.number) == (first_facts, first_pdf)
    assert ReportVersion.objects.with_content().get(pk=first.pk).content == first_body

    def read(pdf):
        data = subprocess.check_output([poppler_program("pdftotext"), "-raw", "-", "-"], input=pdf)
        return " ".join(data.decode().split())

    earlier, later = read(first_pdf), read(second_pdf)
    assert TEXT not in earlier and RESULTS not in earlier
    for expected in (IDENTIFIER_VALUE, "Compound melanocytic nevus.", "Signed out by signer"):
        assert expected in earlier and expected in later
    for expected in (
        second.number,
        f"Addendum to {first.number}",
        TEXT,
        RESULTS,
        "Addendum signed by signer-viewer",
        f"Original report {first.number}",
    ):
        assert expected in later


def test_another_pathologist_can_sign_without_reopening_the_case_or_reading_its_identity(
    drafted, signer, original, supervisor, make_user, identified, lab
):
    colleague = grant_sign_out(make_user("synthetic-colleague", "pathologist"))
    issued = version_content(supervisor, original.number)
    first_file = version_pdf(supervisor, original.number)
    shown = review(colleague, drafted, original, results=RESULTS)
    assert shown.target_number == original.number
    assert shown.number == f"{drafted.number}-R2"
    assert shown.signer == signoffs.name_of(colleague)
    assert (shown.text, shown.results, shown.destinations) == (TEXT, RESULTS, ())
    for private in (IDENTIFIER_VALUE, identified.family_name, first_file[0].content_sha256):
        assert private not in repr(shown)
    update_patient(
        actor=supervisor,
        patient_id=identified.pk,
        expected_revision=identified.revision,
        family_name="Zzcorrectedlater",
        reason="Synthetic spelling change.",
    )
    lab.name = "Example New Laboratory"
    lab.save()
    added = addendum(colleague, drafted, original, results=RESULTS, seen=shown.seen)
    assert (added.number, added.signed_by_pk, added.kind) == (
        shown.number,
        colleague.pk,
        "addendum",
    )
    assert (added.content_sha256, added.pdf_sha256, added.size) == (None, None, None)
    with pytest.raises(PermissionDenied):
        version_content(colleague, added.number)
    with pytest.raises(PermissionDenied):
        version_pdf(colleague, added.number)
    assert status_of(colleague, drafted) == SIGNED_OUT
    assert drafted.assignments.get().pathologist_id == signer.pk
    assert Report.objects.count() == 1
    assert version_content(supervisor, original.number) == issued
    assert version_pdf(supervisor, original.number) == first_file
    document = version_content(supervisor, added.number)
    for key in issued.keys() - {"version", "signature"}:
        assert document[key] == issued[key]
    assert document["version"] == {"number": added.number, "sequence": 2, "kind": "addendum"}
    assert document["addition"] == {
        "target": original.number,
        "original": {"version": issued["version"], "signature": issued["signature"]},
        "text": TEXT,
        "results": RESULTS,
        "changes": ["Addendum text", "Further-work results"],
    }
    assert document["signature"] == {
        "signer": {"name": shown.signer, "id": colleague.pk},
        "meaning": "Addendum signed",
        "signed_at": content.local_instant(added.signed_at),
    }
    version = ReportVersion.objects.with_content().get(pk=added.pk)
    assert version.supplements_id == original.pk
    assert content.canonical(document) == version.content
    assert version.content_sha256 == content.checksum(version.content)
    checked, pdf = version_pdf(supervisor, added.number)
    assert checked.pdf_sha256 == hashlib.sha256(pdf).hexdigest()
    assert checked.size == len(pdf) and pdf != first_file[1]
    signed = version.signoff
    assert signoffs.intact(signed) and signed.meaning == "addendum_signed"
    assert signed.record_id == version.pk and signed.signed_at == added.signed_at
    assert signoffs.signed(signed)["record"] == {
        "case": drafted.number,
        "version": added.number,
        "content_sha256": checked.content_sha256,
        "pdf_sha256": checked.pdf_sha256,
    }
    event = AuditEvent.objects.get(action="report.addendum_signed")
    assert (event.actor, event.object_type, event.object_id) == (
        colleague,
        "reports.reportversion",
        str(added.pk),
    )
    assert event.after == {
        "case": drafted.number,
        "number": added.number,
        "sequence": 2,
        "kind": "addendum",
        "signed_at": content.iso_instant(added.signed_at),
        "signoff": signed.pk,
        "supplements": original.pk,
    }
    assert not event.reason and not event.before
    for private in (TEXT, RESULTS, IDENTIFIER_VALUE, identified.given_names):
        assert private not in signed.content


def test_repeated_targets_and_a_supplement_to_an_addendum_keep_the_original_attribution(
    original, signer, viewer_signer, drafted, monkeypatch
):
    second = addendum(viewer_signer, drafted, original, text="Second version.")
    assert second.checksums_shown
    monkeypatch.setattr(services, "_database_clock", lambda: original.signed_at)
    third = addendum(signer, drafted, original, text="Third version.")
    fourth = addendum(signer, drafted, second, text="  A\r\nB  ", results="  ")
    assert (second.sequence, third.sequence, fourth.sequence) == (2, 3, 4)
    assert second.signed_at == third.signed_at == fourth.signed_at
    assert list(
        ReportVersion.objects.filter(supplements_id=original.pk).values_list("pk", flat=True)
    ) == [second.pk, third.pk]
    final = version_content(viewer_signer, fourth.number)
    addition = final["addition"]
    assert addition["target"] == second.number
    assert addition["original"]["version"]["number"] == original.number
    assert addition["original"]["signature"]["signer"]["id"] == signer.pk
    assert addition["text"] == "A\nB" and addition["results"] == ""
    assert addition["changes"] == ["Addendum text"]
    assert "Second version." not in json.dumps(final)
    assert "Third version." not in json.dumps(final)


def test_only_a_current_pathologist_with_an_explicit_grant_may_preview_or_sign(
    original, signer, drafted, make_user, clinic
):
    shown = review(signer, drafted, original)
    stale = grant_sign_out(make_user("formerly-active", "pathologist"))
    User.objects.filter(pk=stale.pk).update(is_active=False)
    for account in (
        stale,
        grant_sign_out(make_user("example-admin", "admin", is_superuser=True)),
        grant_sign_out(make_user("example-staff", "supervisor")),
        make_user("example-trainee", "pathologist", is_superuser=True),
        make_user("example-portal", client=clinic),
    ):
        with pytest.raises(PermissionDenied):
            review(account, drafted, original)
        with pytest.raises(PermissionDenied):
            addendum(account, drafted, original, seen=shown.seen)
    with pytest.raises(PermissionDenied):
        addendum(signer, drafted, original, seen=shown.seen, request_user=stale)
    with pytest.raises(PermissionDenied):
        services.sign_addendum(
            actor=signer,
            case_id=drafted.pk,
            target_id=original.pk,
            text=TEXT,
            password=PASSWORD,
            seen=shown.seen,
        )
    assert_only_original()


def test_an_expired_personal_grant_is_refused_and_an_explicit_group_grant_counts(
    original, signer, drafted
):
    seen = review(signer, drafted, original).seen
    permission = signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY)
    CapabilityEnd.objects.create(
        user=signer, permission=permission, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not services.can_add_addendum(signer)
    with pytest.raises(PermissionDenied):
        review(signer, drafted, original)
    with pytest.raises(PermissionDenied):
        addendum(signer, drafted, original, seen=seen)
    assert_only_original()
    Group.objects.get(name="pathologist").permissions.add(permission)
    assert services.can_add_addendum(signer)
    assert addendum(signer, drafted, original).sequence == 2


def test_the_review_binds_the_signer_case_version_and_text_and_never_replays(
    original, signer, drafted, viewer_signer, another_case, settings
):
    seen = review(signer, drafted, original).seen
    assert len(seen) == 64 and seen == review(signer, drafted, original).seen
    with pytest.raises(ValidationError):
        review(signer, another_case, original)
    with pytest.raises(ValidationError):
        addendum(signer, another_case, original, seen=seen)
    with pytest.raises(ValidationError):
        addendum(viewer_signer, drafted, original, seen=seen)
    for changed in (
        {"text": "Different findings."},
        {"results": RESULTS},
        {"seen": "0" * 64},
        {"seen": ""},
        {"seen": "é" * 64},
    ):
        with pytest.raises(ValidationError) as refused:
            addendum(signer, drafted, original, **({"seen": seen} | changed))
        assert refused.value.code == "changed"
    assert_only_original()
    key = settings.SECRET_KEY
    settings.SECRET_KEY = f"{key}-changed"
    assert seen != review(signer, drafted, original).seen
    settings.SECRET_KEY = key
    second = addendum(signer, drafted, original, seen=seen)
    with pytest.raises(ValidationError) as replay:
        addendum(signer, drafted, original, seen=seen)
    assert replay.value.code == "changed"
    again = review(signer, drafted, original).seen
    assert again != seen
    with pytest.raises(ValidationError) as switched:
        addendum(signer, drafted, second, seen=again)
    assert switched.value.code == "changed"
    assert ReportVersion.objects.count() == 2


def test_changing_a_signers_display_name_and_changing_it_back_requires_a_new_review(
    original, signer, drafted, supervisor
):
    shown = review(signer, drafted, original)
    for name in ("Example", signer.first_name):
        User.objects.filter(pk=signer.pk).update(first_name=name)
        record_event(actor=supervisor, action="account.updated", obj=signer, after={})
    assert review(signer, drafted, original).signer == shown.signer
    with pytest.raises(ValidationError) as refused:
        addendum(signer, drafted, original, seen=shown.seen)
    assert refused.value.code == "changed"
    assert_only_original()


def test_a_preceding_cancelled_stage_prevents_review_and_signature(
    original, signer, drafted, monkeypatch
):
    shown = review(signer, drafted, original)
    cancelled(monkeypatch, drafted)
    assert status_of(signer, drafted) == "cancelled"
    with pytest.raises(ValidationError):
        review(signer, drafted, original)
    with pytest.raises(ValidationError):
        addendum(signer, drafted, original, seen=shown.seen)
    assert_only_original()


@pytest.mark.parametrize(
    "field,value",
    [
        ("text", ""),
        ("text", " \t\n\u00a0"),
        ("text", "invalid\x00text"),
        ("text", None),
        ("text", {"diagnoses": []}),
        ("text", "ok\ud800"),
        ("results", True),
        ("text", "x" * (ADDENDUM_TEXT_MAX + 1)),
        ("results", "x" * (ADDENDUM_RESULTS_MAX + 1)),
    ],
    ids=["empty", "spaces", "nul", "missing", "object", "surrogate", "boolean", "text", "results"],
)
def test_only_valid_addendum_text_is_reviewed_or_signed(original, signer, drafted, field, value):
    with pytest.raises(ValidationError) as refused:
        review(signer, drafted, original, **{field: value})
    assert set(refused.value.message_dict) == {field}
    with pytest.raises(ValidationError) as refused:
        addendum(signer, drafted, original, seen="0" * 64, **{field: value})
    assert set(refused.value.message_dict) == {field}
    assert_only_original()


@pytest.mark.parametrize("part", ["bytes", "checksum", "signoff", "file", "size"])
def test_a_damaged_target_never_supplies_a_new_document(original, signer, drafted, part):
    seen = review(signer, drafted, original).seen
    corrupt = '{"case":"damaged"}'
    if part == "signoff":
        tamper("UPDATE core_signoff SET checksum = %s", ["0" * 64])
    elif part == "file":
        tamper("UPDATE reports_reportfile SET pdf = %s", [b"%PDF-1.7 altered"])
    elif part == "size":
        tamper("UPDATE reports_reportfile SET size = size + 1", [])
    elif part == "checksum":
        tamper(
            "UPDATE reports_reportversion SET content = %s, content_sha256 = %s",
            [corrupt, content.checksum(corrupt)],
        )
    else:
        tamper("UPDATE reports_reportversion SET content = %s", [corrupt])
    with pytest.raises(ValidationError) as refusal:
        review(signer, drafted, original)
    assert refusal.value.code == "damaged"
    with pytest.raises(ValidationError) as refusal:
        addendum(signer, drafted, original, seen=seen)
    assert refusal.value.code == "damaged"
    assert_only_original()


def test_the_grant_is_rechecked_after_the_case_and_report_are_locked(
    original, signer, drafted, monkeypatch
):
    """Simulate a denial on the final reading without moving the transaction clock."""
    seen = review(signer, drafted, original).seen
    locked = []

    def track(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "FOR UPDATE" in sql:
            # The scoped report query also names cases_case in a subquery.
            table = sql.partition(" FROM ")[2].split(" ", 1)[0].strip('"')
            if table in ("cases_case", "reports_report"):
                locked.append(table)
        return result

    granted = services.has_capability

    def now_ended(account, code):
        if code == SIGN_OUT_CAPABILITY and "reports_report" in locked:
            return False
        return granted(account, code)

    monkeypatch.setattr(services, "has_capability", now_ended)
    with connection.execute_wrapper(track), pytest.raises(PermissionDenied):
        addendum(signer, drafted, original, seen=seen)
    assert locked == ["cases_case", "reports_report"]
    assert_only_original()


@pytest.mark.django_db(transaction=True)
def test_confirming_inside_another_transaction_is_refused(original, signer, drafted):
    seen = review(signer, drafted, original).seen
    with pytest.raises(RuntimeError), transaction.atomic():
        addendum(signer, drafted, original, seen=seen)
    assert_only_original()


@pytest.mark.django_db(transaction=True)
@pytest.mark.confirmation
def test_password_and_authenticator_are_required_and_failed_attempts_commit(
    original, signer, drafted
):
    secret = with_authenticator(signer)
    assert review(signer, drafted, original).asks_code
    for field, options in (
        ("password", {"password": ""}),
        ("otp", {}),
        ("password", {"password": "wrong-example", "otp": wrong_code(secret)}),
        ("otp", {"otp": wrong_code(secret)}),
    ):
        with pytest.raises(ValidationError) as refusal:
            addendum(signer, drafted, original, **options)
        assert set(refusal.value.message_dict) == {field}
        assert_only_original()
    failures = SignInEvent.objects.filter(
        user=signer, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    )
    assert set(failures.values_list("factor", flat=True)) == {
        SignInFactor.PASSWORD,
        SignInFactor.SECOND_FACTOR,
    }
    assert addendum(signer, drafted, original, otp=code_for(secret)).sequence == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.confirmation
def test_a_verified_recovery_code_is_consumed_even_when_the_pdf_fails(
    original, signer, drafted, monkeypatch
):
    with_authenticator(signer)
    first, second, *_ = RecoveryCodes.activate(signer).get_unused_codes()

    def unused():
        row = Authenticator.objects.get(user=signer, type="recovery_codes")
        return RecoveryCodes(row).get_unused_codes()

    def failed(document):
        raise RenderError("Synthetic private renderer error.")

    with monkeypatch.context() as patch:
        patch.setattr(services, "render_pdf", failed)
        with pytest.raises(ValidationError) as refusal:
            addendum(signer, drafted, original, otp=first)
    assert refusal.value.code == "not_rendered"
    assert "private" not in str(refusal.value)
    assert first not in unused() and second in unused()
    assert_only_original()
    assert addendum(signer, drafted, original, otp=second).sequence == 2
    assert second not in unused()


@pytest.mark.parametrize("change", ["role", "grant", "password", "authenticator"])
def test_access_and_factors_are_checked_again_after_confirmation(
    original, signer, drafted, monkeypatch, change
):
    confirm = services._confirm_signer

    def changed(*args, **kwargs):
        verified = confirm(*args, **kwargs)
        if change == "role":
            signer.groups.clear()
        elif change == "grant":
            signer.user_permissions.clear()
        elif change == "password":
            signer.set_password("changed-example")
            signer.save(update_fields=["password"])
        else:
            with_authenticator(signer)
        return verified

    monkeypatch.setattr(services, "_confirm_signer", changed)
    if change in ("role", "grant"):
        with pytest.raises(PermissionDenied):
            addendum(signer, drafted, original)
    else:
        with pytest.raises(ValidationError) as refusal:
            addendum(signer, drafted, original)
        assert refusal.value.code == "factors"
    assert_only_original()


def test_invalid_target_ids_never_resolve_to_a_version(original, signer, drafted):
    shown = review(signer, drafted, original)
    for bad_id in (True, str(original.pk), -1, 2**63, None, original.pk + 1000):
        with pytest.raises(ValidationError):
            services.preview_addendum(signer, drafted.pk, bad_id, text=TEXT)
        with signed_in(signer), pytest.raises(ValidationError):
            services.sign_addendum(
                actor=signer,
                case_id=drafted.pk,
                target_id=bad_id,
                text=TEXT,
                password=PASSWORD,
                seen=shown.seen,
            )
    assert_only_original()


@pytest.mark.parametrize("factor", ["password", "authenticator"])
def test_a_factor_change_between_account_and_case_locks_invalidates_confirmation(
    original, signer, drafted, monkeypatch, factor
):
    shown = review(signer, drafted, original)
    hold = services.document.hold_sources

    def changed(case_id):
        if factor == "password":
            signer.set_password("another-synthetic-password")
            signer.save(update_fields=["password"])
        else:
            with_authenticator(signer)
        return hold(case_id)

    monkeypatch.setattr(services.document, "hold_sources", changed)
    with pytest.raises(ValidationError) as refusal:
        addendum(signer, drafted, original, seen=shown.seen)
    assert refusal.value.code == "factors"
    assert_only_original()
