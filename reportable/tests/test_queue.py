"""Which signed reports are queued for a registry, and how long a case has waited."""

import json
from types import SimpleNamespace

import pytest

from cases.days import laboratory_date
from codes.coding import add_site_code, remove_code
from codes.tests.coding_fixtures import concept
from core.models import AuditEvent
from reportable import queue, services
from reportable.models import QueuedReport, RuleKind, Status
from reports.models import ReportVersion
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import nothing_signed, part_ids

from .conftest import TEXT

pytestmark = pytest.mark.django_db


def rows():
    return [
        (row.version.number.rpartition("-")[2], row.status)
        for row in QueuedReport.objects.select_related("version").order_by("pk")
    ]


def test_a_signed_report_is_queued_when_its_diagnosis_has_the_text(
    add_rules, signed, signer, identified
):
    first, _other = add_rules(f"{TEXT}\ncarcinoma")
    version = signed()
    entry = QueuedReport.objects.get()
    assert (entry.version_id, entry.status) == (version.pk, Status.WAITING)
    assert entry.waiting_since == ReportVersion.objects.get().signed_at
    assert list(entry.rules.all()) == [first]
    event = AuditEvent.objects.get(action="reportable_case.queued")
    assert event.actor == signer and event.after["rules"] == [first.pk]
    assert identified.family_name not in json.dumps(event.after)


@pytest.mark.parametrize(
    ("values", "found"),
    [
        ("nevus", True),
        ("cytic nev", True),  # inside longer words: "carcinoma" must find "adenocarcinoma"
        ("melanocytic  nevus", True),
        ("margins clear", False),  # the comment
        ("bland melanocytes", False),  # the microscopic description
        ("carcinoma", False),
    ],
)
def test_text_is_looked_for_in_the_diagnosis_only(add_rules, signed, values, found):
    add_rules(values)
    signed()
    assert QueuedReport.objects.exists() is found


def test_text_is_compared_without_case_line_breaks_or_letter_forms():
    assert queue.plain("Ductal\n  CARCINOMA\tin situ") == "ductal carcinoma in situ"
    assert queue.plain("\ufb01bro\u00adsarcoma") == queue.plain("FIBROsarcoma")
    for text in ("non\u2013small cell", "Non\u2011small cell", "non-\n  small cell"):
        assert queue.plain(text) == "non-small cell"
    assert queue.plain("carcinoma - in situ") == "carcinoma - in situ"


@pytest.mark.parametrize(
    ("kind", "value", "found"),
    [
        (RuleKind.CODE, "X-1", True),
        (RuleKind.CODE, "X-2", False),
        (RuleKind.PREFIX, "X-", True),
        (RuleKind.PREFIX, "X-3", False),
    ],
)
def test_a_code_of_a_diagnosis_matches(
    add_rules, signed, codes_loaded, code_diagnosis, kind, value, found
):
    code_diagnosis(codes_loaded, "X-1")
    add_rules(value, kind=kind, system=codes_loaded)
    signed()
    assert QueuedReport.objects.exists() is found


def test_a_removed_code_and_a_parts_site_code_match_nothing(
    add_rules, signed, codes_loaded, code_diagnosis, signer, drafted, supervisor
):
    value = code_diagnosis(codes_loaded, "X-1")
    remove_code(actor=signer, case_id=drafted.pk, value_id=value.pk, reason="Wrong code")
    add_site_code(
        actor=supervisor,
        case_id=drafted.pk,
        part_id=part_ids(drafted)[0],
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    add_rules("X-1", kind=RuleKind.CODE, system=codes_loaded)
    signed()
    assert not QueuedReport.objects.exists()


def test_a_retired_rule_or_list_and_a_later_rule_queue_nothing(
    add_rules, signed, supervisor, tumors
):
    (rule,) = add_rules(TEXT)
    services.retire_rule(actor=supervisor, rule_id=rule.pk, reason="Not on the list")
    other = services.create_list(actor=supervisor, registry="Another registry", source="Invented")
    add_rules(TEXT, found=other)
    services.update_list(
        actor=supervisor,
        list_id=other.pk,
        expected_revision=1,
        registry=other.registry,
        source=other.source,
        is_active=False,
        reason="Closed",
    )
    signed()
    add_rules("keratosis")
    assert not QueuedReport.objects.exists()


def test_each_registry_has_its_own_entry(add_rules, signed, supervisor, tumors):
    other = services.create_list(actor=supervisor, registry="Another registry", source="Invented")
    add_rules(TEXT)
    add_rules("keratosis", found=other)
    signed()
    assert set(QueuedReport.objects.values_list("list_id", flat=True)) == {tumors.pk, other.pk}


def test_an_amended_report_takes_the_place_of_one_still_waiting(entry, signer, drafted):
    target = ReportVersion.objects.get()
    amendment(signer, drafted, target, values=(("diagnosis:A", "Dermatofibroma."),))
    assert rows() == [("R1", Status.REPLACED), ("R2", Status.WAITING)]
    latest = QueuedReport.objects.latest("pk")
    # It matches no longer, but the registry may have to hear of it, counted from the first signing.
    assert not latest.rules.exists()
    assert latest.waiting_since == entry.waiting_since == target.signed_at
    event = AuditEvent.objects.get(action="reportable_case.replaced")
    assert event.after["replaced_by"] == latest.version.number


def test_an_amended_report_waits_again_after_an_outcome(entry, worker, signer, drafted):
    services.record_not_reportable(actor=worker, entry_id=entry.pk, reason="Benign")
    amendment(signer, drafted, ReportVersion.objects.get())
    assert rows() == [("R1", Status.NOT_REPORTABLE), ("R2", Status.WAITING)]
    latest = QueuedReport.objects.latest("pk")
    assert latest.waiting_since == latest.version.signed_at > entry.waiting_since
    assert latest.rules.exists()


def test_an_amended_report_can_match_for_the_first_time(add_rules, signed, signer, drafted):
    add_rules("carcinoma")
    target = signed()
    values = (("diagnosis:A", "Adenocarcinoma, invented."),)
    amendment(signer, drafted, target, values=values)
    assert rows() == [("R2", Status.WAITING)]


def test_a_retired_list_does_not_queue_an_amended_report(
    entry, supervisor, tumors, signer, drafted
):
    services.update_list(
        actor=supervisor,
        list_id=tumors.pk,
        expected_revision=1,
        registry=tumors.registry,
        source=tumors.source,
        is_active=False,
        reason="Closed",
    )
    amendment(signer, drafted, ReportVersion.objects.get())
    assert rows() == [("R1", Status.WAITING)]


def test_an_addendum_is_matched_by_its_own_text(add_rules, signed, signer, drafted):
    add_rules("sarcoma")
    second = addendum(signer, drafted, signed(), text="Deeper levels agree.")
    assert rows() == []
    results = "Low-grade fibrosarcoma, invented."
    addendum(signer, drafted, second, text="Outside opinion.", results=results)
    assert rows() == [("R3", Status.WAITING)]


@pytest.mark.parametrize("outcome", [Status.REPORTED, Status.NOT_REPORTABLE])
def test_every_later_report_waits_whatever_the_outcome_before(
    entry, worker, signer, drafted, outcome
):
    def settle(found):
        if outcome == Status.REPORTED:
            day = laboratory_date(found.version.signed_at)
            services.record_reported(
                actor=worker, entry_id=found.pk, reported_on=day, method="Registry website"
            )
        else:
            services.record_not_reportable(actor=worker, entry_id=found.pk, reason="Benign")

    settle(entry)
    second = addendum(signer, drafted, ReportVersion.objects.get(), text="Deeper levels agree.")
    latest = QueuedReport.objects.latest("pk")
    assert not latest.rules.exists()
    assert latest.waiting_since == latest.version.signed_at > entry.waiting_since
    settle(latest)
    addendum(signer, drafted, second, text="Outside opinion agrees.")
    assert rows() == [("R1", outcome), ("R2", outcome), ("R3", Status.WAITING)]


def test_an_addendum_takes_the_place_of_a_waiting_report_and_keeps_its_matches(
    entry, signer, drafted
):
    addendum(signer, drafted, ReportVersion.objects.get(), text="Deeper levels agree.")
    assert rows() == [("R1", Status.REPLACED), ("R2", Status.WAITING)]
    latest = QueuedReport.objects.latest("pk")
    assert latest.waiting_since == entry.waiting_since
    assert list(latest.rules.all()) == list(entry.rules.all()) != []


def test_a_signature_that_is_refused_queues_nothing(add_rules, signed, monkeypatch):
    def refuse(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("after the entry")

    real = queue.record_version
    monkeypatch.setattr(queue, "record_version", refuse)
    add_rules(TEXT)
    with pytest.raises(RuntimeError):
        signed()
    nothing_signed()
    assert not QueuedReport.objects.exists()


def test_a_version_is_queued_only_in_a_transaction(monkeypatch):
    monkeypatch.setattr(queue, "connection", SimpleNamespace(in_atomic_block=False))
    with pytest.raises(RuntimeError):
        queue.record_version(None, {}, actor=None)
