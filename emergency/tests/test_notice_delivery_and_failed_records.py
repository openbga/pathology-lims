"""Use the real HTTP and notification boundaries with Django's in-memory mail backend."""

from django.core import mail
from django.db import DatabaseError
from django.urls import reverse

from core import access
from core.models import AccessRecord
from emergency import notices, services
from emergency.tests.conftest import name_reveal
from jobs import outbox
from jobs.models import Notice


def test_a_failed_access_record_write_withholds_the_answer(
    client, settings, monkeypatch, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    client.raise_request_exception = False
    settings.DEBUG = False

    def unavailable(*args, **kwargs):
        raise DatabaseError("Synthetic write unavailable")

    # A read a use gave is recorded in its own transaction (core.access.record_now); every other
    # read with the answer (core.access.write): both unavailable here.
    monkeypatch.setattr(access, "write", unavailable)
    monkeypatch.setattr(access, "record_now", unavailable)
    answer = client.post(name_reveal(a_case))
    assert answer.status_code == 500
    assert "Qqcasegiven" not in answer.content.decode()
    assert "no-store" in answer["Cache-Control"]
    assert not AccessRecord.objects.filter(emergency_use_id=use.pk).exists()


def test_delivery_checks_the_current_recipients_and_addresses(
    settings, reviewer, make_user, user_with_emergency, a_case, lab_settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    former = make_user("former-reviewer", "admin")
    use = services.start(
        actor=user_with_emergency,
        case_id=a_case.pk,
        reason=lab_settings.reasons[0],
        explanation="Exercise for this shift.",
        settings_revision=1,
    )
    former.groups.clear()
    reviewer.email = "updated-recipient@example.invalid"
    reviewer.save(update_fields=["email"])
    waiting = Notice.objects.filter(topic=notices.TOPIC, object_id=use.pk)
    assert outbox.attempt(waiting.get(recipient=former).pk) == "not_sent"
    assert outbox.attempt(waiting.get(recipient=reviewer).pk) == "sent"
    (message,) = mail.outbox
    assert message.to == [reviewer.email]
    assert reverse("emergency:use", args=[use.pk]) in message.body
    assert a_case.number in message.body and use.explanation not in message.body
