"""Staff read the register. The people who maintain custody locations maintain it."""

from custody.permissions import can_manage_locations, require_manager


def can_manage_laboratories(user):
    return can_manage_locations(user)


def require_laboratory_manager(user):
    require_manager(user)
