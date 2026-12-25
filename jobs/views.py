"""The Scheduled jobs page (administrators only).

The overview reads jobs.selectors: each job's last run and the email notices that need attention.
A notice names its record, and whom it was for, only when the reader may open the record
(selectors.notices_needing_attention)."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from accounts.roles import require_role

from . import selectors
from .models import JobOutcome, NoticeStatus
from .outbox import mail_enabled
from .registry import REPORT_READY_EVENT

TITLE = "Scheduled jobs"

# What a notice was about, by event code (the events of accounts.security_notices). Feature work
# adds the events of its own notice topics.
EVENT_LABELS = {
    "password_marked_compromised": "Password marked as compromised",
    "authenticator_removed": "Authenticator removed",
    "authenticator_added": "Authenticator added",
    "recovery_codes_replaced": "New recovery codes",
    REPORT_READY_EVENT: "Report ready",
}

# A job's last-run counts in words: key -> (one, many). Keys not listed are left out.
COUNT_WORDS = {
    "draws": ("rescreening group drawn", "rescreening groups drawn"),
    "notices": ("notice recorded", "notices recorded"),
    "sent": ("notice sent", "notices sent"),
    "retrying": ("notice to retry", "notices to retry"),
    "failed": ("notice failed", "notices failed"),
    "not_sent": ("notice not sent", "notices not sent"),
    "messages_sent": ("message sent", "messages sent"),
    "messages_retrying": ("message to retry", "messages to retry"),
    "messages_failed": ("message failed", "messages failed"),
    "messages_not_sent": ("message not sent", "messages not sent"),
    "kept_removed": ("kept copy of typing removed", "kept copies of typing removed"),
    "busy": ("left for the next run", "left for the next run"),
    "left_for_next_run": (
        "notice left for the next run (the mail server failed three times in a row)",
        "notices left for the next run (the mail server failed three times in a row)",
    ),
}

OUTCOMES = {
    JobOutcome.SUCCEEDED: ("Succeeded", "success"),
    JobOutcome.FAILED: ("Failed", "danger"),
    JobOutcome.RUNNING: ("Running", "progress"),
}


def require_admin(user):
    require_role(user, "admin")


def counts_text(counts):
    """'3 notices sent, 1 notice to retry', or 'Nothing to do'."""
    parts = []
    for key, (one, many) in COUNT_WORDS.items():
        value = int((counts or {}).get(key) or 0)
        if value:
            parts.append(f"{value} {one if value == 1 else many}")
    return ", ".join(parts) or "Nothing to do"


def _job(row):
    state = row.state
    outcome = OUTCOMES.get(state.last_outcome) if state and not row.never_run else None
    return {
        "label": row.job.label,
        "summary": row.job.summary,
        "started_at": None if row.never_run else state.last_started_at,
        "outcome": outcome[0] if outcome else "",
        "tone": outcome[1] if outcome else "",
        "error": state.last_error if row.failed else "",
        "failures": state.consecutive_failures if row.failed else 0,
        "did": counts_text(state.last_counts)
        if state and state.last_outcome == JobOutcome.SUCCEEDED
        else "",
    }


def recipient_label(user):
    """Who a notice was for: the full name, else the username, never anything that holds an
    email address (an account can use its address as its username, or type it as its name):
    then "Account" and its number."""
    for label in (user.get_full_name(), user.username):
        if label and "@" not in label:
            return label
    return f"Account {user.pk}"


def _notice(notice):
    from accounts.security_notices import TOPIC as ACCOUNT_TOPIC

    url = getattr(notice, "url", None)  # set by notices_needing_attention
    named = url is not None
    recipient = notice.recipient
    return {
        "created_at": notice.created_at,
        "url": url,
        # A notice to a person about their own sign-in factors (accounts.security_notices): about
        # no record, and the page does not say whose account it was.
        "account": notice.topic == ACCOUNT_TOPIC,
        "reference": notice.reference if named else "",
        "recipient": recipient_label(recipient) if named else "",
        "events": ", ".join(EVENT_LABELS.get(code, "Other") for code in notice.events),
        "failed": notice.status == NoticeStatus.FAILED,
        "attempts": notice.attempts,
        "last_error": notice.last_error,
        "next_attempt_at": notice.next_attempt_at
        if notice.status == NoticeStatus.WAITING
        else None,
    }


@login_required
def overview(request):
    require_admin(request.user)
    rows = selectors.job_rows()
    status, latest = selectors.scheduler_status(rows)
    return render(
        request,
        "jobs/overview.html",
        {
            "page_title": TITLE,
            "scheduler": status,
            "latest_start": latest,
            "jobs": [_job(row) for row in rows],
            "counts": selectors.notice_counts(),
            "notices": [_notice(n) for n in selectors.notices_needing_attention(request.user)],
            "mail_enabled": mail_enabled(),
        },
    )
