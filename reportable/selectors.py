"""Reads of the lists of reportable tumors and of the queue. An entry shows a case number, a report
version's number and the rules that matched, never the patient or the report (reports.selectors)."""

from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from cases.selectors import readable_cases
from core.dashboards import laboratory_time, waited
from core.models import AuditEvent

from .models import QueuedReport, ReportableList, ReportableRule, RuleKind, Status
from .permissions import require_list_keeper, require_worker

TONES = {
    Status.WAITING: "warning",
    Status.REPORTED: "success",
    Status.NOT_REPORTABLE: "neutral",
    Status.REPLACED: "neutral",
}
STATUSES = {
    "": ("To report", Q(status=Status.WAITING)),
    "reported": ("Reported", Q(status=Status.REPORTED)),
    "not_reportable": ("Not reportable", Q(status=Status.NOT_REPORTABLE)),
    "replaced": ("Replaced by a later report", Q(status=Status.REPLACED)),
    "all": ("All statuses", Q()),
}
QUEUED_ACTIONS = {
    "reportable_case.queued": "Queued when the report was signed",
    "reportable_case.replaced": "Replaced by a later report",
    "reportable_case.reported": "Reported",
    "reportable_case.not_reportable": "Not reportable",
    "reportable_case.returned": "Returned to the queue",
}
LIST_ACTIONS = {
    "reportable_list.created": "List added",
    "reportable_list.updated": "List changed",
    "reportable_list.rules_added": "Rules added",
    "reportable_list.rule_retired": "Rule retired",
}
LIST_FIELDS = {"registry": "Registry", "source": "Source of the list", "is_active": "Active"}


def _count(rows):
    """How many of `rows` belong to each list, counted on their own: a join of a long list's rules
    with a long queue would multiply them."""
    counted = rows.filter(list=OuterRef("pk")).order_by().values("list").annotate(n=Count("pk"))
    return Coalesce(Subquery(counted.values("n"), output_field=IntegerField()), 0)


def lists(user):
    """Every list, with `rules_active` and `waiting` (its cases still to report)."""
    require_list_keeper(user)
    return ReportableList.objects.annotate(
        rules_active=_count(ReportableRule.objects.filter(is_active=True)),
        waiting=_count(QueuedReport.objects.filter(status=Status.WAITING)),
    )


def rules_of(user, found):
    require_list_keeper(user)
    return ReportableRule.objects.filter(list=found).select_related("system")


def queue_of(user):
    """The queue's entries of the cases the reader may open. The version's content stays unread."""
    require_worker(user)
    return (
        QueuedReport.objects.filter(case__in=readable_cases(user))
        .select_related("list", "case", "version", "decided_by")
        .only(
            "list__registry",
            "list__source",
            "case__number",
            "case__is_demonstration",
            "case__patient_id",
            "version__number",
            "version__kind",
            "version__signed_at",
            "decided_by__username",
            "decided_by__first_name",
            "decided_by__last_name",
            *(field.name for field in QueuedReport._meta.concrete_fields if not field.is_relation),
        )
        .prefetch_related("rules__system")
    )


def rule_label(rule):
    if rule.kind == RuleKind.TEXT:
        return f"Text “{rule.value}”"
    start = "Codes that start with" if rule.kind == RuleKind.PREFIX else "Code"
    return f"{start} {rule.value} ({rule.system.name})"


def with_labels(rows):
    """Each entry with its `tone`, what matched (`matched`), when its report was signed (`signed`),
    the time it waits from (`since`: an earlier signing, where this report took the place of one
    still waiting) and, while it waits, how long that is (`waited`)."""
    now = timezone.now()
    rows = list(rows)
    for entry in rows:
        entry.tone = TONES[entry.status]
        entry.matched = [rule_label(rule) for rule in entry.rules.all()]
        entry.since = laboratory_time(entry.waiting_since)
        entry.signed = laboratory_time(entry.version.signed_at)
        entry.waited = waited(entry.waiting_since, now) if entry.status == Status.WAITING else ""
    return rows


def related(user, entry):
    """The other entries of the same case, newest first: earlier and later reports, and other
    registries."""
    return with_labels(
        queue_of(user).filter(case_id=entry.case_id).exclude(pk=entry.pk).order_by("-pk")
    )


def _events(obj):
    return (
        AuditEvent.objects.filter(object_type=obj._meta.label_lower, object_id=str(obj.pk))
        .select_related("actor")
        .order_by("occurred_at", "id")
    )


def entry_history(entry):
    history = []
    for event in _events(entry):
        after = event.after or {}
        detail = ""
        if event.action == "reportable_case.reported":
            detail = f"On {after['reported_on']}: {after['method']}"
        elif event.action == "reportable_case.replaced":
            detail = f"By {after['replaced_by']}"
        history.append(
            {
                "title": QUEUED_ACTIONS[event.action],
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "detail": detail,
            }
        )
    return history


def _shown(value):
    return {True: "Yes", False: "No"}.get(value, value)


def list_history(found):
    history = []
    for event in _events(found):
        before, after = event.before or {}, event.after or {}
        detail, changes = "", []
        if event.action == "reportable_list.rules_added":
            detail = f"{RuleKind(after['kind']).label}: {', '.join(after['rules'].values())}"
        elif event.action == "reportable_list.rule_retired":
            detail = f"{RuleKind(before['kind']).label}: {before['value']}"
        elif event.action == "reportable_list.updated":
            changes = [
                (label, _shown(before[name]), _shown(after[name]))
                for name, label in LIST_FIELDS.items()
                if before[name] != after[name]
            ]
        history.append(
            {
                "title": LIST_ACTIONS[event.action],
                "at": event.occurred_at,
                "actor": event.actor,
                "reason": event.reason,
                "detail": detail,
                "changes": changes,
            }
        )
    return history
