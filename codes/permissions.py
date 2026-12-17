"""Who keeps the laboratory's code systems. Views and services both check these. Every staff role
reads them. Coding part sites and diagnoses with their concepts is codes.coding."""

from accounts.roles import has_role, require_role

# Staff who add, correct and retire code systems and load their concepts (the admin role does this
# work too), as for the reference lists (catalog.permissions).
KEEPER_ROLES = ("supervisor",)


def can_keep_codes(user):
    return has_role(user, *KEEPER_ROLES)


def require_code_keeper(user):
    require_role(user, *KEEPER_ROLES)


# Staff who code a specimen part's site (codes.coding): those who accession cases and the
# pathologists. The admin role does this work too.
SITE_CODER_ROLES = ("supervisor", "client_services", "pathologist")


def can_code_sites(user):
    return has_role(user, *SITE_CODER_ROLES)


def require_site_coder(user):
    require_role(user, *SITE_CODER_ROLES)


# A diagnosis draft is coded by the case's pathologist, who writes it (signout.diagnosis): an
# account that holds the Pathologist role itself. Codes chosen for a diagnosis are read by those
# who read the drafts (signout.permissions.DRAFT_READERS): a code's text says what the draft says.
