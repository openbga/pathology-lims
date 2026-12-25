"""Who works the queue of reportable cases, and who keeps the lists behind it. An entry says which
codes or words of a diagnosis matched, so the queue is read, and its outcomes recorded, by the
staff who read diagnoses (signout.permissions.DRAFT_READERS). Supervisors keep the lists, as they
keep the code systems (codes.permissions). An administrator does both through those roles."""

from accounts.roles import has_role, require_role
from codes.permissions import KEEPER_ROLES
from signout.permissions import DRAFT_READERS

QUEUE_ROLES = DRAFT_READERS


def require_worker(user):
    require_role(user, *QUEUE_ROLES)


def can_keep_lists(user):
    return has_role(user, *KEEPER_ROLES)


def require_list_keeper(user):
    require_role(user, *KEEPER_ROLES)
