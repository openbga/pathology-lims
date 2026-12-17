"""Responsibilities follow today's assignment until R1, then signing authority."""

from signout.permissions import can_take


def responsible(user, *, signed, assignee):
    if signed:
        from reports.services import can_add_addendum

        return can_add_addendum(user)
    return can_take(user) and assignee == user.pk
