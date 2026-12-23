"""What an account holds, in words: its kind, organization, admin console access, roles,
capabilities and portal access, read in a few statements.

The Deactivate page shows it and the deactivation record keeps it (accounts.deactivation). Every
reading is of the account as it stands; nothing here changes anything.
"""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db.models import Exists, OuterRef, Subquery

from .grant_ends import ended, has_ended, last_day_of
from .roles import CAPABILITIES, ROLE_LABELS, ROLES

KIND_STAFF = "Staff"
KIND_PORTAL = "Client portal"
SYSTEM_KIND = "Scheduled jobs"
CONSOLE = (("is_staff", "Admin console"), ("is_superuser", "Superuser"))


@dataclass
class Item:
    text: str
    note: str = ""


@dataclass
class Holdings:
    kind: str
    organization: str
    console: list
    roles: list
    capabilities: list
    portal: str


def _day(ends_at):
    return last_day_of(ends_at).isoformat()


def _group_order(pair):
    """Role groups in accounts.roles.ROLES order, then other groups by name."""
    name = pair[1]
    return (0, ROLES.index(name), "") if name in ROLES else (1, 0, name.lower())


def _group_words(name):
    return f"the {ROLE_LABELS[name]} role" if name in ROLES else f"the group “{name}”"


def direct_words(ends_at, over):
    """How a capability given directly is held, in words, with its last day."""
    if ends_at is None:
        return "Directly"
    if over:
        return f"Directly, ended after {_day(ends_at)}, gives nothing"
    return f"Directly, last day {_day(ends_at)}"


def portal_words(account, access, sites):
    """What a portal account sees of its organization, in words: its access (read with `over`) as
    it stands, with its last day, or what it sees once that has passed."""
    if account.client_id is None:
        return ""
    if access is None or not access.applies_to(account):
        return "No cases or reports"
    if access.over:
        return f"No cases or reports (access ended after {_day(access.ends_at)})"
    if access.whole_organization:
        words = "Its whole organization"
    elif sites:
        words = "Sites " + ", ".join(sites)
    else:
        return "No cases or reports"
    if access.ordering_clinician_id is not None:
        words += ", submits orders for a clinician"  # unnamed: these words are kept in the audit
    return f"{words}, last day {_day(access.ends_at)}" if access.ends_at else words


def holdings(account):
    """Holdings of `account` (a User read as it stands)."""
    from clients.models import PortalAccess
    from jobs.actor import system_account_id

    from .models import CapabilityEnd

    User = get_user_model()
    if account.pk == system_account_id():
        kind = SYSTEM_KIND
    else:
        kind = KIND_PORTAL if account.client_id is not None else KIND_STAFF
    held = sorted(
        User.groups.through.objects.filter(user_id=account.pk).values_list(
            "group_id", "group__name"
        ),
        key=_group_order,
    )
    capability_permissions = Permission.objects.filter(
        content_type__app_label="accounts", codename__in=list(CAPABILITIES)
    )
    ends = CapabilityEnd.objects.filter(
        user_id=OuterRef("user_id"), permission_id=OuterRef("permission_id")
    )
    direct = {
        codename: (ends_at, over)
        for codename, ends_at, over in User.user_permissions.through.objects.filter(
            user_id=account.pk, permission__in=capability_permissions
        )
        .annotate(ends_at=Subquery(ends.values("ends_at")[:1]), over=Exists(ends.filter(ended())))
        .values_list("permission__codename", "ends_at", "over")
    }
    group_grants = {}
    for group_id, codename in Group.permissions.through.objects.filter(
        group_id__in=[group_id for group_id, _name in held], permission__in=capability_permissions
    ).values_list("group_id", "permission__codename"):
        group_grants.setdefault(group_id, set()).add(codename)
    capabilities = []
    for codename, label in CAPABILITIES.items():
        if codename in direct:
            ends_at, over = direct[codename]
            capabilities.append(
                Item(f"{label} (ended)" if over else label, direct_words(ends_at, over))
            )
        for group_id, name in held:
            if codename in group_grants.get(group_id, ()):
                capabilities.append(Item(label, f"Through {_group_words(name)}"))
    access = None
    sites = []
    if account.client_id is not None:
        access = (
            PortalAccess.objects.filter(user_id=account.pk)
            .annotate(over=has_ended())
            .prefetch_related("sites")
            .first()
        )
        if access is not None:
            sites = sorted(site.name for site in access.sites.all())
    return Holdings(
        kind=kind,
        organization=account.client.name if account.client_id is not None else "",
        console=[label for flag, label in CONSOLE if getattr(account, flag)],
        roles=[ROLE_LABELS.get(name, name) for _group_id, name in held if name in ROLES],
        capabilities=capabilities,
        portal=portal_words(account, access, sites),
    )
