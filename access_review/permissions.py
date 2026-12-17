"""Reviewing activity is an explicit grant, separate from viewing patient information."""

from django.core.exceptions import PermissionDenied

from accounts.roles import REVIEW_ACCESS_CAPABILITY, require_capability, require_staff


def require_reviewer(account):
    if account is None:
        raise PermissionDenied
    require_staff(account)
    require_capability(account, REVIEW_ACCESS_CAPABILITY)
