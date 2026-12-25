"""Matching a signed report version with the laboratory's lists of reportable tumors, and queueing
it. reports.services calls `record_version` inside the signing transaction, after the version's own
writes, so a signature that rolls back queues nothing.

What is matched. Codes: those in force on the case's diagnoses when it was signed (codes.coding
changes none after that). Text: each diagnosis as the version prints it, and what an addendum adds.
Case, line breaks and repeated spaces do not count, and the text may stand inside a longer word, so
"carcinoma" finds "adenocarcinoma". It also finds "no carcinoma": a person decides, never this
module. The microscopic description, the comment, a part's site and its codes are not read.

What is queued, for each active list:

- an original or an amended report that matches a rule;
- every amended report of a case the list queued before, whether or not it still matches;
- an addendum whose own text matches, and every addendum of a case already reported to the
  registry: it may want the later result too.

A case waits once for each list. A version signed while an earlier one waits takes its place and
keeps its waiting time. One signed after an outcome waits again from its own signing.

Lock order: the signature holds the signer and the case; this takes the case's queue entries.
reportable.services holds the acting account and one entry, and locks no case.
"""

import unicodedata

from django.db import connection
from django.views.decorators.debug import sensitive_variables

from codes.models import CodedValue
from codes.selectors import IN_FORCE
from core.audit import record_event
from reports.models import VersionKind
from signout.models import DiagnosisPart

from .models import QueuedReport, ReportableRule, RuleKind, Status


def plain(text):
    """`text` as rules compare it: compatible letter forms, case and white space made alike."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


@sensitive_variables()
def _texts(content):
    kind = content["version"]["kind"]
    added = {}
    texts = []
    if kind == VersionKind.ADDENDUM:
        added = content["addition"]
    else:
        texts = [entry["diagnosis"] for entry in content["diagnoses"]]
        if kind == VersionKind.AMENDMENT:
            added = content["amendment"]["preserved"] or {}
    texts += [added.get("text"), added.get("results")]
    return [plain(text) for text in texts if text]


def _codes(case_id):
    """(code system id, code) of the codes in force on the diagnoses the case was signed with."""
    printed = DiagnosisPart.objects.filter(diagnosis__case_id=case_id, released_at__isnull=True)
    values = CodedValue.objects.filter(
        IN_FORCE, case_id=case_id, diagnosis__in=printed.values("diagnosis_id")
    )
    return set(values.values_list("concept__system_id", "code"))


@sensitive_variables("texts", "codes")
def _matches(rule, texts, codes):
    if rule.kind == RuleKind.TEXT:
        value = plain(rule.value)
        return any(value in text for text in texts)
    if rule.kind == RuleKind.CODE:
        return (rule.system_id, rule.value) in codes
    return any(system == rule.system_id and code.startswith(rule.value) for system, code in codes)


@sensitive_variables("content", "texts", "codes")
def record_version(version, content, *, actor):
    """Queue `version`, just signed by `actor` with this frozen `content`, for each list it
    concerns."""
    if not connection.in_atomic_block:
        raise RuntimeError("Queue a version in the transaction that signs it.")
    case_id = version.report.case_id
    addendum = version.kind == VersionKind.ADDENDUM
    texts = _texts(content)
    codes = set() if addendum else _codes(case_id)
    matched = {}
    rules = ReportableRule.objects.filter(is_active=True, list__is_active=True)
    for rule in rules.order_by("pk"):
        if _matches(rule, texts, codes):
            matched.setdefault(rule.list_id, []).append(rule)
    earlier = {}
    held = QueuedReport.objects.select_for_update(of=("self",)).filter(case_id=case_id)
    for entry in held.select_related("list").order_by("pk"):
        earlier.setdefault(entry.list_id, []).append(entry)
    again = {
        list_id
        for list_id, entries in earlier.items()
        if entries[-1].list.is_active
        and (
            version.kind == VersionKind.AMENDMENT
            or (addendum and entries[-1].status == Status.REPORTED)
        )
    }
    for list_id in sorted(matched.keys() | again):
        waiting_since = version.signed_at
        for entry in earlier.get(list_id, ()):
            if entry.status == Status.WAITING:
                waiting_since = entry.waiting_since
                entry.status = Status.REPLACED
                entry.save(update_fields=["status"])
                record_event(
                    actor=actor,
                    action="reportable_case.replaced",
                    obj=entry,
                    before={"status": Status.WAITING},
                    after={"status": Status.REPLACED, "replaced_by": version.number},
                )
        entry = QueuedReport.objects.create(
            list_id=list_id, case_id=case_id, version=version, waiting_since=waiting_since
        )
        found = matched.get(list_id, [])
        entry.rules.set(found)
        record_event(
            actor=actor,
            action="reportable_case.queued",
            obj=entry,
            after={
                "list": list_id,
                "version": version.number,
                "rules": [rule.pk for rule in found],
                "waiting_since": waiting_since.isoformat(),
            },
        )
