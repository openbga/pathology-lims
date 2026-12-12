from stations.selectors import workspace
from stations.services import start_inventory, verify


def target(case, station, source=None):
    source = source or case
    return dict(
        case_id=case.pk,
        station=station,
        kind=source._meta.model_name,
        item_id=source.pk,
    )


def scan_args(user, scope, identifier, confirmed=None):
    page = workspace(user, **scope, confirmed=confirmed)
    return dict(actor=user, token=page.token, identifier=identifier, **scope)


def scan(user, scope, identifier, confirmed=None):
    return verify(**scan_args(user, scope, identifier, confirmed))


def start(user, case):
    page = workspace(user, **target(case, "assembly"))
    return start_inventory(actor=user, case_id=case.pk, token=page.assembly.start_token)
