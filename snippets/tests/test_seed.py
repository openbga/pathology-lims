import secrets

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.setup import setup_lab
from core.demo import is_sealed
from core.management.commands.seed_demo import DEMO_LAB_NAME, check_published_passwords
from core.models import Lab
from snippets.models import Snippet, Target
from snippets.services import retire_snippet

pytestmark = pytest.mark.django_db


@pytest.fixture
def demo_credentials(monkeypatch):
    for attempt in range(3):
        password, admin_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        try:
            check_published_passwords(password, admin_password)
        except CommandError:
            if attempt == 2:
                raise
        else:
            break
    monkeypatch.setenv("DEMO_PASSWORD", password)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", admin_password)


def test_sealed_demo_seed_retains_the_history_on_a_second_run(demo_credentials):
    call_command("seed_demo", verbosity=0)
    assert is_sealed(Lab.objects.get())
    rows = list(Snippet.objects.values_list("pk", flat=True))
    assert len(rows) == 5
    snippet = Snippet.objects.get(target=Target.DIAGNOSIS)
    retire_snippet(
        snippet.owner, snippet_id=snippet.pk, expected_revision=1, reason="Keep this retired."
    )
    call_command("seed_demo", verbosity=0)
    assert list(Snippet.objects.values_list("pk", flat=True)) == rows
    assert snippet.revisions.count() == 2
    assert snippet.revisions.first().retired


def test_seed_does_not_add_reusable_wording_to_an_unsealed_laboratory(demo_credentials):
    setup_lab(
        lab_name=DEMO_LAB_NAME,
        username="synthetic_owner",
        email="owner@example.invalid",
        password=secrets.token_urlsafe(24),
    )
    call_command("seed_demo", verbosity=0)
    assert not is_sealed(Lab.objects.get())
    assert not Snippet.objects.exists()
