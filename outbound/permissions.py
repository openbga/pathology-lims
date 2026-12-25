"""Who keeps the export targets, reads the outbound messages and resends one: administrators. A
message shows a report version's number, never its content."""

from accounts.roles import require_role

KEEPER_ROLES = ("admin",)


def require_keeper(user):
    require_role(user, *KEEPER_ROLES)
