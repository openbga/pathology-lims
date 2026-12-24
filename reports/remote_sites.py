"""Remote sites: the places away from the laboratory where people review digital images and data
before they sign a report.

The laboratory keeps its own list (catalog.services) and decides which work may be reviewed away
from it. Someone who signs a version chooses the site they reviewed it at, or none when they were
at the laboratory. The version keeps the site, and its document lists the code (reports.content).
The code is all a report prints: the location stays on the list, for those who keep it.
"""

from django.core.exceptions import ValidationError
from django.db.models import Count, Max, Min

from accounts.models import User
from core.signoffs import name_of
from jobs.locks import share_lock

from .models import RemoteSite, ReportVersion

NOT_OFFERED = "This remote site is no longer offered. Choose where you reviewed this report."


def offered():
    """(id, label) of the sites a signer can choose, by code."""
    return [
        (pk, f"{code} · {name}")
        for pk, code, name in RemoteSite.objects.filter(is_active=True).values_list(
            "pk", "code", "name"
        )
    ]


def _refused():
    return ValidationError({"remote_site": NOT_OFFERED})


def chosen(value):
    """The site a signer chose, as posted or by id, checked before their password is: its id, or
    None for the laboratory itself. `hold` checks it again as the version is written."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) < 19:
        value = int(value)
    if type(value) is not int or not RemoteSite.objects.filter(pk=value, is_active=True).exists():
        raise _refused()
    return value


def hold(site_id):
    """The code of a chosen site, held in this transaction so that it is not retired before the
    version commits. None when there is no site."""
    if site_id is None:
        return None
    share_lock(RemoteSite, [site_id])
    code = (
        RemoteSite.objects.filter(pk=site_id, is_active=True).values_list("code", flat=True).first()
    )
    if code is None:
        raise _refused()
    return code


def users(site_ids):
    """Who signed report versions from each site: {site id: [{name, versions, first, last}]}, the
    latest signer first. For those who keep the list. It names no case or version."""
    rows = list(
        ReportVersion.objects.filter(remote_site__in=site_ids)
        .values("remote_site_id", "signed_by_id")
        .annotate(versions=Count("pk"), first=Min("signed_at"), last=Max("signed_at"))
        .order_by("-last", "signed_by_id")
    )
    people = User.objects.in_bulk({row["signed_by_id"] for row in rows})
    found = {pk: [] for pk in site_ids}
    for row in rows:
        found[row["remote_site_id"]].append(
            {
                "name": name_of(people[row["signed_by_id"]]),
                "versions": row["versions"],
                "first": row["first"],
                "last": row["last"],
            }
        )
    return found
