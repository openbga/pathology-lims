"""Reads for the Scheduled jobs page (administrators): each job's last run and the email notices
that need attention. A notice names its record, and whom it was for, only to a reader the topic's
link function (jobs.registry.NOTICE_LINKS) gives the record's page to."""

from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .models import JobOutcome, JobState, Notice, NoticeStatus
from .registry import JOBS, notice_links

# A run every few minutes is expected; past this, the page warns that the jobs are not running.
STALE_AFTER = timedelta(minutes=30)
# How far back the page counts sent and unsent notices.
RECENT = timedelta(days=7)
# Most notices the attention table lists.
ATTENTION_LIMIT = 25


@dataclass
class JobRow:
    job: object  # jobs.registry.Job
    state: JobState | None

    @property
    def never_run(self):
        return self.state is None or self.state.last_started_at is None

    @property
    def failed(self):
        return self.state is not None and self.state.last_outcome == JobOutcome.FAILED


def job_rows():
    states = {state.name: state for state in JobState.objects.all()}
    return [JobRow(job, states.get(job.name)) for job in JOBS]


def scheduler_status(rows, now=None):
    """The scheduler's state and the latest start time: "never" when no job has started,
    "stale" when the latest start is older than STALE_AFTER, else "running"."""
    now = now or timezone.now()
    starts = [row.state.last_started_at for row in rows if not row.never_run]
    if not starts:
        return "never", None
    latest = max(starts)
    return ("stale" if now - latest > STALE_AFTER else "running"), latest


def notice_counts(now=None):
    """Waiting and failed notices (all), and sent and not sent in the last RECENT."""
    now = now or timezone.now()
    since = now - RECENT
    return Notice.objects.aggregate(
        waiting=Count("pk", filter=Q(status=NoticeStatus.WAITING)),
        retrying=Count("pk", filter=Q(status=NoticeStatus.WAITING, attempts__gt=0)),
        failed=Count("pk", filter=Q(status=NoticeStatus.FAILED)),
        sent=Count("pk", filter=Q(status=NoticeStatus.SENT, created_at__gte=since)),
        not_sent=Count("pk", filter=Q(status=NoticeStatus.NOT_SENT, created_at__gte=since)),
    )


def needs_attention():
    """The condition on a notice that needs attention: it failed, or it waits to be retried after
    an attempt. The one rule behind the page's list and the Administrator's dashboard figure
    (core.admin_dashboard), which counts them all."""
    return Q(status=NoticeStatus.FAILED) | Q(status=NoticeStatus.WAITING, attempts__gt=0)


def notices_needing_attention(viewer):
    """Failed notices and those waiting to be retried (needs_attention), newest first, at most
    ATTENTION_LIMIT. Each gets `.url`: the page of the record it is about when the topic's link
    function (jobs.registry.NOTICE_LINKS) gives it for `viewer`, else None, so the page names a
    record, and whom the notice was for, only to someone who may open that record."""
    notices = list(
        Notice.objects.filter(needs_attention())
        .select_related("recipient")
        .order_by("-created_at", "-pk")[:ATTENTION_LIMIT]
    )
    by_topic = {}
    for notice in notices:
        by_topic.setdefault(notice.topic, []).append(notice)
    urls = {}
    for topic, group in by_topic.items():
        links = notice_links(topic)
        if links is not None:
            urls.update(links(viewer, group))
    for notice in notices:
        notice.url = urls.get(notice.pk)
    return notices
