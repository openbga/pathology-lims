"""Review, correction and ordinary amendment opening share the same guarded transaction."""

import pytest
from django.core.exceptions import ValidationError

from cytology.correlation import record_review
from cytology.correlation_selectors import correlation_rows, review
from cytology.models import CorrelationReview
from histology.tests.conftest import he as he
from reports.models import AmendmentRevision
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import category_for_test
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer

from .correlation_helpers import correlation_cases as correlation_cases

pytestmark = pytest.mark.django_db


@pytest.fixture
def pair(correlation_cases):
    return correlation_cases.flagged(), correlation_cases.surgery()


def form(actor, pair, **changes):
    left, right = pair
    return (
        dict(
            actor=actor,
            trigger_id=left.pk,
            peer_id=right.pk,
            evidence=review(actor, left.pk, right.pk).evidence,
            outcome="agreement",
        )
        | changes
    )


def significant(actor, pair, **changes):
    category = category_for_test()
    return (
        form(
            actor,
            pair,
            outcome="minor",
            cause="Private example.",
            affects_care=True,
            target_id=pair[1].pk,
            category_id=category.pk,
            category_revision=category.revision,
            amendment_reason="Update this example.",
        )
        | changes
    )


def test_record_and_correct_only_the_current_decision(signer, pair):
    left, right = pair
    initial = form(signer, pair)
    saved = record_review(**initial)
    assert not correlation_rows(signer).exists()
    with pytest.raises(ValidationError) as stale:
        record_review(**initial)
    assert stale.value.code == "stale"
    with pytest.raises(ValidationError, match="unchanged"):
        record_review(**form(signer, pair, reason="A reason alone."))
    correction = record_review(
        **form(
            signer,
            pair,
            outcome="major",
            cause="Example.",
            affects_care=False,
            reason="Correction.",
        )
    )
    page = review(signer, left.pk, right.pk)
    assert correction.previous == saved and page.head.pk == correction.pk
    assert [r.number for r in page.history] == [2, 1]
    assert page.head.reason == correction.reason and not page.head.affects_care
    assert correction.audit_event.actor == signer
    assert CorrelationReview.objects.count() == 2


def test_open_an_amendment_in_the_same_transaction(signer, pair):
    data = significant(signer, pair)
    saved = record_review(**data)
    revision = AmendmentRevision.objects.get(draft_id=saved.draft_id)
    assert saved.amendment_revision == revision and not saved.reuse_draft
    assert revision.reason == data["amendment_reason"] and revision.amendment_values == {}
    assert revision.source == pair[1] and revision.draft.target == pair[1]
    page = review(signer, pair[0].pk, pair[1].pk)
    assert page.head.target == page.peer.source and page.head.draft_id == saved.draft_id
    assert page.head.issued is None and page.head.replacement is None
    assert page.peer.draft_id == saved.draft_id


def test_explicit_decisions_and_corrections_without_changing_the_issued_cases(signer, pair):
    from core.models import AuditEvent
    from cytology.models import RescreenResult
    from reports.models import AmendmentDraft, ReportVersion

    data = form(signer, pair)
    reports = list(ReportVersion.objects.with_content().values_list("pk", "content_sha256"))
    for wrong in (
        {"outcome": "guess"},
        {"outcome": "unrelated", "cause": "   "},
        {"outcome": "minor", "cause": "Observed."},
        {"outcome": "major", "cause": "Observed.", "affects_care": 1},
        {"outcome": "major", "cause": "\u00a0", "affects_care": False},
        {"affects_care": False},
        {"reuse_draft": True},
        {"category_id": 1},
        {"target_id": pair[0].pk},
        {"reason": "A correction needs a previous entry."},
        {"cause": "x" * 2001},
        {"cause": "bad\x00value"},
        {"evidence": ""},
        {"trigger_id": True},
        {"peer_id": 2**63},
        {"peer_id": pair[0].pk},
    ):
        with pytest.raises(ValidationError):
            record_review(**(data | wrong))
    assert not CorrelationReview.objects.exists()
    unrelated = record_review(**(data | {"outcome": "unrelated", "cause": "Unrelated example."}))
    assert not unrelated.draft_id and unrelated.affects_care is None
    assert not correlation_rows(signer).exists()
    with pytest.raises(ValidationError, match="reason"):
        record_review(**form(signer, pair))
    decision = record_review(
        **form(signer, pair, reason="Reconsidered association.", cause="Example supporting note.")
    )
    assert decision.previous == unrelated
    assert decision.cause == "Example supporting note." and decision.outcome == "agreement"
    assert not AmendmentDraft.objects.exists() and not RescreenResult.objects.exists()
    events = AuditEvent.objects.filter(object_type="cytology.correlationreview")
    assert events.count() == 2
    assert not any("example" in str(event.after).lower() or event.reason for event in events)
    assert list(ReportVersion.objects.values_list("pk", "content_sha256")) == reports


def test_lookback_only_targets_the_current_prior_source(signer, correlation_cases):
    from reports.tests.addenda import addendum
    from reports.tests.amendments import amendment

    current, prior = correlation_cases.flagged(), correlation_cases.negative()
    case = prior.report.case
    correction = amendment(signer, case, prior)
    add = addendum(signer, case, correction)
    pair = (current, prior)
    with pytest.raises(ValidationError):
        record_review(**form(signer, pair, outcome="unrelated", cause="An example."))
    options = significant(signer, pair)
    for wrong in [current.pk, prior.pk, add.pk, True]:
        with pytest.raises(ValidationError, match="affected report"):
            record_review(**(options | {"target_id": wrong}))
    decision = record_review(**(options | {"target_id": None}))
    assert decision.draft.target_id == decision.peer_source_id == correction.pk
    assert decision.peer_latest_id == add.pk


def test_authority_and_evidence_are_current_for_both_cases(
    signer, pair, make_user, billing, supervisor, clinic, monkeypatch
):
    from datetime import timedelta

    from django.core.exceptions import PermissionDenied
    from django.utils import timezone

    from accounts.models import CapabilityEnd, User
    from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
    from cytology import correlation_selectors as selectors
    from cytology.permissions import can_correlate
    from reports.tests.gynecology_helpers import supervise

    left, right = pair
    data = form(signer, pair)
    for actor in (
        make_user("admin-correlation", "admin", is_superuser=True),
        supervisor,
        supervise(make_user("no-role")),
        make_user("portal-correlation", client=clinic),
        supervise(make_user("inactive-correlation", "billing", is_active=False)),
    ):
        assert not can_correlate(actor)
        for read, args in (
            (correlation_rows, ()),
            (selectors.trigger, (left.pk,)),
            (review, (left.pk, right.pk)),
        ):
            with pytest.raises(PermissionDenied):
                read(actor, *args)
        with pytest.raises(PermissionDenied):
            record_review(**(data | {"actor": actor}))
    supervise(billing)
    with pytest.raises(ValidationError, match="changed"):
        record_review(**(data | {"actor": billing}))
    with pytest.raises(PermissionDenied):
        record_review(**significant(billing, pair))
    direct = billing.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=billing, permission=direct, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        correlation_rows(billing)
    billing.groups.get().permissions.add(direct)
    assert can_correlate(billing) and correlation_rows(billing).count() == 1
    User.objects.filter(pk=billing.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        review(billing, left.pk, right.pk)
    original = selectors.readable_cases
    for hidden in pair:
        with monkeypatch.context() as patch:
            patch.setattr(
                selectors,
                "readable_cases",
                lambda actor, pk=hidden.report.case_id: original(actor).exclude(pk=pk),
            )
            assert not correlation_rows(signer).exists()
            assert review(signer, left.pk, right.pk) is None
            with pytest.raises(ValidationError, match="changed"):
                record_review(**data)
    assert not CorrelationReview.objects.exists()


def test_reusing_an_owned_draft_keeps_the_exact_reason_and_changes(signer, pair):
    from reports.models import AmendmentDraft
    from reports.tests.amendments import saved

    current, other = pair
    before_draft = significant(signer, pair)
    case = other.report.case
    first = saved(signer, case, other, reason="Client wording.")
    with pytest.raises(ValidationError, match="changed"):
        record_review(**before_draft)
    amend = dict(
        outcome="major", affects_care=True, cause="Private.", target_id=other.pk, reuse_draft=True
    )
    seen = form(signer, pair, **amend)
    with pytest.raises(ValidationError, match="Confirm"):
        record_review(**(seen | {"reuse_draft": False}))
    with pytest.raises(ValidationError, match="without changing"):
        record_review(**(seen | {"amendment_reason": "Do not overwrite."}))
    second = saved(signer, case, other, reason="Changed client wording.")
    with pytest.raises(ValidationError, match="changed"):
        record_review(**seen)
    saved_review = record_review(**form(signer, pair, **amend))
    assert saved_review.reuse_draft and saved_review.draft_id == first.draft_id
    assert saved_review.amendment_revision_id == second.pk
    assert AmendmentDraft.objects.count() == 1 and AmendmentRevision.objects.count() == 3
    assert saved_review.amendment_revision.reason == "Changed client wording."
    assert saved_review.amendment_revision.amendment_values == second.amendment_values
    correction = record_review(**form(signer, pair, reason="Correct decision."))
    assert not correction.draft_id
    assert AmendmentDraft.objects.get() == saved_review.draft
    assert review(signer, current.pk, other.pk).history[1].draft_id == saved_review.draft_id


@pytest.mark.parametrize("same_draft", [True, False])
def test_only_the_linked_drafts_issue_counts_as_its_replacement(
    signer, pair, make_user, same_draft
):
    from reports.tests.amendments import amendment
    from reports.tests.conftest import grant_sign_out

    current, other = pair
    action = record_review(**significant(signer, pair))
    colleague = grant_sign_out(make_user("colleague-signer", "pathologist"))
    updated = amendment(signer if same_draft else colleague, other.report.case, other)
    detail = review(signer, current.pk, other.pk)
    assert detail.current and detail.peer.source.pk == updated.pk
    assert detail.head.target.pk == action.peer_source_id
    if same_draft:
        assert detail.head.issued.pk == updated.pk and detail.head.replacement is None
    else:
        assert detail.head.replacement.pk == updated.pk and detail.head.issued is None
    assert not correlation_rows(signer).exists()


def test_reject_stale_category_and_roll_back_draft_if_audit_fails(signer, pair, monkeypatch):
    from core.models import AuditEvent
    from cytology import correlation
    from reports.models import AmendmentDraft

    options = significant(signer, pair, target_id=pair[0].pk)
    category = category_for_test()
    category.is_active, category.revision = False, 2
    category.save()
    for edits in (
        {},
        {"category_revision": 2},
        {"category_revision": True},
        {"category_id": None},
        {"amendment_reason": " "},
        {"target_id": None},
        {"reuse_draft": True},
    ):
        with pytest.raises(ValidationError):
            record_review(**(options | edits))
    category.is_active, category.revision = True, 3
    category.save()
    with pytest.raises(ValidationError):
        record_review(**options)
    options["category_revision"] = 3

    def failure(**kwargs):
        assert AmendmentDraft.objects.get().target_id == pair[0].pk
        raise RuntimeError("Example audit refusal")

    with monkeypatch.context() as patch:
        patch.setattr(correlation, "record_event", failure)
        with pytest.raises(RuntimeError, match="audit refusal"):
            record_review(**options)
    assert not CorrelationReview.objects.exists() and not AmendmentDraft.objects.exists()
    assert not AmendmentRevision.objects.exists()
    assert not AuditEvent.objects.filter(action="report.amendment_opened").exists()
    saved = record_review(**options)
    assert saved.draft.target_id == pair[0].pk
