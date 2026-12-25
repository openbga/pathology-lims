"""Keeping the lists, and recording how a queued case ended."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from cases.days import laboratory_date
from core.models import AuditEvent
from reportable import services
from reportable.models import QueuedReport, ReportableList, ReportableRule, RuleKind, Status
from reports.models import ReportVersion
from reports.tests.amendments import amendment

from .conftest import REGISTRY, TEXT

pytestmark = pytest.mark.django_db


def refused(call, **values):
    with pytest.raises(ValidationError) as caught:
        call(**values)
    return caught.value


def today():
    return laboratory_date(timezone.now())


@pytest.fixture
def change(supervisor, tumors):
    def run(**changes):
        tumors.refresh_from_db()
        values = {
            "actor": supervisor,
            "list_id": tumors.pk,
            "expected_revision": tumors.revision,
            "registry": tumors.registry,
            "source": tumors.source,
            "is_active": tumors.is_active,
            "reason": "Corrected",
            **changes,
        }
        return services.update_list(**values)

    return run


def test_only_supervisors_and_administrators_keep_lists(
    tumors, worker, signer, make_user, add_rules, change
):
    (rule,) = add_rules(TEXT)
    for user in (worker, signer, make_user("bench", "histotechnologist")):
        with pytest.raises(PermissionDenied):
            services.create_list(actor=user, registry="Another", source="Invented")
        with pytest.raises(PermissionDenied):
            change(actor=user, registry="Another")
        with pytest.raises(PermissionDenied):
            add_rules("carcinoma", actor=user)
        with pytest.raises(PermissionDenied):
            services.retire_rule(actor=user, rule_id=rule.pk, reason="Not on the list")
    services.create_list(actor=make_user("owner", "admin"), registry="Another", source="Invented")
    assert (ReportableList.objects.count(), ReportableRule.objects.count()) == (2, 1)


def test_only_readers_of_diagnoses_record_an_outcome(entry, make_user, clinic):
    outsiders = [
        make_user("desk", "client_services", grant=True),
        make_user("bench", "histotechnologist"),
        make_user("portal", client=clinic),
    ]
    for user in outsiders:
        for call, values in (
            (services.record_reported, {"reported_on": today(), "method": "Website"}),
            (services.record_not_reportable, {"reason": "Benign"}),
            (services.return_to_queue, {"reason": "Mistake"}),
        ):
            with pytest.raises(PermissionDenied):
                call(actor=user, entry_id=entry.pk, **values)
    entry.refresh_from_db()
    assert entry.status == Status.WAITING


def test_a_list_needs_its_registry_and_source_and_an_active_name_once(supervisor, tumors, change):
    values = {"actor": supervisor, "registry": "Another", "source": "Invented"}
    for missing in ("registry", "source"):
        error = refused(services.create_list, **{**values, missing: " \n "})
        assert set(error.message_dict) == {missing}
    error = refused(services.create_list, **{**values, "registry": REGISTRY.upper()})
    assert set(error.message_dict) == {"registry"}
    change(is_active=False)
    services.create_list(**{**values, "registry": REGISTRY})
    assert set(refused(change, is_active=True).message_dict) == {"registry"}


def test_a_changed_list_needs_a_reason_and_the_current_revision(change):
    assert set(refused(change, source="Edition 2", reason=" ").message_dict) == {"reason"}
    assert refused(change, source="Edition 2", expected_revision=9).messages == [services.CHANGED]
    assert refused(change).messages == [services.NO_CHANGE]
    assert change(source="Edition 2", reason="New edition").revision == 2
    event = AuditEvent.objects.get(action="reportable_list.updated")
    assert (event.after["source"], event.reason) == ("Edition 2", "New edition")


def test_rules_are_added_a_line_each_and_only_once(add_rules, codes_loaded, change):
    rules = add_rules(" carcinoma \n\nCarcinoma\nin   situ\n")
    assert [rule.value for rule in rules] == ["carcinoma", "in situ"]
    assert "CARCINOMA" in refused(add_rules, values="CARCINOMA\nlymphoma").messages[0]
    add_rules("X-1\nX-2", kind=RuleKind.CODE, system=codes_loaded)
    assert (
        "X-2"
        in refused(add_rules, values="X-2\nX-3", kind=RuleKind.CODE, system=codes_loaded).messages[
            0
        ]
    )
    assert ReportableRule.objects.count() == 4
    change(is_active=False)
    assert refused(add_rules, values="lymphoma").messages == [services.LIST_RETIRED]


def test_a_rule_that_could_not_match_is_refused(add_rules, codes_loaded):
    code = {"kind": RuleKind.CODE, "system": codes_loaded}
    prefix = {"kind": RuleKind.PREFIX, "system": codes_loaded}
    for values, extra, field in (
        ("", {}, "values"),
        ("ca", {}, "values"),
        ("x" * 201, {}, "values"),
        ("\n".join(f"text {n}" for n in range(201)), {}, "values"),
        ("nevus", {"system": codes_loaded}, "system"),
        ("X-1", {"kind": RuleKind.CODE}, "system"),
        ("X-1\nX-9", code, "values"),
        ("x-1", code, "values"),
        ("Y", prefix, "values"),
        ("nevus", {"kind": "other"}, "kind"),
    ):
        assert set(refused(add_rules, values=values, **extra).message_dict) == {field}
    assert not ReportableRule.objects.exists()


def test_a_retired_rule_can_be_added_again(add_rules, supervisor):
    (rule,) = add_rules(TEXT)
    values = {"actor": supervisor, "rule_id": rule.pk}
    refused(services.retire_rule, **values, reason="")
    services.retire_rule(**values, reason="Edition 2")
    assert refused(services.retire_rule, **values, reason="Twice").messages == [
        services.RULE_RETIRED
    ]
    assert AuditEvent.objects.get(action="reportable_list.rule_retired").reason == "Edition 2"
    (again,) = add_rules(TEXT)
    assert again.pk != rule.pk


def test_a_report_to_the_registry_keeps_when_and_how(entry, worker):
    values = {"actor": worker, "entry_id": entry.pk}
    record = services.record_reported
    for reported_on in (today() + timedelta(days=1), today() - timedelta(days=1), None, "today"):
        error = refused(record, **values, reported_on=reported_on, method="Website")
        assert set(error.message_dict) == {"reported_on"}
    assert set(refused(record, **values, reported_on=today(), method=" ").message_dict) == {
        "method"
    }
    record(**values, reported_on=today(), method="Website, confirmation 4471")
    entry.refresh_from_db()
    assert (entry.status, entry.reported_on, entry.decided_by) == (Status.REPORTED, today(), worker)
    event = AuditEvent.objects.get(action="reportable_case.reported")
    assert event.after == {
        "status": "reported",
        "reported_on": today().isoformat(),
        "method": "Website, confirmation 4471",
    }
    for call, extra in (
        (record, {"reported_on": today(), "method": "Again"}),
        (services.record_not_reportable, {"reason": "Benign"}),
    ):
        assert refused(call, **values, **extra).messages == [services.NOT_WAITING]


def test_an_outcome_is_taken_back_with_a_reason_and_stays_in_the_history(entry, worker):
    values = {"actor": worker, "entry_id": entry.pk}
    since = entry.waiting_since
    assert refused(services.return_to_queue, **values, reason="Early").messages == [
        services.STILL_WAITING
    ]
    services.record_not_reportable(**values, reason="Benign")
    refused(services.return_to_queue, **values, reason=" ")
    services.return_to_queue(**values, reason="Wrong case")
    entry.refresh_from_db()
    assert (entry.status, entry.reason, entry.decided_by, entry.waiting_since) == (
        Status.WAITING,
        "",
        None,
        since,
    )
    services.record_reported(**values, reported_on=today(), method="Website")
    kept = AuditEvent.objects.filter(object_type="reportable.queuedreport")
    assert [(row.action, row.reason) for row in kept.order_by("occurred_at")] == [
        ("reportable_case.queued", ""),
        ("reportable_case.not_reportable", "Benign"),
        ("reportable_case.returned", "Wrong case"),
        ("reportable_case.reported", ""),
    ]


def test_an_outcome_of_an_earlier_report_stays_once_a_later_one_is_queued(
    entry, worker, signer, drafted
):
    values = {"actor": worker, "entry_id": entry.pk}
    services.record_reported(**values, reported_on=today(), method="Website")
    amendment(signer, drafted, ReportVersion.objects.get())
    assert refused(services.return_to_queue, **values, reason="Mistake").messages == [
        services.LATER_REPORT
    ]


def test_the_database_keeps_lists_rules_and_entries(entry, supervisor, worker, another_case):
    rule, found = ReportableRule.objects.get(), ReportableList.objects.get()
    entries = QueuedReport.objects.filter(pk=entry.pk)
    match = QueuedReport.rules.through.objects.all()
    other = services.create_list(actor=supervisor, registry="Another registry", source="Invented")
    (foreign,) = services.add_rules(
        actor=supervisor, list_id=other.pk, kind=RuleKind.TEXT, system_id=None, values="nevus"
    )
    for change in (
        lambda: entries._raw_delete("default"),
        lambda: ReportableRule.objects.filter(pk=rule.pk)._raw_delete("default"),
        lambda: ReportableList.objects.filter(pk=found.pk)._raw_delete("default"),
        lambda: match._raw_delete("default"),
        lambda: ReportableRule.objects.filter(pk=rule.pk).update(value="Other text"),
        lambda: entries.update(waiting_since=timezone.now()),
        lambda: entries.update(status=Status.REPORTED),
        lambda: QueuedReport.objects.create(
            list=found, case=entry.case, version=entry.version, waiting_since=timezone.now()
        ),
        lambda: entry.rules.add(foreign),
        lambda: QueuedReport.objects.create(
            list=other,
            case=entry.case,
            version=entry.version,
            waiting_since=timezone.now(),
            status=Status.REPLACED,
        ),
        lambda: QueuedReport.objects.create(
            list=other, case=another_case, version=entry.version, waiting_since=timezone.now()
        ),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    services.record_not_reportable(actor=worker, entry_id=entry.pk, reason="Benign")
    with pytest.raises(DatabaseError), transaction.atomic():
        entries.update(reason="Rewritten")
    services.retire_rule(actor=supervisor, rule_id=rule.pk, reason="Edition 2")
    with pytest.raises(DatabaseError), transaction.atomic():
        ReportableRule.objects.filter(pk=rule.pk).update(is_active=True)
