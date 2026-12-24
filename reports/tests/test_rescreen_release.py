"""An original needs the current reviewed choice, even on a direct SQL write."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from core.models import AuditEvent, SignOff
from cytology.models import RescreenDecision, RescreenResult
from cytology.rescreen import mark_higher_risk, rescreen_state, review
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, revise, screen
from cytology.tests.rescreen_helpers import authorize, configure, decide, draw, rescreen
from jobs.models import Notice
from reports import content, gynecology, seen, services
from reports.gynecology_release import NEEDS_SCREEN
from reports.models import GynecologyRelease, Report, ReportFile, ReportVersion
from reports.selectors import preview_gynecology, version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import nothing_signed
from reports.tests.gynecology_helpers import (
    before_intraoperative,
    before_remote_sites,
    issue,
    issue_before_rescreen,
    supervise,
)
from reports.tests.test_amendment_document import poppler
from reports.tests.test_copy_notices import reader
from reports.tests.test_database import insert_version
from reports.tests.test_gynecology_database import RULE, link_data, original
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_gynecology_sign_pages import masked, post, reads, review_url
from reports.tests.test_pages import html, seen_on
from reports.tests.test_review_round1_storage import archive, migrate, restore_release

pytestmark = pytest.mark.django_db

MARK = "Synthetic internal selection note."
REASON = "Synthetic internal review decision."
LINK = "reports_gynecology_link"


@pytest.fixture
def reviewer(make_user):
    return authorize(make_user("example-independent-reader", "billing"))


@pytest.fixture
def discrepancy(ready, screener, supervisor, reviewer, make_user):
    configure(make_user("selection-admin", "admin"))
    grant(supervisor, screener)
    primary = screen(screener, ready, *choices(supervisor))
    mark_higher_risk(
        actor=screener,
        case_id=ready.pk,
        evidence=review(screener, ready.pk).mark_evidence,
        reason=MARK,
    )
    draw(reviewer, ready)
    alternate, _ = choices(supervisor, suffix="alternate")
    result = rescreen(reviewer, ready, alternate)
    assert rescreen_state(ready.pk).stage == "changed"
    return primary, result


@pytest.mark.parametrize("route", ["direct", "confirmation"])
def test_each_pending_stage_blocks_the_page_factors_and_raw_link(
    client, ready, screener, supervisor, signer, reviewer, make_user, monkeypatch, route
):
    grant(supervisor, screener)
    selected, adequacy = choices(supervisor, allow_release=route == "direct")
    assign(ready, supervisor, supervise(signer))
    actor = screener if route == "direct" else signer
    client.force_login(actor)

    def unexpected(*args, **kwargs):
        pytest.fail("A held report reached the factor check.")

    monkeypatch.setattr(services, "_confirm_signer", unexpected)

    def held(stage):
        state = rescreen_state(ready.pk)
        assert state.stage == stage and state.route is None
        for page in (client.get(review_url(ready)), post(client, ready, "obsolete")):
            assert page.status_code == 409 and reads(page) == []
            body = html(page)
            assert NEEDS_SCREEN in body and "Return to Screening" in body
            assert "confirm_password" not in body and selected.wording not in body
        with pytest.raises(ValidationError, match=NEEDS_SCREEN):
            issue(actor, ready, seen="obsolete")
        link = link_data(ready) | {"route": route, "effective_interpretation_id": selected.pk}
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            GynecologyRelease.objects.create(**link)
        assert refusal.value.__cause__.diag.constraint_name == LINK
        assert nothing_signed() and not GynecologyRelease.objects.exists()

    with transaction.atomic():
        screen(screener, ready, selected, adequacy)
        held("setup")
        transaction.set_rollback(True)
    configure(make_user("first-policy", "admin"))
    primary = screen(screener, ready, selected, adequacy)
    held("draw")
    draw(reviewer, ready)
    held("waiting")
    alternate, other = choices(supervisor, suffix="changed")
    rescreen(reviewer, ready, alternate)
    held("changed")
    rescreen(reviewer, ready, action="void")
    held("waiting")
    rescreen(reviewer, ready, selected)
    held("changed")
    decide(supervise(supervisor), ready, selected)
    assert rescreen_state(ready.pk).route == "confirmation"
    replacement = screen(
        screener, ready, selected, other, action="correct", reason="Synthetic correction."
    )
    assert replacement.previous_id == primary.pk
    held("waiting")


def test_unmarked_nonnegative_needs_no_policy_or_review(
    ready, screener, signer, supervisor, synthetic_pdf
):
    screen(screener, ready, *choices(supervisor, is_negative=False, allow_release=False))
    assign(ready, supervisor, supervise(signer))
    assert issue(signer, ready).sequence == 1
    link = GynecologyRelease.objects.get()
    assert link.result_id is None and link.decision_id is None and link.route == "confirmation"


@pytest.mark.parametrize("choose_primary", [False, True])
def test_only_the_final_choice_reaches_preview_signed_output_and_later_versions(
    ready,
    discrepancy,
    screener,
    supervisor,
    viewer_signer,
    reviewer,
    client,
    clinic,
    renderer,
    choose_primary,
):
    primary, result = discrepancy
    actor = supervise(viewer_signer)
    selected = primary.interpretation if choose_primary else result.interpretation
    rejected = result.interpretation if choose_primary else primary.interpretation
    decision = decide(actor, ready, selected, reason=REASON)
    for ineligible in (actor, reviewer, screener):
        with pytest.raises(PermissionDenied):
            preview_gynecology(ineligible, ready.pk)
    assign(ready, supervisor, actor)
    reader(clinic, "example-order-reader")
    effective = revise(supervisor, selected, position=2)
    client.force_login(actor)
    page = client.get(review_url(ready))
    shown = masked(page, actor, ready)
    assert ">Confirm and sign</button>" in shown and ">Sign and release</button>" not in shown
    assert post(client, ready, seen_on(page)).status_code == 302
    version = ReportVersion.objects.get()
    link = GynecologyRelease.objects.get()
    assert link.screen == primary and link.result == result and link.decision == decision
    assert link.effective_interpretation == effective and link.route == "confirmation"
    assert link.result.recorded_by == reviewer and link.decision.recorded_by == actor
    assert version.signed_by == actor and version.signed_at >= effective.created_at
    body = version_content(actor, version.number)
    section = body["gynecology"]
    assert section["interpretation"] == gynecology.choice(selected)
    assert section["screener"]["id"] == screener.pk
    assert section["review"]["signer"]["id"] == actor.pk
    assert body["diagnoses"] == gynecology.diagnoses(section)
    original_file = version_pdf(actor, version.number)
    pdf = poppler(original_file[1], "-layout").decode()
    assert "Confirmed by" in pdf
    assert shown.count(selected.wording) == pdf.count(selected.wording) == 1
    notice = Notice.objects.get()
    assert notice.data == {} and notice.reference == ready.number
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    for private in (MARK, REASON, rejected.wording, result.recorder):
        assert (
            private not in content.canonical(body) and private not in pdf and private not in shown
        )
        assert private not in str((event.after, event.before, event.reason, seen_on(page)))
    addition = addendum(actor, ready, version)
    assert version_content(actor, addition.number)["gynecology"] == section
    correction = amendment(
        actor, ready, version, values=[("gynecology:interpretation", str(rejected.pk))]
    )
    revised = version_content(actor, correction.number)
    assert revised["diagnoses"][0]["diagnosis"] == rejected.wording
    assert revised["gynecology"]["review"] == section["review"]
    assert version_content(actor, version.number) == body
    assert version_pdf(actor, version.number) == original_file


def test_repeated_decision_and_unchosen_catalog_changes_need_a_fresh_review(
    ready, discrepancy, supervisor, signer, client, synthetic_pdf
):
    primary, result = discrepancy
    assign(ready, supervisor, supervise(signer))
    decide(signer, ready, primary.interpretation)
    client.force_login(signer)
    first = client.get(review_url(ready))
    decide(signer, ready, result.interpretation)
    decision = decide(signer, ready, primary.interpretation)
    repeated = post(client, ready, seen_on(first))
    assert "Read it again before signing" in masked(repeated, signer, ready)
    assert first.context["doc"] == repeated.context["doc"]
    assert seen.read(seen_on(first)).differences(seen.read(seen_on(repeated))) == ["sources"]
    revise(supervisor, result.interpretation, position=3)
    with pytest.raises(ValidationError) as stale:
        issue(signer, ready, seen=seen_on(repeated))
    assert stale.value.code == "changed" and nothing_signed()
    issued = issue(signer, ready)
    assert issued.sequence == 1 and GynecologyRelease.objects.get().decision == decision


def test_a_reclassified_result_requires_fresh_evidence_even_after_undo(
    ready, discrepancy, supervisor, signer, reviewer, synthetic_pdf
):
    primary, result = discrepancy
    assign(ready, supervisor, supervise(signer))
    decide(signer, ready, primary.interpretation)
    previous = preview_gynecology(signer, ready.pk)
    revised = revise(supervisor, result.interpretation, wording="Another synthetic category.")
    restored = revise(supervisor, revised, wording=result.interpretation.wording)
    with pytest.raises(ValidationError, match=NEEDS_SCREEN):
        issue(signer, ready, seen=previous.seen)
    fresh = rescreen(reviewer, ready, restored)
    assert rescreen_state(ready.pk).stage == "changed"
    current = decide(signer, ready, primary.interpretation)
    with pytest.raises(ValidationError) as stale:
        issue(signer, ready, seen=previous.seen)
    assert stale.value.code == "changed" and nothing_signed()
    issue(signer, ready)
    link = GynecologyRelease.objects.get()
    assert link.result == fresh and link.decision == current


def test_decision_link_choice_and_clock_are_checked_at_each_write(
    ready, discrepancy, supervisor, signer, monkeypatch, synthetic_pdf
):
    primary, result = discrepancy
    assign(ready, supervisor, supervise(signer))
    first = decide(signer, ready, primary.interpretation)
    decision = decide(signer, ready, result.interpretation)
    link = link_data(ready)
    for change in (
        {"decision_id": None},
        {"decision_id": first.pk},
        {"result_id": None},
        {"route": "direct"},
        {"effective_interpretation_id": primary.interpretation_id},
    ):
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            GynecologyRelease.objects.create(**(link | change))
        assert refusal.value.__cause__.diag.constraint_name == LINK
    with pytest.raises(IntegrityError) as refusal, transaction.atomic():
        GynecologyRelease.objects.create(**link)
        decide(signer, ready, primary.interpretation)
        Report.objects.create(case=ready)
    assert refusal.value.__cause__.diag.constraint_name == "reports_gynecology_gate"

    prior = decision.recorded_at - timedelta(microseconds=1)
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: prior)
        with pytest.raises(ValidationError) as refused:
            issue(signer, ready)
        assert refused.value.code == "clock"
    for change in ("decision", "wording", "time"):
        at = prior if change == "time" else timezone.now()
        document = original(ready, signer, at)
        with pytest.raises(IntegrityError) as refusal, transaction.atomic():
            GynecologyRelease.objects.create(**link)
            report = Report.objects.create(case=ready)
            if change == "decision":
                decide(signer, ready, primary.interpretation)
            elif change == "wording":
                section = document["gynecology"]
                section["interpretation"] = gynecology.choice(primary.interpretation)
                document["diagnoses"] = gynecology.diagnoses(section)
            insert_version(ready, signer, document=document, at=at, report_id=report.pk)
        assert refusal.value.__cause__.diag.constraint_name == RULE
    assert nothing_signed() and not GynecologyRelease.objects.exists()
    assert issue(signer, ready).sequence == 1


def test_revoked_signing_grant_and_failed_audit_preserve_reviews_without_issuing(
    ready, discrepancy, supervisor, signer, monkeypatch, synthetic_pdf
):
    assign(ready, supervisor, supervise(signer))
    decide(signer, ready)
    shown = preview_gynecology(signer, ready.pk)
    confirm = services._confirm_signer

    def revoke(*args, **kwargs):
        verified = confirm(*args, **kwargs)
        signer.user_permissions.remove(
            signer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
        )
        return verified

    with monkeypatch.context() as patch:
        patch.setattr(services, "_confirm_signer", revoke)
        with pytest.raises(PermissionDenied):
            issue(signer, ready, seen=shown.seen)
    supervise(signer)
    saved = archive(
        GynecologyRelease,
        RescreenResult,
        RescreenDecision,
        Report,
        ReportVersion,
        ReportFile,
        AuditEvent,
        SignOff,
        Notice,
    )

    def fail(*args, **kwargs):
        assert GynecologyRelease.objects.get().decision_id
        raise RuntimeError("Synthetic audit failure.")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="Synthetic audit failure"):
            issue(signer, ready, seen=shown.seen)
    assert archive(*saved) == saved and nothing_signed()
    assert issue(signer, ready, seen=shown.seen).sequence == 1


@pytest.mark.django_db(transaction=True)
def test_existing_signed_bytes_survive_upgrade_and_old_links_stay_unreviewed(
    ready, screener, supervisor, signer, renderer
):
    grant(supervisor, screener)
    screen(screener, ready, *choices(supervisor))
    with restore_release():
        first, old_link = issue_before_rescreen(screener, ready)
        with before_remote_sites():
            with before_intraoperative(ready):
                second = addendum(signer, ready, first)
                third = amendment(
                    signer, ready, first, values=[("site:A", "Updated synthetic source")]
                )
            baseline = archive(old_link, ReportVersion, ReportFile, SignOff)
    assert archive(*baseline) == baseline
    link = GynecologyRelease.objects.get()
    assert link.result_id is None and link.decision_id is None
    assert [first.sequence, second.sequence, third.sequence] == [1, 2, 3]
    assert addendum(signer, ready, third).sequence == 4


@pytest.mark.django_db(transaction=True)
def test_cannot_drop_the_record_of_an_issued_review(
    ready, discrepancy, supervisor, signer, synthetic_pdf
):
    assign(ready, supervisor, supervise(signer))
    decide(signer, ready)
    issue(signer, ready)
    saved = archive(GynecologyRelease, RescreenResult, RescreenDecision, ReportVersion)
    with restore_release(), pytest.raises(DatabaseError, match="Refusing to unapply reports.0022"):
        migrate(("reports", "0021_gynecology_amendments"))
    assert archive(*saved) == saved
