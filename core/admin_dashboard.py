"""The Administrator's figures on the dashboards (core.dashboards; docs/roadmap.md, "Administrator's
dashboard"): what needs an administrator's attention, on the admin role's page alone.

None of them is a count of a list's rows, so each gives `values` and counts exactly what the page
it opens judges, through that page's own rule, in one query:

- scheduled jobs: jobs.selectors job_rows and scheduler_status, as the Scheduled jobs page;
- email notices: jobs.selectors.needs_attention, the condition the same page lists by (it lists at
  most ATTENTION_LIMIT; the figure counts them all);
- accounts without a required second factor: core.second_factor.counts, as Security settings;
- certificates to renew: core.due.due_state on each certificate's valid-until date, on the
  laboratory's date (cases.days);
- emergency access uses awaiting review: emergency.selectors.awaiting_review_totals, the uses the
  Emergency access list shows with Status "Awaiting review" and Used by "Someone else", for those
  who may review them (none for anyone else): an administrator's own uses are another's work.

Counts only: no notice's recipient, account or certificate is named.
"""

from core.dashboards import AT_RISK, WORK, Figure, register

ROLES = ("admin",)
# The due rule's window for a certificate to renew (core.due.due_state, soon_days).
RENEW_WITHIN_DAYS = 30
TO_RENEW = ("overdue", "soon")


def _jobs(reading):
    """Jobs whose last run failed, and the scheduler once when it is stale or has never run."""
    from jobs.selectors import job_rows, scheduler_status

    rows = job_rows()
    status, _latest = scheduler_status(rows, now=reading.now)
    return {"count": sum(row.failed for row in rows) + (status in ("never", "stale"))}


def _notices(reading):
    from jobs.models import Notice
    from jobs.selectors import needs_attention

    return {"count": Notice.objects.filter(needs_attention()).count()}


def _second_factor(reading):
    from core.second_factor import counts

    _covered, missing = counts()
    return {"count": missing}


def _certificates(reading):
    """Certificates whose valid-until date is overdue or due within RENEW_WITHIN_DAYS on the
    laboratory's date. One query for the dates; the due rule decides each."""
    from cases.days import laboratory_date
    from core.due import due_state

    from .models import LabCertificate

    today = laboratory_date(reading.now)
    dates = LabCertificate.objects.filter(valid_until__isnull=False).values_list(
        "valid_until", flat=True
    )
    count = sum(
        due_state(due, today=today, soon_days=RENEW_WITHIN_DAYS, now=reading.now)[0] in TO_RENEW
        for due in dates
    )
    return {"count": count}


def _lab_set_up(reading):
    return reading.lab is not None


def _emergency(reading):
    """The uses of emergency access not yet reviewed that the reader may review (someone else's),
    and the oldest one's start: what the Emergency access list shows filtered to Awaiting review
    and used by someone else, with its demonstration records as the list marks them."""
    from emergency.selectors import awaiting_review_totals

    # The roles the page read in this reading decide who may review: one query, the aggregate.
    return awaiting_review_totals(reading.reader, reading.roles)


def register_figures():
    from jobs.selectors import ATTENTION_LIMIT, STALE_AFTER

    stale_minutes = int(STALE_AFTER.total_seconds() // 60)
    register(
        Figure(
            key="jobs_needing_attention",
            label="Scheduled jobs needing attention",
            roles=ROLES,
            section=AT_RISK,
            area="jobs",
            icon="clock-history",
            unit="job",
            definition="Scheduled jobs whose last run failed, and one more when no scheduled job "
            f"has started in the last {stale_minutes} minutes or none has ever run, as the "
            "Scheduled jobs page shows them.",
            rows=None,
            values=_jobs,
            url="jobs:overview",
            tone="warning",
        )
    )
    register(
        Figure(
            key="notices_needing_attention",
            label="Email notices needing attention",
            roles=ROLES,
            section=AT_RISK,
            area="jobs",
            icon="envelope",
            unit="notice",
            definition="Email notices that failed, and those waiting to be sent again after an "
            "attempt that did not succeed. The Scheduled jobs page lists the newest "
            f"{ATTENTION_LIMIT}.",
            rows=None,
            values=_notices,
            url="jobs:overview",
            fragment="notices-heading",
            tone="warning",
        )
    )
    register(
        Figure(
            key="accounts_without_second_factor",
            label="Accounts without a required second factor",
            roles=ROLES,
            section=AT_RISK,
            area="security",
            icon="shield-lock",
            unit="account",
            definition="Active accounts the laboratory's second sign-in factor rule covers that "
            "have no authenticator app yet. Each sets one up at its next sign-in.",
            rows=None,
            values=_second_factor,
            url="security-settings",
            fragment="second-factor-heading",
            tone="warning",
        )
    )
    register(
        Figure(
            key="certificates_to_renew",
            label="Laboratory certificates to renew",
            roles=ROLES,
            section=AT_RISK,
            area="laboratory",
            icon="calendar3",
            unit="certificate",
            definition="Certificates on the laboratory profile whose valid-until date has passed "
            f"or falls within the next {RENEW_WITHIN_DAYS} days, by the laboratory's date. A "
            "certificate without a valid-until date is not counted.",
            rows=None,
            values=_certificates,
            url="lab-profile",
            fragment="certificates-heading",
            shown=_lab_set_up,
            absent="Shown once the laboratory is set up.",
            tone="warning",
        )
    )
    register(
        Figure(
            key="emergency_uses_awaiting_review",
            label="Emergency access uses awaiting review",
            roles=ROLES,
            section=WORK,
            area="emergency",
            icon="shield-lock",
            unit="use",
            definition="Uses of emergency access by someone else not yet reviewed, in force or "
            "ended, as the Emergency access list shows them with Status Awaiting review and Used "
            "by Someone else; counted for those who may review them. Your own uses are reviewed "
            "by another administrator and do not count here. The oldest is by when the use "
            "started.",
            rows=None,
            values=_emergency,
            url="emergency:list",
            params={"status": "awaiting", "used_by": "others"},
            oldest_word="started",
            tone="warning",
        )
    )
