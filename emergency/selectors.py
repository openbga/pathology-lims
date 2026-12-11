"""Reads of emergency access uses for the reviewers' pages and the Administrator's dashboard.

Who reads them: the Administrator role (emergency.services.REVIEW_ROLES), as read for the page.
Every page is drawn in one reading (core.concurrency.one_reading); "in force" is worked out in the
statement that reads the use, against the database's clock at the start of that reading.

For the dashboard (Administrator's dashboard, "Emergency access uses awaiting review"):

- awaiting_review(user): the uses not yet reviewed, in force or ended, that `user` may review
  (none for anyone else), oldest start first;
- awaiting_review_figure(user): (count, oldest start or None) in one aggregate query;
- the list it opens: reverse("emergency:list") + "?status=awaiting", whose rows are exactly
  awaiting_review(user).
"""

from django.db.models import (
    BooleanField,
    Case,
    Count,
    DateTimeField,
    Exists,
    F,
    Min,
    OuterRef,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Least

from core.models import AccessKind, AccessRecord

from . import access
from .models import EmergencyReview, EmergencyUse, EmergencyUseEnd


class Status:
    IN_FORCE = "in_force"
    AWAITING = "awaiting"
    REVIEWED = "reviewed"


# The list's filter: "Awaiting review" is every use not yet reviewed, in force ones included.
STATUS_CHOICES = [
    ("", "Any status"),
    (Status.IN_FORCE, "In force"),
    (Status.AWAITING, "Awaiting review"),
    (Status.REVIEWED, "Reviewed"),
]


def may_read(user):
    from .services import may_review

    return may_review(user)


def uses():
    """Every use, newest first, with what its pages show worked out in the same statement:
    `in_force` (within its time, not ended early, its account still able to use emergency access),
    `ended_at` (its time limit, or when it was ended early), `ended_early`, `authority_lost` (its
    account can no longer use emergency access, so it gives nothing though no end is recorded yet),
    `reviewed`, and of its case only the number and demonstration mark (`case_number`,
    `case_is_demonstration`): no other column of the case is read."""
    early = EmergencyUseEnd.objects.filter(use=OuterRef("pk")).values("ended_at")[:1]
    within = access.in_force()
    return (
        EmergencyUse.objects.select_related("review", "end")
        .annotate(
            case_number=F("case__number"),
            case_is_demonstration=F("case__is_demonstration"),
            in_force=Case(
                When(within & access.eligible(), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            ),
            authority_lost=Case(
                When(within & ~access.eligible(), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            ),
            ended_early=access.ended_early(),
            ended_at=Least("ends_at", Coalesce(Subquery(early), "ends_at")),
            reviewed=Exists(EmergencyReview.objects.filter(use=OuterRef("pk"))),
        )
        .order_by("-pk")
    )


def filtered(rows, status):
    if status == Status.IN_FORCE:
        return rows.filter(access.in_force() & access.eligible())
    if status == Status.AWAITING:
        return rows.exclude(Exists(EmergencyReview.objects.filter(use=OuterRef("pk"))))
    if status == Status.REVIEWED:
        return rows.filter(Exists(EmergencyReview.objects.filter(use=OuterRef("pk"))))
    return rows


def awaiting_review(user):
    """The uses not yet reviewed (in force or ended) that `user` may review, oldest start first;
    none for an account that may not review."""
    if not may_read(user):
        return EmergencyUse.objects.none()
    return filtered(EmergencyUse.objects.all(), Status.AWAITING).order_by("started_at", "pk")


def awaiting_review_figure(user):
    """(how many uses await review, the oldest one's start or None) for `user`, in one query."""
    figures = awaiting_review(user).aggregate(
        count=Count("pk"), oldest=Min("started_at", output_field=DateTimeField())
    )
    return figures["count"], figures["oldest"]


def status_label(use):
    """What the list and the use's page say of a use read through `uses()`."""
    if use.reviewed:
        return f"Reviewed: {use.review.get_outcome_display()}"
    return "In force" if use.in_force else "Awaiting review"


REVEALED_WHAT = {
    "patients.patient": "The patient's name or age at collection",
    "cases.part": "A container label",
    "attachments.attachment": "A requisition file",
}


def reveals(use):
    """[(time, what)] of the reads recorded under `use` (access records marked with it, of the
    person who used it), oldest first, described by kind, never by what was shown."""
    rows = AccessRecord.objects.filter(emergency_use_id=use.pk, account_id=use.user_id).order_by(
        "occurred_at", "pk"
    )
    kinds = dict(AccessKind.choices)
    return [
        (
            row.occurred_at,
            kinds.get(row.kind, row.kind),
            REVEALED_WHAT.get(row.object_type, "A record of the case"),
        )
        for row in rows
    ]
