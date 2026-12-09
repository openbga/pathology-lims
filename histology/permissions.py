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
