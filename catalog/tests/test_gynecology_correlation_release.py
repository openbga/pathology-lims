"""The laboratory's classification follows the exact signed choice revision."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from catalog.models import GynecologyChoiceRevision
from core.models import AuditEvent, SignOff
from core.signoffs import intact
from cytology.queues import screening_cases
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, revise, screen
from reports.models import GynecologyRelease, ReportFile, ReportVersion
from reports.selectors import preview_gynecology, version_content, version_pdf
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import *  # noqa: F403 - synthetic accession and signing fixtures
from reports.tests.conftest import nothing_signed
from reports.tests.gynecology_helpers import issue, supervise
from reports.tests.test_amendment_release import review
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_review_round1_storage import archive

from .test_gynecology_settings_storage import CORRELATION, legacy_choice

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["requires_correlation", "is_unsatisfactory"])
def flag(request):
    return request.param


@pytest.fixture
def interpretation(ready, screener, supervisor, signer, flag):
    original, adequacy = choices(supervisor, allow_release=False, is_negative=False)
    marked = revise(supervisor, original, **{flag: True})
    screen(screener, ready, marked, adequacy)
    assign(ready, supervisor, supervise(signer))
    return marked


def test_restoring_the_flag_cannot_release_an_earlier_selection(
    ready, supervisor, signer, screener, interpretation, flag
):
    seen = preview_gynecology(signer, ready.pk).seen
    assert list(screening_cases(signer, "confirmation")) == [ready.pk]
    unmarked = revise(supervisor, interpretation, **{flag: False})
    revise(supervisor, unmarked, **{flag: True})
    assert not screening_cases(signer, "confirmation").exists()
    assert list(screening_cases(screener, "gynecology")) == [ready.pk]
    with pytest.raises(ValidationError):
        issue(signer, ready, seen=seen)
    with pytest.raises(ValidationError):
        preview_gynecology(signer, ready.pk)
    assert nothing_signed()


def test_reordering_allows_release_and_later_edits_leave_the_signed_revision_intact(
    ready, supervisor, signer, interpretation, flag, synthetic_pdf
):
    moved = revise(supervisor, interpretation, position=4)
    assert list(screening_cases(signer, "confirmation")) == [ready.pk]
    made = issue(signer, ready)
    body = version_content(supervisor, made.number)
    pdf = version_pdf(supervisor, made.number)
    selected = body["gynecology"]["interpretation"]
    assert selected["revision_id"] == interpretation.pk
    assert "requires_correlation" not in selected and "is_unsatisfactory" not in selected
    assert GynecologyRelease.objects.get().effective_interpretation == moved
    assert getattr(moved, flag) is True
    frozen = archive(GynecologyRelease, ReportVersion, ReportFile, SignOff)
    revise(supervisor, moved, is_active=False, **{flag: False})
    interpretation.refresh_from_db()
    assert getattr(interpretation, flag) is True
    assert version_content(supervisor, made.number) == body
    assert version_pdf(supervisor, made.number) == pdf
    assert archive(*frozen) == frozen


def test_changing_unsatisfactory_invalidates_a_pending_amendment_but_keeps_both_signatures(
    ready, supervisor, screener, signer, synthetic_pdf
):
    screen(screener, ready, *choices(supervisor, allow_release=False, is_negative=False))
    assign(ready, supervisor, supervise(signer))
    first = issue(signer, ready)
    original = version_content(supervisor, first.number)
    replacement, _ = choices(supervisor, suffix="NEXT", allow_release=False, is_negative=False)
    key = "gynecology:interpretation"
    saved(signer, ready, first, values=[(key, str(replacement.pk))])
    seen = review(signer, ready, first).seen
    no = revise(supervisor, replacement, is_unsatisfactory=False)
    with pytest.raises(ValidationError) as refused:
        amendment(signer, ready, first, seen=seen)
    assert refused.value.code == "changed"
    assert ReportVersion.objects.count() == 1
    revised = amendment(signer, ready, first, values=[(key, str(no.pk))])
    content = version_content(supervisor, revised.number)
    selected = content["gynecology"]["interpretation"]
    assert selected["revision_id"] == no.pk and "is_unsatisfactory" not in selected
    frozen = archive(GynecologyRelease, ReportVersion, ReportFile, SignOff)
    revise(supervisor, no, is_unsatisfactory=True)
    no.refresh_from_db()
    assert no.is_unsatisfactory is False
    assert version_content(supervisor, first.number) == original
    assert version_content(supervisor, revised.number) == content
    assert archive(*frozen) == frozen
    assert all(intact(row) for row in SignOff.objects.all())


@pytest.mark.django_db(transaction=True)
def test_older_writer_can_issue_before_rollback_and_the_next_upgrade_keeps_the_release(
    ready, supervisor, screener, signer, synthetic_pdf
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    old = [("catalog", CORRELATION)]
    legacy = executor.loader.project_state(old).apps
    selected = legacy_choice(legacy, supervisor, "OLD-I")
    part = legacy_choice(legacy, supervisor, "OLD-A", kind="adequacy")
    interpretation = GynecologyChoiceRevision.objects.get(choice_id=selected)
    adequacy = GynecologyChoiceRevision.objects.get(choice_id=part)
    screen(screener, ready, interpretation, adequacy)
    assign(ready, supervisor, supervise(signer))
    issued = issue(signer, ready)
    body = version_content(supervisor, issued.number)
    pdf = version_pdf(supervisor, issued.number)
    frozen = archive(GynecologyRelease, ReportVersion, ReportFile, SignOff, AuditEvent)
    try:
        executor.migrate(old)
        assert archive(*frozen) == frozen
    finally:
        MigrationExecutor(connection).migrate(heads)
    assert archive(*frozen) == frozen
    revise(supervisor, interpretation, is_unsatisfactory=True)
    assert GynecologyRelease.objects.get().effective_interpretation.is_unsatisfactory is None
    assert version_content(supervisor, issued.number) == body
    assert version_pdf(supervisor, issued.number) == pdf
    assert intact(SignOff.objects.get())
