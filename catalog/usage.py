"""Whether a case type's prefix is on a case already: asked before the prefix changes.

The catalog does not know the apps that use its case types. An app that numbers cases from a case
type's prefix registers a check here from its AppConfig.ready():

    register_prefix_use(lambda case_type_id: Case.objects.filter(case_type_id=...).exists())

catalog.services.update_case_type asks every check while it holds the case type's row FOR UPDATE.
A service that issues a case number from a case type holds that row at least FOR SHARE while it
does, so a prefix change waits for it and then sees the case, and a case number waits for a prefix
change and then reads the new prefix.
"""

_PREFIX_USES = []


def register_prefix_use(check):
    """Add `check(case_type_id) -> bool`: true when a record numbered from that case type's prefix
    exists."""
    if check not in _PREFIX_USES:
        _PREFIX_USES.append(check)


def prefix_in_use(case_type_id):
    return any(check(case_type_id) for check in _PREFIX_USES)
