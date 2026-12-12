"""Frozen sources, independent signatures and protected revisions of synthetic reports."""

import hashlib
import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries, event_key
from accounts.models import CapabilityEnd, User
from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY
from accounts.sessions import SESSION_KEY
from cases.status import status_of
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import patient_information, reveal_confirmation, signoffs
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule, SignOff
from reports import amendments, content, services
from reports.models import AmendmentDraft, AmendmentRevision, ReportFile, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.stage import SIGNED_OUT
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, category_for_test, saved
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, grant_sign_out, sign, signed_in
from reports.tests.test_readers import tamper
from reports.tests.test_seen import cancelled

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

CORRECTIONS = [
    ("family_name", "Zzreplacement"),
    ("given_names", "Qqreplacement"),
    ("identifier_scheme", "Example scheme"),
    ("identifier_issuer", "Example issuer"),
    ("identifier_value", "DEMO-CHANGE-413"),
]


@pytest.fixture
def original(drafted, signer, identified):
    return sign(signer, drafted)


def opening(actor, case, target, **kwargs):
    category = category_for_test()
    return (
        dict(
            actor=actor,
            case_id=case.pk,
            target_id=target.pk,
            category_id=category.pk,
            category_revision=category.revision,
            reason="Example correction.",
        )
        | kwargs
    )


def review(user, case, target, revision=2):
    return amendments.preview_amendment(user, case.pk, target.pk, expected_revision=revision)


def test_a_colleague_replaces_only_the_selected_version_and_leaves_case_work_closed(
    drafted, signer, supervisor, original, make_user, identified
):
    author = grant_sign_out(make_user("example-new-author", "pathologist"))
    before = version_content(supervisor, original.number)
    pdf = version_pdf(supervisor, original.number)[1]
    case_rows = (
        list(drafted.assignments.values()),
        list(drafted.diagnoses.values()),
        list(drafted.parts.values()),
    )
    head = saved(author, drafted, original)
    assert "content" in head.source.get_deferred_fields()
    assert "content" in head.draft.target.get_deferred_fields()
    edit = amendments.amendment_editor(author, drafted.pk, original.pk)
    shown = review(author, drafted, original)
    assert edit.values == shown.values == {"site:A": "Updated site"}
    assert not any(field.identity for field in edit.fields)
    assert (shown.target_number, shown.source_number) == (original.number, original.number)
    assert shown.number == f"{drafted.number}-R2"
    assert shown.changes == ("Site (A)",) and shown.meaning == "Amendment signed"
    assert shown.signer == signoffs.name_of(author)
    assert not shown.asks_code and not shown.has_identity and not shown.destinations
    assert len(shown.seen) == 64
    assert shown.seen == review(author, drafted, original).seen
    second = amendment(author, drafted, original, seen=shown.seen)
    assert (second.sequence, second.kind, second.signed_by_pk) == (2, "amendment", author.pk)
    assert second.content_sha256 is second.pdf_sha256 is second.size is None
    with pytest.raises(PermissionDenied):
        version_content(author, second.number)
    with pytest.raises(PermissionDenied):
        version_pdf(author, second.number)
    assert status_of(author, drafted) == SIGNED_OUT
    assert (
        list(drafted.assignments.values()),
        list(drafted.diagnoses.values()),
        list(drafted.parts.values()),
    ) == case_rows
    assert drafted.assignments.get().pathologist_id == signer.pk
    issue = ReportVersion.objects.with_content().get(pk=second.pk)
    assert issue.replaces_id == original.pk and issue.supplements_id is None
    assert issue.amendment_revision == head
    assert "amendment_values" in issue.amendment_revision.get_deferred_fields()
    assert "content" in issue.replaces.get_deferred_fields()
    assert issue.replaces.replaced_by == issue
    signed = version_content(supervisor, second.number)
    assert signed["parts"][0]["site"] == "Updated site"
    assert signed["parts"][1:] == before["parts"][1:]
    for key in before.keys() - {"signature", "version", "parts"}:
        assert signed[key] == before[key]
    assert signed["amendment"] == {
        "target": original.number,
        "source": original.number,
        "preserved": None,
        "category": {
            "id": head.category_id,
            "revision": 1,
            "code": "EXAMPLE",
            "name": head.category_name,
        },
        "reason": head.reason,
        "changes": ["Site (A)"],
    }
    assert signed["signature"] == {
        "meaning": shown.meaning,
        "signer": {"id": author.pk, "name": shown.signer},
        "signed_at": content.local_instant(issue.signed_at),
    }
    assert signoffs.intact(issue.signoff) and issue.signoff.meaning == "amendment_signed"
    issued_pdf = version_pdf(supervisor, second.number)[1]
    assert signoffs.signed(issue.signoff)["record"] == {
        "case": drafted.number,
        "version": second.number,
        "content_sha256": content.checksum(content.canonical(signed)),
        "pdf_sha256": hashlib.sha256(issued_pdf).hexdigest(),
    }
    assert version_content(supervisor, original.number) == before
    assert version_pdf(supervisor, original.number)[1] == pdf != issued_pdf
    events = list(
        AuditEvent.objects.filter(actor=author, action__startswith="report.amendment").order_by(
            "occurred_at"
        )
    )
    assert [event.action for event in events] == [
        amendments.OPENED,
        amendments.SAVED,
        services.AMENDMENT_ACTION,
    ]
    assert [event.object_id for event in events] == [
        str(original.pk),
        str(original.pk),
        str(second.pk),
    ]
    assert all(
        event.object_type == "reports.reportversion" and not event.reason for event in events
    )
    assert events[-1].after["amendment_revision"] == head.pk
    assert events[-1].after["replaces"] == original.pk
    assert events[-1].after["signed_at"] == content.iso_instant(second.signed_at)
    trail = json.dumps([event.after for event in events])
    assert issue.content_sha256 not in trail and issue.file.pdf_sha256 not in trail
    for private in (
        IDENTIFIER_VALUE,
        identified.family_name,
        "Updated site",
        head.reason,
        head.category_name,
    ):
        assert private not in trail and private not in issue.signoff.content
    for private in (IDENTIFIER_VALUE, identified.family_name, before["parts"][0]["site"]):
        assert private not in repr(vars(edit)) and private not in repr(vars(shown))


def test_surviving_additions_use_the_latest_corrections_without_copying_other_additions(
    drafted, original, viewer_signer, signer
):
    two = addendum(
        viewer_signer, drafted, original, text="Extra note two.", results="Further text."
    )
    three = amendment(signer, drafted, original)
    with pytest.raises(ValidationError) as old_target:
        addendum(signer, drafted, original)
    assert old_target.value.code == "changed"
    with pytest.raises(ValidationError):
        amendments.open_amendment(**opening(signer, drafted, original))
    four = addendum(signer, drafted, two, text="Extra note four.")
    five = amendment(signer, drafted, two, values=[("comment:B", "Updated comment.")])
    six = amendment(viewer_signer, drafted, five, values=[("clinical_history", "Updated history.")])
    seven = addendum(signer, drafted, six, text="Extra note seven.")

    def body(issue):
        return version_content(viewer_signer, issue.number)

    earlier = body(two)
    assert earlier["parts"][0]["site"] == body(original)["parts"][0]["site"] != "Updated site"
    assert body(four)["addition"]["target"] == two.number
    assert body(four)["addition"]["original"]["version"]["number"] == three.number
    assert body(four)["addition"]["original"]["signature"] == body(three)["signature"]
    for issue in (three, four, five, six, seven):
        assert body(issue)["parts"][0]["site"] == "Updated site"
    for issue in (five, six):
        corrected = body(issue)
        assert corrected["diagnoses"][1]["comment"] == "Updated comment."
        assert corrected["amendment"]["preserved"] == {
            "target": original.number,
            "signature": earlier["signature"],
            "version": earlier["version"],
            "text": "Extra note two.",
            "results": "Further text.",
        }
        assert "Extra note four." not in str(corrected)
    assert body(five)["amendment"]["source"] == three.number
    assert body(six)["amendment"]["source"] == five.number
    assert body(seven)["case"]["clinical_history"] == "Updated history."
    assert body(seven)["addition"]["original"]["signature"] == body(six)["signature"]
    assert "Extra note two." not in str(body(seven))
    assert ReportVersion.objects.get(pk=two.pk).replaced_by.pk == five.pk
    assert ReportVersion.objects.get(pk=five.pk).replaced_by.pk == six.pk


@pytest.mark.confirmation
def test_identity_requires_own_held_capability_and_session_even_on_an_existing_draft(
    drafted, signer, viewer_signer, original, identified
):
    category = category_for_test()
    for user in (signer, viewer_signer):
        amendments.open_amendment(**opening(user, drafted, original))
    options = dict(
        case_id=drafted.pk,
        target_id=original.pk,
        category_id=category.pk,
        category_revision=1,
        source_id=original.pk,
        expected_revision=1,
        reason="Example correction.",
        values=CORRECTIONS,
    )
    with signed_in(signer):
        for key, value in CORRECTIONS:
            with pytest.raises(PermissionDenied):
                amendments.save_amendment(actor=signer, **(options | {"values": [(key, value)]}))
        with pytest.raises(PermissionDenied):
            amendments.amendment_editor(signer, drafted.pk, original.pk, identity=True)
        with pytest.raises(PermissionDenied):
            amendments.save_amendment(actor=viewer_signer, **options)
    rule = RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})[0]
    with signed_in(viewer_signer) as request:
        with pytest.raises(amendments.RevealRequired):
            amendments.amendment_editor(viewer_signer, drafted.pk, original.pk, identity=True)
        with pytest.raises(amendments.RevealRequired):
            amendments.save_amendment(actor=viewer_signer, **options)
        request.session[SESSION_KEY] = "synthetic-current"
        reveal_confirmation.remember(request)
        changed = amendments.save_amendment(actor=viewer_signer, **options)
        edit = amendments.amendment_editor(viewer_signer, drafted.pk, original.pk)
        shown = review(viewer_signer, drafted, original)
    assert edit.values == shown.values == dict(CORRECTIONS)
    assert shown.has_identity and edit.has_identity
    assert IDENTIFIER_VALUE not in repr(vars(edit)) and identified.family_name not in repr(
        vars(shown)
    )
    assert patient_information.fields_of(AmendmentRevision) == {"amendment_values"}
    assert "amendment_values" in AmendmentRevision.objects.get(pk=changed.pk).get_deferred_fields()
    with signed_in(viewer_signer):
        with pytest.raises(amendments.RevealRequired):
            review(viewer_signer, drafted, original)
        with pytest.raises(amendments.RevealRequired):
            amendments.amendment_editor(viewer_signer, drafted.pk, original.pk)
    with pytest.raises(amendments.RevealRequired):
        amendment(viewer_signer, drafted, original, seen=shown.seen)
    rule.first_reveal = False
    rule.save()
    permission = viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    viewer_signer.user_permissions.remove(permission)
    with signed_in(viewer_signer):
        with pytest.raises(PermissionDenied):
            review(viewer_signer, drafted, original)
        with pytest.raises(PermissionDenied):
            amendments.amendment_editor(viewer_signer, drafted.pk, original.pk)
        with pytest.raises(PermissionDenied):
            amendments.save_amendment(
                actor=viewer_signer,
                **(options | {"values": [("site:A", "Other")], "expected_revision": 2}),
            )
    with pytest.raises(PermissionDenied):
        amendment(viewer_signer, drafted, original, seen=shown.seen)
    assert ReportVersion.objects.count() == 1
    viewer_signer.user_permissions.add(permission)
    issue = amendment(viewer_signer, drafted, original, seen=shown.seen)
    before = version_content(viewer_signer, original.number)
    after = version_content(viewer_signer, issue.number)
    assert before["patient"]["family_name"] == identified.family_name
    assert before["patient"]["identifier"]["value"] == IDENTIFIER_VALUE
    assert after["patient"]["identifier"] == {
        "scheme": "Example scheme",
        "issuer": "Example issuer",
        "value": "DEMO-CHANGE-413",
    }
    assert after["patient"]["number"] == before["patient"]["number"]
    assert after["patient"]["family_name"] == "Zzreplacement"
    assert IDENTIFIER_VALUE not in str(after) and identified.family_name not in str(after)
    trail = str(list(AuditEvent.objects.filter(action__startswith="report.amendment").values()))
    for _, value in CORRECTIONS:
        assert value not in trail and value not in SignOff.objects.get(record_id=issue.pk).content


def test_amendment_reads_and_audit_follow_the_closed_case_through_a_merge(
    drafted, signer, supervisor, original, reader, duplicate, identified
):
    head = saved(signer, drafted, original)
    shown = review(signer, drafted, original)
    row = AccessRecord.objects.create(
        account=signer,
        capacity="laboratory",
        kind=AccessKind.RECORD,
        object_type="reports.amendmentdraft",
        object_id=str(head.draft_id),
        patient_at_read_id=identified.pk,
    )
    merge(supervisor, duplicate, identified)
    issue = amendment(signer, drafted, original, seen=shown.seen)
    keys = {
        ("read", str(row.pk)),
        event_key(amendments.OPENED, ReportVersion(pk=original.pk)),
        event_key(amendments.SAVED, ReportVersion(pk=original.pk)),
        event_key(services.AMENDMENT_ACTION, ReportVersion(pk=issue.pk)),
    }
    by_original = entries(reader, patient=identified.pk)
    for key in keys:
        assert by_original[key]["case_id"] == drafted.pk
        assert (
            by_original[key]["patient"]["pk"] == identified.pk and not by_original[key]["inferred"]
        )
    assert not keys.intersection(entries(reader, patient=duplicate.pk))
    assert IDENTIFIER_VALUE not in str(by_original)
    assert (
        version_content(supervisor, issue.number)["patient"]["identifier"]["value"]
        == IDENTIFIER_VALUE
    )


def test_only_current_qualified_pathologists_can_open_or_work_on_their_own_draft(
    drafted, signer, viewer_signer, make_user, clinic, original
):
    stale = grant_sign_out(make_user("inactive-example-pathologist", "pathologist"))
    User.objects.filter(pk=stale.pk).update(is_active=False)
    expired = grant_sign_out(make_user("expired-example", "pathologist"))
    CapabilityEnd.objects.create(
        user=expired,
        permission=expired.user_permissions.get(codename=SIGN_OUT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    for user in (
        stale,
        expired,
        grant_sign_out(make_user("example-admin", "admin", is_superuser=True)),
        grant_sign_out(make_user("example-supervisor", "supervisor")),
        make_user("example-no-grant", "pathologist", is_superuser=True),
        make_user("example-client", client=clinic),
    ):
        with pytest.raises(PermissionDenied):
            amendments.open_amendment(**opening(user, drafted, original))
    head = saved(signer, drafted, original)
    assert AmendmentDraft.objects.count() == 1
    for user in (viewer_signer, stale):
        with pytest.raises(PermissionDenied):
            amendments.amendment_editor(user, drafted.pk, original.pk)
        with pytest.raises(PermissionDenied):
            review(user, drafted, original)
        with pytest.raises(PermissionDenied):
            amendments.save_amendment(
                **opening(user, drafted, original),
                source_id=original.pk,
                expected_revision=2,
                values=[("site:A", "Different site")],
            )
    assert AmendmentRevision.objects.count() == 2
    seen = review(signer, drafted, original).seen
    with pytest.raises(PermissionDenied):
        amendment(signer, drafted, original, seen=seen, request_user=viewer_signer)
    with pytest.raises(PermissionDenied):
        amendments.sign_amendment(
            actor=signer,
            case_id=drafted.pk,
            target_id=original.pk,
            expected_revision=head.revision,
            password=PASSWORD,
            seen=seen,
        )
    signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        amendment(signer, drafted, original, seen=seen)


def test_damaged_shared_source_or_a_cancelled_case_cannot_supply_an_issue(
    drafted, signer, original, monkeypatch
):
    addition = addendum(signer, drafted, original)
    correction = amendment(signer, drafted, original)
    saved(signer, drafted, addition, values=[("comment:B", "Example")])
    shown = review(signer, drafted, addition)
    tamper("UPDATE reports_reportfile SET size = size + 1 WHERE version_id = %s", [correction.pk])
    with pytest.raises(ValidationError) as refused:
        review(signer, drafted, addition)
    assert refused.value.code == "damaged"
    with pytest.raises(ValidationError) as refused:
        services.preview_addendum(signer, drafted.pk, addition.pk, text="Another entry")
    assert refused.value.code == "damaged"
    with pytest.raises(ValidationError) as refused:
        amendment(signer, drafted, addition, seen=shown.seen)
    assert refused.value.code == "damaged"
    cancelled(monkeypatch, drafted)
    with pytest.raises(ValidationError) as rejected:
        review(signer, drafted, addition)
    assert rejected.value.code == "changed"
    assert ReportVersion.objects.count() == ReportFile.objects.count() == 3
