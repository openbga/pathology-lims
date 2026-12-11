"""The second fix round's lows (EA-17 to EA-20), the independent verification's reproductions
adopted: Start checks the previous use at its own clock, the list and the case's help say what a
use without authority does, the settings editor says when nobody is told, and a refused Start
keeps the person's words. Synthetic data only."""

import json
import re
from datetime import timedelta
from html import unescape
from pathlib import Path

from django.conf import settings as project
from django.db import connection
from django.urls import reverse

from emergency import services
from emergency.models import EmergencyUseEnd
from emergency.tests.conftest import emergency_permission
from jobs.outbox import DUMMY_BACKEND


def test_new_start_uses_current_time_for_the_previous_use(
    user_with_emergency, lab_settings, a_case, make_use
):
    # An expiry between the transaction's start and now, without a sleep.
    with connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp(), statement_timestamp()")
        began, now = cursor.fetchone()
    assert began < now
    deadline = began + (now - began) / 2
    old = make_use(
        user_with_emergency, a_case, started_at=deadline - timedelta(minutes=30), ends_at=deadline
    )
    new = services.start(
        actor=user_with_emergency,
        case_id=a_case.pk,
        reason=lab_settings.reasons[0],
        explanation="A second synthetic shift needs a fresh use.",
        settings_revision=lab_settings.revision,
    )
    assert new.pk != old.pk and new.started_at >= old.ends_at


def _editor_text(client, reviewer):
    client.force_login(reviewer)
    page = client.get(reverse("emergency:settings"))
    assert page.status_code == 200
    return unescape(page.content.decode()).lower()


def test_edit_settings_describes_disabled_mail(client, settings, reviewer, lab_settings):
    settings.EMAIL_BACKEND = DUMMY_BACKEND
    text = _editor_text(client, reviewer)
    assert "gets a notice" in text and "where the deployment sends email" in text
    assert "this deployment sends no email, so nobody is told" in text


def test_edit_settings_with_mail_on_does_not_say_nobody_is_told(
    client, settings, reviewer, lab_settings
):
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    assert "nobody is told" not in _editor_text(client, reviewer)


def test_duplicate_start_refusal_keeps_input_if_form_is_offered_again(
    client, monkeypatch, user_with_emergency, a_case, lab_settings
):
    # The competing use ends between the duplicate decision and the redraw.
    start = services.start

    def competing_start(**data):
        other = start(**(data | {"explanation": "Other tab started the exercise."}))
        try:
            return start(**data)
        finally:
            services.end(actor=user_with_emergency, use_id=other.pk)

    monkeypatch.setattr(services, "start", competing_start)
    client.force_login(user_with_emergency)
    words = "Keep this synthetic handover explanation."
    page = client.post(
        reverse("emergency:start", args=[a_case.pk]),
        {
            "settings_revision": lab_settings.revision,
            "reason": lab_settings.reasons[0],
            "explanation": words,
        },
    )
    assert page.status_code == 200 and page.context["form"] is not None
    assert words.encode() in page.content


def test_list_distinguishes_suspended_authority_from_a_reached_time_limit(
    client, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    user_with_emergency.user_permissions.remove(emergency_permission())
    client.force_login(reviewer)
    listing = client.get(reverse("emergency:list") + "?status=awaiting")
    assert listing.status_code == 200
    row = next(row for row in listing.content.decode().split("<tr>") if use.number in row)
    row = row.split("</tr>")[0]
    cells = re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)
    end_cell = cells[-2]
    assert "Awaiting review" in cells[-1]
    label = unescape(re.sub(r"<time\b.*?</time>|<[^>]+>", "", end_cell, flags=re.S)).strip()
    assert label == "Gives nothing, limit"


def test_case_help_describes_when_the_owner_can_end_from_the_case(
    client, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    case_url = reverse("cases:detail", args=[a_case.pk])
    end_url = reverse("emergency:end", args=[use.pk])
    assert end_url.encode() in client.get(case_url).content
    user_with_emergency.groups.clear()
    old_button = client.post(end_url)
    after = client.get(case_url)
    assert not EmergencyUseEnd.objects.filter(use=use).exists()
    assert old_button.status_code == 403 and after.status_code in (403, 404)
    help_text = Path(project.BASE_DIR, "docs/pages/cases/detail.json").read_text()

    def descriptions(item):
        if isinstance(item, dict):
            if item.get("label") == "End emergency access":
                yield item["description"]
            for child in item.values():
                yield from descriptions(child)
        if isinstance(item, list):
            for child in item:
                yield from descriptions(child)

    (description,) = descriptions(json.loads(help_text))
    assert "always" not in description.casefold()
    assert "laboratory role" in description
