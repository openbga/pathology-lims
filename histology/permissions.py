"""Who works at the grossing bench. Pathologists, pathologists' assistants and supervisors gross
parts, add blocks, correct a gross description and withdraw a block (an administrator has these
roles). Every staff role reads the grossing queue and a case's grossing page, as it reads the case
(cases.selectors.readable_cases)."""

from accounts.roles import has_role, require_role

GROSS_ROLES = ("pathologist", "pathologists_assistant", "supervisor")


def can_gross(user):
    return has_role(user, *GROSS_ROLES)


def require_grosser(user):
    require_role(user, *GROSS_ROLES)


# Who cuts slides at microtomy and makes a part's touch and smear preparations.
CUT_ROLES = ("histotechnologist", "supervisor")


def can_cut(user):
    return has_role(user, *CUT_ROLES)


def require_cutter(user):
    require_role(user, *CUT_ROLES)


# Who records slides stained and checked, rejects a slide, and marks a case sent back ready again:
# the people who cut them (CUT_ROLES). Who sends a case ready for review back to histology: the
# people who receive it for review.
SEND_BACK_ROLES = ("pathologist", "pathologists_assistant", "supervisor")


def can_check(user):
    return can_cut(user)


def can_send_back(user):
    return has_role(user, *SEND_BACK_ROLES)
