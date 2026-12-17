"""What the signed-in user sees in the supported deployment configurations."""

import re

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.form_surfaces import form_route_patterns
from emergency import services
from emergency.forms import SettingsForm
from emergency.models import EmergencySettings
from emergency.notices import TOPIC
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.outbox import DUMMY_BACKEND


def test_start_with_delivery_off_describes_the_actual_notification(
    settings, client, user_with_emergency, reviewer, lab_settings, a_case
):
    settings.EMAIL_BACKEND = DUMMY_BACKEND
    client.force_login(user_with_emergency)
    url = reverse("emergency:start", args=[a_case.pk])
    opening = client.get(url)
    response = client.post(
        url,
        {
            "settings_revision": lab_settings.revision,
            "reason": lab_settings.reasons[0],
            "explanation": "The simulated incident needs prompt review.",
        },
    )
    assert response.status_code == 302
    notice = Notice.objects.get(topic=TOPIC, recipient=reviewer)
    assert (notice.status, notice.not_sent_reason) == (
        NoticeStatus.NOT_SENT,
        NotSentReason.MAIL_OFF,
    )
    assert "are told by email that it was used" not in opening.content.decode()


@pytest.mark.parametrize("route, args", [("emergency:settings", []), ("emergency:start", [1])])
def test_dedicated_task_forms_use_the_shared_dialog(route, args):
    url = reverse(route, args=args)
    assert any(re.fullmatch(entry["pattern"], url) for entry in form_route_patterns())


@pytest.mark.parametrize("field", ["reason", "reasons"])
def test_settings_reason_explains_which_details_to_leave_out(field):
    guidance = SettingsForm.base_fields[field].help_text.lower()
    assert "patient" in guidance, guidance


@pytest.mark.parametrize("field", ["reasons", "notify_roles"])
def test_settings_service_returns_a_field_error_for_a_non_list(field, reviewer):
    values = {
        "minutes": 30,
        "notify_roles": ["admin"],
        "reasons": ["An urgent finding"],
        "expected_revision": 0,
        "reason": "Synthetic change of settings",
    }
    values[field] = 1
    with pytest.raises(ValidationError) as refused:
        services.save_settings(actor=reviewer, **values)
    assert field in refused.value.error_dict
    assert not EmergencySettings.objects.exists()


@pytest.mark.parametrize("row_label", ["Told by email when it is used", "Reasons to choose from"])
def test_every_seeded_setting_is_identified_as_demonstration(
    row_label, reviewer, client, lab_settings
):
    lab_settings.is_demonstration = True
    lab_settings.save(update_fields=["is_demonstration"])
    client.force_login(reviewer)
    page = client.get(reverse("security-settings"))
    rows = re.findall(r"<tr\b[^>]*>.*?</tr>", page.content.decode(), re.S)
    row = next(row for row in rows if row_label in row)
    assert (
        "demonstration" in row.lower() or "demonstration settings" in page.content.decode().lower()
    )


# The Administrator's dashboard figure (selectors.awaiting_review_figure) is rendered by the
# dashboards item; its link test belongs with that page.
