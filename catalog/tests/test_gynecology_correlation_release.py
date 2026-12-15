"""The laboratory's classification follows the exact signed choice revision."""

import pytest
from django.core.exceptions import ValidationError

from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, revise, screen
from reports.models import GynecologyRelease, ReportFile, ReportVersion
from reports.selectors import preview_gynecology, version_content
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403 - synthetic accession and signing fixtures
from reports.tests.conftest import nothing_signed
from reports.tests.gynecology_helpers import issue, supervise
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_review_round1_storage import archive

pytestmark = pytest.mark.django_db


@pytest.fixture
def interpretation(ready, screener, supervisor, signer):
    original, adequacy = choices(supervisor, allow_release=False, is_negative=False)
    marked = revise(supervisor, original, requires_correlation=True)
    screen(screener, ready, marked, adequacy)
    assign(ready, supervisor, supervise(signer))
    return marked


def test_restoring_the_flag_cannot_release_an_earlier_selection(
    ready, supervisor, signer, interpretation
):
    seen = preview_gynecology(signer, ready.pk).seen
    unmarked = revise(supervisor, interpretation, requires_correlation=False)
    revise(supervisor, unmarked, requires_correlation=True)
    with pytest.raises(ValidationError):
        issue(signer, ready, seen=seen)
    with pytest.raises(ValidationError):
        preview_gynecology(signer, ready.pk)
    assert nothing_signed()


def test_reordering_allows_release_and_later_edits_leave_the_signed_revision_intact(
    ready, supervisor, signer, interpretation, synthetic_pdf
):
    moved = revise(supervisor, interpretation, position=4)
    made = issue(signer, ready)
    body = version_content(supervisor, made.number)
    selected = body["gynecology"]["interpretation"]
    assert selected["revision_id"] == interpretation.pk
    assert "requires_correlation" not in selected
    assert GynecologyRelease.objects.get().effective_interpretation == moved
    frozen = archive(GynecologyRelease, ReportVersion, ReportFile)
    revise(supervisor, moved, requires_correlation=False, is_active=False)
    interpretation.refresh_from_db()
    assert interpretation.requires_correlation
    assert version_content(supervisor, made.number) == body
    assert archive(*frozen) == frozen
