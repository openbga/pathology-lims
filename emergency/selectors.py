"""Reads of emergency access uses for the reviewers' pages and the Administrator's dashboard.

Who reads them: the Administrator role (emergency.services.REVIEW_ROLES), as read for the page.
Every page is drawn in one reading (core.concurrency.one_reading); "in force" is worked out in the
statement that reads the use, against the database's clock at the start of that reading.

For the dashboard (Administrator's dashboard, "Emergency access uses awaiting review"):

- awaiting_review(user): the uses not yet reviewed, in force or ended, that `user` may review:
  someone else's (another administrator reviews one's own), none for an account that may not
  review; oldest start first;
- awaiting_review_totals(user, roles): their count, oldest start and demonstration count in one
  aggregate query; `roles`, the reader's effective roles as the page already read them, spares
  reading them again (awaiting_review_figure(user): (count, oldest start or None));
- the list it opens: reverse("emergency:list") + "?status=awaiting&used_by=others", whose rows
  are exactly awaiting_review(user).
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
    Q,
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

# The list's second filter, by who used it: "Someone else" leaves out the reader's own uses, which
# another administrator reviews.
OTHERS = "others"
USED_BY_CHOICES = [("", "Anyone"), (OTHERS, "Someone else")]


def may_read(user):
    from .services import may_review

    return may_review(user)


def uses(*, at=None):
    """Every use, newest first, with what its pages show worked out in the same statement:
    `in_force` (within its time, not ended early, its account still able to use emergency access),
    `ended_at` (its time limit, or when it was ended early), `ended_early`, `authority_lost` (its
    account can no longer use emergency access, so it gives nothing though no end is recorded yet),
    `reviewed`, and of its case only the number and demonstration mark (`case_number`,
    `case_is_demonstration`): no other column of the case is read. For a signing decision
    `at` is the database time after the locks. Account grants keep their normal date rules."""
    early = EmergencyUseEnd.objects.filter(use=OuterRef("pk")).values("ended_at")[:1]
    within = access.in_force(at=at)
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


def used_by(rows, used_by, reader):
    """`rows` without `reader`'s own uses when `used_by` is OTHERS; otherwise `rows`."""
    return rows.exclude(user_id=reader.pk) if used_by == OTHERS else rows


def filtered(rows, status):
    if status == Status.IN_FORCE:
        return rows.filter(access.in_force() & access.eligible())
    if status == Status.AWAITING:
        return rows.exclude(Exists(EmergencyReview.objects.filter(use=OuterRef("pk"))))
    if status == Status.REVIEWED:
        return rows.filter(Exists(EmergencyReview.objects.filter(use=OuterRef("pk"))))
    return rows


def awaiting_review(user, roles=None):
    """The uses not yet reviewed (in force or ended) that `user` may review, oldest start first:
    someone else's, as the list shows them with Status Awaiting review and Used by Someone else;
    none for an account that may not review. `roles`: `user`'s effective roles when already read
    (accounts.roles.effective_roles, as the dashboard reads them); otherwise they are read here."""
    if roles is None:
        permitted = may_read(user)
    else:
        from .services import REVIEW_ROLES

        permitted = bool(set(roles).intersection(REVIEW_ROLES))
    if not permitted:
        return EmergencyUse.objects.none()
    rows = used_by(filtered(EmergencyUse.objects.all(), Status.AWAITING), OTHERS, user)
    return rows.order_by("started_at", "pk")


def awaiting_review_totals(user, roles=None):
    """{"count", "oldest" (a start, or None), "demonstration"} of awaiting_review(user, roles), in
    one aggregate query: the Administrator's dashboard figure, its demonstration records counted as
    the list marks them (the use's own mark)."""
    return awaiting_review(user, roles).aggregate(
        count=Count("pk"),
        oldest=Min("started_at", output_field=DateTimeField()),
        demonstration=Count("pk", filter=Q(is_demonstration=True)),
    )


def awaiting_review_figure(user):
    """(how many uses await review, the oldest one's start or None) for `user`, in one query."""
    totals = awaiting_review_totals(user)
    return totals["count"], totals["oldest"]


def status_label(use):
    """What the list and the use's page say of a use read through `uses()`."""
    if use.reviewed:
        return f"Reviewed: {use.review.get_outcome_display()}"
    return "In force" if use.in_force else "Awaiting review"


def shown_to_reviewer(use, at=None):
    """What a use's page shows its reviewer: (the ids of the reads it lists, as reveals() lists
    them, in id order; whether and how the use had ended), at `at` (default: this reading's clock,
    as uses() reads it). The end is its recorded end ("person-<id>" or "authority-<id>"), "limit"
    (its time limit reached), "authority" (its account can no longer use emergency access, no end
    recorded yet) or "in-force". Ids and states only, never what was read. The review form carries
    it signed for its reviewer (services.review_evidence) and the review compares it under the
    use's lock (services.record_review)."""
    reads = list(
        AccessRecord.objects.filter(emergency_use_id=use.pk, account_id=use.user_id)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    end = EmergencyUseEnd.objects.filter(use_id=use.pk).values_list("cause", "pk").first()
    if end is not None:
        return reads, f"{end[0]}-{end[1]}"
    within, able = (
        EmergencyUse.objects.filter(pk=use.pk)
        .annotate(
            within=Case(
                When(access.in_force(at), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            ),
            able=Case(
                When(access.eligible(), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            ),
        )
        .values_list("within", "able")
        .get()
    )
    return reads, "limit" if not within else "in-force" if able else "authority"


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
