"""Who may do what: staff roles (the role groups) and explicit capabilities.

Roles are Django groups with fixed names, created by `setup_lab`. A client portal account
(`user.client_id` set) holds no role and no capability. Superuser status alone grants no role and
no capability: it opens the admin console, which is deployment-owner work.

Capabilities are explicit permissions on accounts.User, granted to a person or to a group in the
admin console. No role implies one, the admin role included, and no group receives one at setup. A
grant to a person may have a last day (accounts.grant_ends), after which it gives nothing.
"""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef

# A neutral starting set for an anatomic pathology laboratory. Each is a Django group of this
# name, created by `setup_lab`; renaming one is a change here, in ROLE_LABELS, and in the demo
# seed's accounts (core.management.commands.seed_demo derives one account per role).
ROLES = (
    "admin",
    "supervisor",
    "pathologist",
    "pathologists_assistant",
    "histotechnologist",
    "cytotechnologist",
    "client_services",
    "billing",
)
# The admin role also does the work of these roles (it manages the laboratory's setup too).
OPERATIONAL_ROLES = frozenset(role for role in ROLES if role != "admin")
ROLE_LABELS = {
    "admin": "Administrator",
    "supervisor": "Laboratory supervisor",
    "pathologist": "Pathologist",
    "pathologists_assistant": "Pathologists' assistant",
    "histotechnologist": "Histotechnologist",
    "cytotechnologist": "Cytotechnologist",
    "client_services": "Accessioning and client services",
    "billing": "Billing",
}
# codename: label. Each is a permission declared in accounts.User.Meta.permissions, created by a
# migration. Feature work adds a capability where one step needs a named person rather than a
# role (signing out a report, say), with a migration for the permission.
CAPABILITIES = {
    # Patient information (docs/safeguards.md): staff see a patient's identifying details only
    # with this grant; every view is recorded (core.access), the second-factor rule can require a
    # second factor of its holders (core.second_factor) and the laboratory can ask them to
    # confirm it is them before the first reveal in a session (core.reveal_confirmation). No
    # role implies it, the admin role included: the laboratory names who holds it.
    "view_patient_information": "Can view patient information",
    # Emergency access (emergency.access): for a limited time, the patient information on one
    # case for a person who does not hold view_patient_information, with a reason, each use
    # recorded and reviewed by another person. No role implies it, the admin role included.
    "use_emergency_access": "Can use emergency access",
    # Signing out a case releases its report (reports.services.sign_out): the case's pathologist
    # signs only while holding the Pathologist role and this grant. No role implies it.
    "sign_out_cases": "Can sign out cases",
    # Examining activity and signing findings. Revealing a patient's name is a separate grant.
    "review_access_records": "Can review access records",
    "supervise_cytology": "Can supervise cytology",
    "rescreen_gynecologic_cytology": "Can rescreen gynecologic cytology",
    # Authorizing a batch of blocks and slides past their retain-until date for disposal, and
    # cancelling that authorization (archive.disposals). Recording the disposal is bench work.
    "authorize_disposal": "Can authorize disposal",
    # Recording and correcting the results of clinical tests (clinical.results): the laboratory
    # names the people who perform its tests. No role implies it.
    "record_clinical_results": "Can record clinical results",
    # Reviewing a result that someone else recorded (clinical.reviews). No role implies it.
    "review_clinical_results": "Can review clinical results",
}
PATIENT_CAPABILITY = "view_patient_information"
EMERGENCY_CAPABILITY = "use_emergency_access"
SIGN_OUT_CAPABILITY = "sign_out_cases"
REVIEW_ACCESS_CAPABILITY = "review_access_records"
SUPERVISE_CYTOLOGY_CAPABILITY = "supervise_cytology"
RESCREEN_CYTOLOGY_CAPABILITY = "rescreen_gynecologic_cytology"
AUTHORIZE_DISPOSAL_CAPABILITY = "authorize_disposal"
RECORD_RESULTS_CAPABILITY = "record_clinical_results"
REVIEW_RESULTS_CAPABILITY = "review_clinical_results"


def effective_roles(user):
    """Internal work roles, including admin's operational access; no membership changes.

    Superuser status alone grants no application role.
    """
    if not user.is_authenticated or not user.is_active or user.client_id is not None:
        return set()
    return expand_roles(user.groups.values_list("name", flat=True))


def expand_roles(names):
    """The work roles that these role group names give: admin also does the operational roles'
    work."""
    roles = set(names)
    if "admin" in roles:
        roles.update(OPERATIONAL_ROLES)
    return roles


def held_roles(user, *, nowait=False, mode="share"):
    """effective_roles of `user` (an instance the caller read as it stands now), read and held in
    one statement until the transaction ends (jobs.locks.hold_group_names): removing one of these
    roles waits for the transaction, and a role granted after the reading does not count. A
    decision that must hold the roles it rests on decides from this reading alone. `mode` is how
    the memberships are held (jobs.locks.share_lock)."""
    from jobs.locks import hold_group_names

    if not user.is_authenticated or not user.is_active or user.client_id is not None:
        return set()
    return expand_roles(hold_group_names(user.pk, nowait=nowait, mode=mode))


def roles_and_capabilities(user):
    """effective_roles of `user` and the capabilities it holds (directly, while the grant has not
    ended, or through a group), read in one statement: the shell's sidebar shows items for both on
    every page. Each column of the statement holds one kind of name, so a group named like a
    capability grants nothing."""
    from django.contrib.auth.models import Group, Permission
    from django.db.models import CharField, Q, Value

    if not user.is_authenticated or not user.is_active or user.client_id is not None:
        return set(), set()
    blank = Value("", output_field=CharField())
    groups = Group.objects.filter(user=user).values_list("name", blank)
    grants = Permission.objects.filter(
        Q(pk__in=direct_grants(user_id=user.pk).values("permission_id")) | Q(group__user=user),
        content_type__app_label="accounts",
        codename__in=list(CAPABILITIES),
    ).values_list(blank, "codename")
    rows = list(groups.union(grants))
    return (
        expand_roles(name for name, _ in rows if name),
        {codename for _, codename in rows if codename},
    )


def has_role(user, *roles):
    return bool(effective_roles(user).intersection(roles))


def require_role(user, *roles):
    if not has_role(user, *roles):
        raise PermissionDenied("Your role does not permit this action.")


def require_staff(user):
    require_role(user, *ROLES)


def direct_grants(**filters):
    """The grants of a capability (or any permission) given directly to an account that are in
    force: rows of User.user_permissions' table, narrowed by `filters`, without those whose end
    (accounts.models.CapabilityEnd) has passed by the database's clock at the start of the
    transaction (accounts.grant_ends). Every check of whether an account holds a capability
    directly goes through this; pages that list stored grants with their ends read the ends with
    them (the admin account list's prefetch)."""
    from .grant_ends import ended
    from .models import CapabilityEnd, User

    over = CapabilityEnd.objects.filter(
        ended(), user_id=OuterRef("user_id"), permission_id=OuterRef("permission_id")
    )
    return User.user_permissions.through.objects.filter(**filters).exclude(Exists(over))


def has_capability(user, codename):
    """An explicit grant, to the account (while it has not ended) or one of its groups. Superuser
    status is not enough."""
    if codename not in CAPABILITIES:
        raise ValueError(f"Unknown capability {codename!r}.")
    if not user.is_authenticated or not user.is_active or user.client_id is not None:
        return False
    return (
        direct_grants(
            user_id=user.pk,
            permission__codename=codename,
            permission__content_type__app_label="accounts",
        ).exists()
        or user.groups.filter(
            permissions__codename=codename, permissions__content_type__app_label="accounts"
        ).exists()
    )


def require_capability(user, codename):
    if not has_capability(user, codename):
        raise PermissionDenied(f"This needs an explicit permission: {CAPABILITIES[codename]}.")
