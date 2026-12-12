"""A portal account's own report-ready notices. Access and security mail are independent."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from accounts.models import User
from core.audit import record_event
from core.concurrency import at_read_committed, check_original_state

from .models import ReportNoticePreference
from .permissions import require_client


def preference_for(user):
    require_client(user)
    return ReportNoticePreference.objects.filter(user=user).first() or ReportNoticePreference(
        user=user
    )


@transaction.atomic
def change_preference(*, actor, expected):
    """The account serializes first creation too. A sender holds it FOR SHARE through send."""
    held = hold_actor(actor)
    require_client(held)
    if not at_read_committed() or not expected:
        raise ValidationError("Check the current setting and try again.")
    current = User.objects.select_for_update(no_key=True).get(pk=held.pk)
    require_client(current)
    if current.client_id != actor.client_id:
        raise PermissionDenied
    preference = preference_for(current)
    check_original_state(preference, expected)
    before = {"enabled": preference.enabled}
    preference.enabled = not preference.enabled
    preference.revision += 1
    preference.save()
    record_event(
        actor=current,
        action="report_notices.changed",
        obj=preference,
        before=before,
        after={"enabled": preference.enabled},
    )
    return preference.enabled
