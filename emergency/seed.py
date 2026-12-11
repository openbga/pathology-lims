"""Synthetic emergency access for the demonstration.

Setup: when the laboratory has never saved its emergency access settings, demonstration values,
marked as such wherever they are shown: a 60-minute time limit, the Administrator role told, and
four reasons to choose from. Settings the laboratory saved are never changed.

Records: two past uses by the demonstration's billing account (the one demonstration staff account
without "Can view patient information", which the demonstration gives "Can use emergency access"):
one that reached its time limit and awaits review, and one its person ended early that the
demonstration's administrator reviewed. Both are marked as demonstration records, lie entirely in
the past whatever the hour, and are added only to the demonstration's cases, once each. Each is
added in its own savepoint and stands or falls alone.
"""

from datetime import timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

from accounts.models import User

DEMO_SETTINGS = {
    "minutes": 60,
    "notify_roles": ["admin"],
    "reasons": [
        "Reporting a critical or urgent finding",
        "An urgent request from someone treating the patient",
        "An urgent problem identifying a specimen or a patient",
        "Another emergency",
    ],
}

# (case submitter reference, hours ago it started, minutes it lasted when ended early, review)
DEMO_USES = (
    (
        "DEMO-REQ-005",
        26,
        None,
        None,
        "Demonstration record. The on-call clinician phoned about an urgent finding while no one "
        "who can view patient information was in the laboratory.",
    ),
    (
        "DEMO-REQ-003",
        50,
        12,
        (
            "appropriate",
            "Demonstration record. Asked the clinician's office: the call was expected and the "
            "reason held.",
        ),
        "Demonstration record. A container label and the requisition disagreed and the "
        "clinic asked us to check before the courier left.",
    ),
)


def seed_setup(ctx):
    from .services import seed_demonstration_settings

    admin = User.objects.filter(username="demo_admin", is_active=True).first()
    if admin is None:
        return
    try:
        with transaction.atomic():
            seed_demonstration_settings(actor=admin, **DEMO_SETTINGS)
    except DatabaseError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration emergency access settings.")


def seed_records(ctx):
    from cases.models import Case

    from .services import seed_demonstration_use

    person = User.objects.filter(username="demo_billing", is_active=True).first()
    admin = User.objects.filter(username="demo_admin", is_active=True).first()
    if person is None or admin is None:
        return
    references = [row[0] for row in DEMO_USES]
    cases = {
        case.submitter_reference: case
        for case in Case.objects.filter(
            is_demonstration=True, submitter_reference__in=references
        ).order_by("pk")
    }
    now = timezone.now()
    skipped = 0
    for reference, hours, lasted, review, explanation in DEMO_USES:
        case = cases.get(reference)
        if case is None:
            continue
        try:
            with transaction.atomic():
                seed_demonstration_use(
                    person=person,
                    reviewer=admin,
                    case=case,
                    reason=DEMO_SETTINGS["reasons"][0 if lasted is None else 2],
                    explanation=explanation,
                    minutes=DEMO_SETTINGS["minutes"],
                    started_at=now - timedelta(hours=hours),
                    ended_after=None if lasted is None else timedelta(minutes=lasted),
                    review=review,
                )
        except DatabaseError:
            skipped += 1
    if skipped and ctx.stdout:
        ctx.stdout.write(f"Skipped {skipped} demonstration emergency access uses.")
