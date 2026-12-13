"""Cytotechnologists record work. Staff who review drafts can also read that work."""

from accounts.roles import has_role, require_role
from signout.permissions import DRAFT_READERS

SCREEN_ROLES = ("cytotechnologist",)
REVIEW_ROLES = (*SCREEN_ROLES, *DRAFT_READERS)


def can_screen(user):
    return has_role(user, *SCREEN_ROLES)


def require_screener(user):
    require_role(user, *SCREEN_ROLES)


def can_review(user):
    return has_role(user, *REVIEW_ROLES)


def require_reviewer(user):
    require_role(user, *REVIEW_ROLES)
