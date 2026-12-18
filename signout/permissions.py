"""Who assigns cases to pathologists and who works from the lists. Views and services both check
these; the services check again on the account as they hold it (signout.services).

- Laboratory supervisors and pathologists' assistants assign a case to a pathologist and reassign
  it (ASSIGN_ROLES; an administrator holds these roles).
- A pathologist takes a case: a case nobody has, or, with a reason, a case assigned to a colleague
  (TAKE_ROLE).
- Cases are assigned to pathologists: accounts that hold the Pathologist role themselves. The
  Administrator role does the work of the operational roles, so an administrator may assign and
  reassign; it does not make an administrator one of the pathologists cases are given to. An
  administrator who reviews cases holds the Pathologist role as well.
- The worklist and the unassigned list are read by those who assign and those who take
  (LIST_ROLES). A pathologist's worklist is their own; those who assign may read anyone's.
- Every staff role reads a case's review page, as it reads the case.
"""

from accounts.roles import SIGN_OUT_CAPABILITY, has_role, require_role

ASSIGN_ROLES = ("supervisor", "pathologists_assistant")
TAKE_ROLE = "pathologist"
LIST_ROLES = (*ASSIGN_ROLES, TAKE_ROLE)


def can_assign(user):
    return has_role(user, *ASSIGN_ROLES)


def require_assigner(user):
    require_role(user, *ASSIGN_ROLES)


def can_use_lists(user):
    return has_role(user, *LIST_ROLES)


def require_list_reader(user):
    require_role(user, *LIST_ROLES)


def is_pathologist(role_names):
    """Whether these role group names (as the account holds them, not expanded by the
    Administrator role) make the account one of the pathologists cases are assigned to."""
    return TAKE_ROLE in set(role_names)


def own_roles(user):
    """The role groups `user` belongs to, by name, not expanded by the Administrator role."""
    if not user.is_authenticated or not user.is_active or user.client_id is not None:
        return set()
    return set(user.groups.values_list("name", flat=True))


def can_take(user):
    return is_pathologist(own_roles(user))


# Who reads a case's diagnosis drafts before sign-out: those who work from the lists. Other staff
# roles see that a draft exists, not what it says.
DRAFT_READERS = LIST_ROLES
GYNECOLOGY_UNAVAILABLE = (
    "Ordinary diagnosis and sign-out are unavailable for this case. "
    "Use Gynecologic screening to review work and open the dedicated report workflow."
)


def can_read_drafts(roles):
    """From the roles of one reading (accounts.roles.roles_and_capabilities)."""
    return bool(set(roles).intersection(DRAFT_READERS))


def may_diagnose(facts, capabilities):
    """The assigned pathologist's access to diagnosis on this case's route."""
    return not facts.gynecology_workflow and (
        not facts.cytology_workflow or SIGN_OUT_CAPABILITY in capabilities
    )
