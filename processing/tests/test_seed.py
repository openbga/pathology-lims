import pytest
from django.core.management import call_command

from accounts.models import User
from processing import selectors
from processing.models import Embedding, Run
from processing.tests.helpers import start


@pytest.mark.django_db
def test_seed_shows_ended_and_active_runs_and_preserves_visitor_work(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-test-password-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)

    actor = User.objects.get(username="demo_histotechnologist")
    ended, active = Run.objects.order_by("pk")
    history = selectors.workspace(actor, run_id=ended.pk)
    current = selectors.workspace(actor, run_id=active.pk)
    assert history.ended_at and history.counted == 1
    assert not current.ended_at and current.counted == current.missing == current.repeated == 1
    assert history.is_demonstration and current.is_demonstration
    counted = next(row for row in current.rows if row.scan_id)
    assert counted.repeats == 1 and counted.embedded_at
    assert [visit.run_id for visit in counted.other_runs] == [ended.pk]

    visitor_block = selectors.available(actor).get(pk=counted.item.pk)
    visitor = start(actor, visitor_block)
    call_command("seed_demo", verbosity=0)
    assert list(Run.objects.order_by("pk").values_list("pk", flat=True)) == [
        ended.pk,
        active.pk,
        visitor,
    ]
    assert Embedding.objects.count() == 1
