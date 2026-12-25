"""A send-out summary, and an amended report that corrects one, are matched by the summary they
print. Synthetic data."""

import pytest

from referrals.tests.test_dispatch import outside as outside
from reportable import services
from reportable.models import QueuedReport, RuleKind
from reports.tests import test_referral_release as release
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403 - report fixtures
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def test_a_summary_and_its_correction_are_matched(linked, viewer_signer, supervisor):  # noqa: F811
    for registry, value in (("First registry", "nevus, sent"), ("Second registry", "melanoma")):
        found = services.create_list(actor=supervisor, registry=registry, source="Invented")
        services.add_rules(
            actor=supervisor, list_id=found.pk, kind=RuleKind.TEXT, system_id=None, values=value
        )
    case, first, source = linked
    text = "Benign nevus, sent out and invented."
    added = release.issue(viewer_signer, case, first, source, text=text)
    entry = QueuedReport.objects.get()
    assert (entry.list.registry, entry.version_id) == ("First registry", added.pk)
    revised = release.correct(viewer_signer, case, added, summary="Melanoma, invented.")
    entry = QueuedReport.objects.get(list__registry="Second registry")
    assert entry.version_id == revised.pk
