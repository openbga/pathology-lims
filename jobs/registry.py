"""What the scheduled jobs are, and which code words each kind of notice.

Later work adds its periodic job to JOBS and its notices to NOTICE_TOPICS; the one command
(`manage.py run_scheduled_jobs`) runs them all.
"""

from dataclasses import dataclass

from django.utils.module_loading import import_string


@dataclass(frozen=True)
class Job:
    name: str  # stable key, stored in JobState
    label: str  # what administrators see
    summary: str  # one sentence on what a run does
    path: str  # dotted path of `function(now) -> dict of counts`

    @property
    def function(self):
        return import_string(self.path)


# In run order: jobs that record notices come before the one that sends them.
JOBS = (
    Job(
        "send_notices",
        "Send email notices",
        "Sends email notices that are waiting and retries those that could not be sent.",
        "jobs.outbox.deliver_due",
    ),
    Job(
        "remove_kept_typing",
        "Remove kept typing",
        "Removes what people were typing when a session limit signed them out, 24 hours after "
        "the sign-out.",
        "accounts.kept.remove_expired",
    ),
    Job(
        "draw_rescreens",
        "Draw rescreens",
        "Selects cases for rescreening when a group has waited an hour.",
        "cytology.rescreen.draw_due",
    ),
    # Last, so a slow folder delays no other job of the run. One that hangs holds up later runs
    # too: docs/operations.md says to mount a share with a timeout.
    Job(
        "send_outbound",
        "Send outbound messages",
        "Writes the files of signed reports to the export targets' folders and retries those that "
        "could not be written.",
        "outbound.outbox.deliver_due",
    ),
)
JOBS_BY_NAME = {job.name: job for job in JOBS}

REPORT_READY = "reports.ready"
REPORT_READY_EVENT = "report_ready"

# topic -> dotted path of prepare(notice): outbox.Prepared, None (no longer applies) or
# NotSentReason.MAIL_OFF when this topic must never send on this deployment.
NOTICE_TOPICS = {
    "accounts.security": "accounts.security_notices.prepare_security_notice",
    "emergency.started": "emergency.notices.prepare",
    REPORT_READY: "jobs.report_notices.prepare",
}


# topic -> dotted path of `links(viewer, notices) -> {notice.pk: url}`: the page of the record each
# notice is about, for the notices `viewer` may open that record of. A topic not listed here, or a
# notice left out of the answer, is shown on the Scheduled jobs page without its record or
# recipient.
NOTICE_LINKS = {}


def notice_handler(topic):
    return import_string(NOTICE_TOPICS[topic])


def notice_links(topic):
    path = NOTICE_LINKS.get(topic)
    return import_string(path) if path else None
