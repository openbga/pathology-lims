"""Synthetic gynecologic signatures through the ordinary request and factor checks."""

from django.contrib.auth.models import Permission

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from reports.selectors import preview_gynecology
from reports.services import sign_gynecology
from reports.tests.conftest import PASSWORD, signed_in


def supervise(user):
    user.user_permissions.add(
        Permission.objects.get(
            codename=SUPERVISE_CYTOLOGY_CAPABILITY, content_type__app_label="accounts"
        )
    )
    return user


def issue(user, case, *, seen=None, password=PASSWORD, otp=None, request_user=None):
    if seen is None:
        seen = preview_gynecology(user, case.pk).seen
    with signed_in(request_user or user):
        return sign_gynecology(actor=user, case_id=case.pk, seen=seen, password=password, otp=otp)
