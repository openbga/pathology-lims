"""Fixtures for every test suite run from the repository root (pyproject testpaths)."""

import pytest


@pytest.fixture(autouse=True)
def _confirmed_unless_marked(request, monkeypatch):
    """Tests that are not about Confirm it is you (accounts.confirmation) save as if the person had
    just confirmed it is them (accounts.confirmation.check, which current() and every form that asks
    read), so that every such form need not be filled in twice. A test marked `confirmation` gets
    the real check."""
    if request.node.get_closest_marker("confirmation") is None:
        monkeypatch.setattr("accounts.confirmation.check", lambda request: (True, None))


@pytest.fixture(autouse=True, scope="session")
def _audited_records_are_accounted_for():
    """A change that names a case belongs in its patient's activity report (Access review). Every
    type of record the application audits is either linked there or listed with the reason why it
    names no case (access_review.records); a change of any other type fails the test making it."""
    from django.apps import apps
    from django.db.models.signals import pre_save

    from access_review.records import is_accounted_for
    from core.models import AuditEvent

    known = {model._meta.label_lower for model in apps.get_models()}

    def check(sender, instance, **kwargs):
        label = instance.object_type
        assert label not in known or is_accounted_for(label), (
            f"{label} is audited, but patient activity neither links it (access_review.activity) "
            "nor lists why it names no case (access_review.records.WITHOUT_CASE)."
        )

    pre_save.connect(check, sender=AuditEvent, weak=False)
    yield
    pre_save.disconnect(check, sender=AuditEvent)
