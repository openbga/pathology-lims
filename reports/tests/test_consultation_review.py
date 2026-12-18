"""A current review is required even after a corrected or restored source."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse

from clients.clinicians import update_affiliation
from clients.models import ClinicianAffiliation
from clients.services import update_site
from consultations.models import ReceiptRevision, SourceRevision
from consultations.reporting import INVALID_PARTY
from consultations.services import correct_receipt, correct_source
from consultations.tests.arrivals import DIAGNOSIS, item
from consultations.tests.test_corrections import REASON, receipt_details, source_details
from consultations.tests.test_material import arrive as arrive
from core.models import AuditEvent
from histology.checking import handoffs, mark_ready_again, send_back
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, reject
from jobs.models import Notice
from reports import selectors, services
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import nothing_signed, part_ids, seen_by, sign
from reports.tests.consultations import *  # noqa: F403 - the consultation fixtures
from reports.tests.consultations import LOCAL, REVISED, diagnose
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)
from reports.tests.test_review_round1_storage import archive
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.diagnosis import remove_diagnosis, review_evidence, save_diagnosis
from signout.models import Diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def test_corrections_and_restorations_expire_the_exact_draft_operation(
    ready,
    signer,
    accessioner,
    supervisor,
    viewer_signer,
    monkeypatch,
):
    draft = Diagnosis.objects.get(case=ready)
    common = dict(actor=signer, case_id=ready.pk, diagnosis_id=draft.pk, expected_revision=1)
    updates = dict(parts=part_ids(ready), text=REVISED)
    edit = review_evidence(signer, ready.pk, draft.pk)
    remove = review_evidence(signer, ready.pk, draft.pk, removing=True)
    first = seen_by(signer, ready)
    with pytest.raises(PermissionDenied):
        review_evidence(viewer_signer, ready.pk)
    with pytest.raises(ValidationError) as wrong:
        remove_diagnosis(**common, expected_review=edit)
    assert wrong.value.code == "stale"
    for claim in (None, "x" * 64, review_evidence(signer, ready.pk), remove):
        with pytest.raises(ValidationError) as wrong:
            save_diagnosis(**common, **updates, expected_review=claim)
        assert wrong.value.code == "stale"

    correct_source(**source_details(accessioner, ready))
    correct_source(**(source_details(accessioner, ready) | {"diagnosis": DIAGNOSIS}))
    second = seen_by(signer, ready)
    with pytest.raises(ValidationError) as stale:
        save_diagnosis(**common, **updates, expected_review=edit)
    assert stale.value.code == "stale"
    remove = review_evidence(signer, ready.pk, draft.pk, removing=True)
    newest = correct_receipt(**receipt_details(supervisor, ready))
    with pytest.raises(ValidationError) as stale:
        remove_diagnosis(**common, expected_review=remove)
    assert stale.value.code == "stale"
    draft.refresh_from_db()
    assert draft.revision == 1 and draft.text == LOCAL and draft.removed_at is None
    for claim in (first, second):
        with pytest.raises(ValidationError) as stale:
            sign(signer, ready, seen=claim)
        assert stale.value.code == "changed"
    with monkeypatch.context() as patch:
        patch.setattr(
            services, "_database_clock", lambda: newest.recorded_at - timedelta(microseconds=1)
        )
        with pytest.raises(ValidationError) as stale:
            sign(signer, ready)
        assert stale.value.code == "clock"
    assert nothing_signed()
    save_diagnosis(**common, **updates, expected_review=review_evidence(signer, ready.pk, draft.pk))
    version = sign(signer, ready)
    body = selectors.version_content(viewer_signer, version.number)
    assert body["consultation"]["source_revision"] == 3
    assert body["consultation"]["parts"][0]["items"][0]["revision"] == 2
    assert body["diagnoses"][0]["diagnosis"] == REVISED
    assert "Synthetic description" not in str(body)


def test_active_affiliation_and_site_are_required_only_for_the_original(
    ready, signer, supervisor, viewer_signer, referring_site
):
    claim = seen_by(signer, ready)
    link = ClinicianAffiliation.objects.get(client=ready.client)
    for active in (False, True):
        link = update_affiliation(
            actor=supervisor,
            affiliation_id=link.pk,
            expected_revision=link.revision,
            reason=REASON,
            is_active=active,
        )
        if not active:
            assert INVALID_PARTY in selectors.preview_content(signer, ready.pk).blockers
        with pytest.raises(ValidationError) as stale:
            sign(signer, ready, seen=claim)
        assert stale.value.code == ("changed" if active else "invalid_party")

    site = referring_site
    for active in (False, True):
        site = update_site(
            actor=supervisor,
            site_id=site.pk,
            expected_revision=site.revision,
            reason=REASON,
            is_active=active,
        )
        if not active:
            with pytest.raises(ValidationError) as inactive:
                sign(signer, ready)
            assert inactive.value.code == "invalid_party"
    assert nothing_signed()
    signed = sign(signer, ready)
    first = selectors.version_content(viewer_signer, signed.number)
    update_site(
        actor=supervisor,
        site_id=site.pk,
        expected_revision=site.revision,
        reason=REASON,
        name="Example changed office",
        is_active=False,
    )
    later = addendum(signer, ready, signed)
    new = selectors.version_content(viewer_signer, later.number)
    assert first["client"]["site"] == referring_site.name
    assert new["client"] == first["client"]
    assert new["consultation"] == first["consultation"]


def test_assignment_grant_confirmation_and_atomic_issue(ready, signer, viewer_signer, monkeypatch):
    with pytest.raises(ValidationError) as denied:
        sign(viewer_signer, ready)
    assert denied.value.code == "not_yours"
    with pytest.raises(ValidationError) as denied:
        sign(signer, ready, password="incorrect")
    assert "password" in denied.value.message_dict
    claim = seen_by(signer, ready)
    before = archive(AuditEvent, SourceRevision, ReceiptRevision, Diagnosis, ReportFile, Notice)

    def fail(version_id):
        assert ReportVersion.objects.filter(pk=version_id).exists()
        raise RuntimeError("Example failure.")

    with monkeypatch.context() as patch:
        patch.setattr(services.report_notices, "record_notices", fail)
        with pytest.raises(RuntimeError, match="Example failure"):
            sign(signer, ready, seen=claim)
    assert archive(*before) == before
    signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        sign(signer, ready, seen=claim)
    assert nothing_signed()


def test_hold_and_send_back_require_a_fresh_signature(
    ready, signer, supervisor, accessioner, reason
):
    before = seen_by(signer, ready)
    issue = raised(accessioner, ready, reason)
    with pytest.raises(ValidationError) as blocked:
        sign(signer, ready)
    assert blocked.value.code == "held"
    decided(accessioner, issue)
    cleared = seen_by(signer, ready)
    sent = send_back(
        actor=signer, case_id=ready.pk, seen_handoffs=handoffs(ready.pk), reason=REASON
    )
    with pytest.raises(ValidationError) as blocked:
        sign(signer, ready)
    assert blocked.value.code == "not_ready"
    mark_ready_again(actor=supervisor, case_id=ready.pk, send_back_id=sent.pk)
    for stale in (before, cleared):
        with pytest.raises(ValidationError) as blocked:
            sign(signer, ready, seen=stale)
        assert blocked.value.code == "changed"
    assert nothing_signed()
    assert sign(signer, ready).sequence == 1


def test_mixed_inventory_gross_text_and_local_work_are_distinct(
    client, arrive, signer, viewer_signer, supervisor, histotechnologist, he, lab
):
    case = arrive(
        item(kind="block"),
        item("b", group=2),
        item("c", "tissue", 3),
        item("d", "block", 3),
        item("e", group=3, parent_key="d"),
        parts=[{}, {}, {}],
    )
    a, b, c = case.parts.order_by("sequence")
    bench = histotechnologist
    gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=c.pk,
        description="Example local record.",
        first_number=2,
        submission="none",
        tissue_kept=True,
        blocks=[],
    )
    diagnose(case, signer, supervisor, parts=[a.pk, b.pk])
    with pytest.raises(ValidationError) as incomplete:
        sign(signer, case)
    assert incomplete.value.code == "not_ready"
    [local] = cut(bench, case, a.blocks.get())
    done(bench, case, local)
    with pytest.raises(ValidationError) as uncovered:
        sign(signer, case)
    assert uncovered.value.code == "parts"
    save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=[c.pk],
        text=REVISED,
        expected_review=review_evidence(signer, case.pk),
    )
    version = sign(signer, case)
    body = selectors.version_content(viewer_signer, version.number)
    assert [p["gross"] for p in body["parts"]] == ["", "", "Example local record."]
    assert [i["identifier"] for p in body["consultation"]["parts"] for i in p["items"]] == [
        f"{case.number}-{suffix}" for suffix in ("A1", "B-1", "C", "C1", "C1-1")
    ]
    client.force_login(viewer_signer)
    page = client.get(reverse("reports:version", args=[version.number]))
    assert page.context["may_order"]
    assert reverse("further_work:order", args=[case.pk]) in page.content.decode()


def test_rejected_items_cannot_stand_in_for_an_active_group(
    client, arrive, signer, viewer_signer, supervisor, accessioner, histotechnologist, reason, lab
):
    case = arrive(item(), item("b", "block"), item("c"), item("d", group=2), parts=[{}, {}])
    a, b = case.parts.order_by("sequence")
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=a.blocks.get().pk,
        expected_revision=1,
        reason=REASON,
    )
    reject(
        histotechnologist,
        case,
        a.slides.order_by("number").first(),
        to_cut_again=False,
        reason=REASON,
    )
    reject(histotechnologist, case, b.slides.get(), to_cut_again=False, reason=REASON)
    diagnose(case, signer, supervisor, parts=[a.pk])
    with pytest.raises(ValidationError) as incomplete:
        sign(signer, case)
    assert incomplete.value.code == "not_ready"
    issue = raised(accessioner, case, reason, b)
    decided(accessioner, issue, "reject", reviewed_material=True)
    version = sign(signer, case)
    body = selectors.version_content(viewer_signer, version.number)
    assert body["parts"][1]["rejected"] is True
    assert [i["status"] for p in body["consultation"]["parts"] for i in p["items"]] == [
        "Rejected",
        "Withdrawn",
        "Received",
        "Part rejected",
    ]
    client.force_login(viewer_signer)
    page = client.get(reverse("reports:version", args=[version.number]))
    assert not page.context["may_order"]
    assert reverse("further_work:order", args=[case.pk]) not in page.content.decode()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_signature_waits_for_receipt_correction(
    consultation_args, accessioner, supervisor, signer, lab, commit
):
    case = accession_case(actor=accessioner, **consultation_args())
    diagnose(case, signer, supervisor)
    claim = seen_by(signer, case)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct_receipt(**receipt_details(supervisor, case))
            pid, attempt = submit(pool, sign_claim, signer, case, claim)
            wait_for_block(pid, backend_pid(), attempt)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as stale:
                attempt.result(timeout=WAIT)
            assert stale.value.code == "changed"
            assert nothing_signed()
        else:
            assert attempt.result(timeout=WAIT).sequence == 1
