"""Whether the ordering practice opened a signed report in the portal.

Each signature records, in its own transaction, whether a portal account of the ordering
organization could open the version then through the order, and the time it waits from
(ReportFollowUp, `record`). The rest is worked out when read, so the staff list, the version's
Report delivery page and the dashboard figure cannot disagree:

- A version is followed when an account could open it at signing, or when it amends a version still
  listed at that moment. That amendment waits from the same time as the version it replaces. Every
  other version waits from its own signing.
- It is opened once an account of the ordering organization opens the case page that shows it or
  downloads it. The access records say which organization the account read for
  (AccessRecord.client_at_read_id), so moving or deactivating the account later changes nothing.
- It leaves the list when it is opened, an amendment replaces it, or a print or fax delivery to the
  ordering organization is recorded: to the whole organization or to the order's own site.

Nothing here reads the patient, the report's text or which account opened it.
"""

from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Cast

from cases.days import day_start, delay_cutoff, laboratory_date
from clients.portal import readers
from core.models import AccessCapacity, AccessKind, AccessRecord

from .delivery_selectors import delivery_versions, signed_portal_copies
from .models import ManualDelivery, ReportFollowUp, ReportVersion

CLIENT = "report__case__client_id"
SITE = "report__case__site_id"


def portal_openings():
    """The portal reads that open the ReportVersion of an outer query: its case page or a download,
    by any account."""
    return AccessRecord.objects.filter(
        capacity=AccessCapacity.CLIENT,
        kind__in=(AccessKind.RECORD, AccessKind.FILE),
        object_type=ReportVersion._meta.label_lower,
        object_id=Cast(OuterRef("pk"), TextField()),
        occurred_at__gt=OuterRef("signed_at"),
    )


def _openings():
    """Those an account of the ordering organization made, at any of its sites."""
    return portal_openings().filter(client_at_read_id=OuterRef(CLIENT))


def _delivered():
    """A current delivery to the ordering organization. An order without a site has no site to
    match, so only a copy to the whole organization counts."""
    return Exists(
        ManualDelivery.objects.filter(
            Q(destination__site__isnull=True) | Q(destination__site_id=OuterRef(SITE)),
            destination__version_id=OuterRef("pk"),
            destination__client_id=OuterRef(CLIENT),
            replacement__isnull=True,
            voided=False,
        )
    )


def _through_order():
    return Exists(readers(CLIENT, SITE))


def _through_copy():
    """A Portal copy to another site of the ordering organization gives access too."""
    copies = signed_portal_copies().filter(version_id=OuterRef("pk"), client_id=OuterRef(CLIENT))
    return Exists(copies.filter(Exists(readers("client_id", "site_id"))))


def _waiting(versions):
    """Those followed and neither opened nor delivered, replaced or not."""
    return versions.filter(
        ~Exists(_openings()),
        ~_delivered(),
        follow_up__waits_from__isnull=False,
        report__case__cancelled_at__isnull=True,
    )


def record(version):
    """Record what the signature of `version` found, in its transaction. The case is locked, so no
    delivery of the version it replaces is recorded meanwhile."""
    same = ReportVersion.objects.filter(pk=version.pk)
    could_open = same.filter(_through_order()).exists()
    waits_from = None
    if version.replaces_id is not None:
        replaced = _waiting(ReportVersion.objects.filter(pk=version.replaces_id))
        waits_from = replaced.values_list("follow_up__waits_from", flat=True).first()
    if waits_from is None and could_open:
        waits_from = version.signed_at
    ReportFollowUp.objects.create(version=version, could_open=could_open, waits_from=waits_from)


def unopened_versions(user):
    """The versions the ordering practice has not opened, in the cases `user` can read."""
    return _waiting(delivery_versions(user)).filter(replaced_by__isnull=True)


def with_access(versions):
    """`versions` with `can_open`: whether an account of the ordering organization can open each
    now, through the order or a Portal copy."""
    return versions.annotate(can_open=Q(_through_order()) | Q(_through_copy()))


def waiting_cutoff(now, lab):
    """Only versions that wait from before this moment are late: the start of the last day of the
    limit, in the laboratory's time zone. None while no limit is set."""
    days = getattr(lab, "unopened_report_limit_days", None)
    return day_start(delay_cutoff(laboratory_date(now), days)) if days is not None else None


@dataclass(frozen=True)
class Opening:
    """When the ordering organization first opened a version, and whether an account can open it."""

    first_opened_at: datetime | None
    can_open: bool


def opening_of(version_id):
    """The Opening of a version the caller has decided the reader may see, or None for one signed
    before openings were recorded."""
    first = _openings().order_by("occurred_at").values("occurred_at")[:1]
    version = ReportVersion.objects.filter(pk=version_id, follow_up__isnull=False)
    row = with_access(version).values("can_open", first_opened_at=Subquery(first)).first()
    return Opening(**row) if row is not None else None
