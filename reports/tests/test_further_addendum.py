"""The order, signed version and any replacement agree without rewriting a prior issue."""

import json
import subprocess
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction

from core import signoffs
from core.models import AuditEvent, SignOff
from further_work import links, selectors, status
from further_work import services as work
from further_work.models import Event, EventKind, Order
from reports import content, services
from reports.models import ADDENDUM_RESULTS_MAX, ReportDestination, ReportFile, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import poppler_program, sign
from reports.tests.further_addenda import RESULTS, TEXT, complete, issue, review, step
from reports.tests.test_database import at_commit, guard, insert_file, insert_version, run
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link

pytestmark = pytest.mark.django_db


@pytest.fixture
def linked(synthetic_pdf, signer, histotechnologist, slide_case):
    case, _ = slide_case
    first = sign(signer, case)
    return case, first, complete(signer, histotechnologist, case, first)


def test_completion_is_claimed_once_and_retained_with_its_signed_results_and_destinations(
    signer, viewer_signer, histotechnologist, slide_case, accessioner, link, renderer
):
    case, _ = slide_case
    recipient = add(accessioner, case, link)
    first = sign(signer, case)
    original = version_pdf(viewer_signer, first.number)
    original_body = version_content(viewer_signer, first.number)
    selected = complete(signer, histotechnologist, case, first)
    shown = review(viewer_signer, case, first, selected.pk)
    assert shown.entered_results == RESULTS
    assert (
        shown.results
        == f"Further work {case.number}-FWORK-1, output {case.number}-FWORK-1-1\n{RESULTS}"
    )
    assert status.awaiting().get().completion_id == selected.pk
    second = issue(viewer_signer, case, first, selected.pk, seen=shown.seen)
    assert links.issued_orders(signer, case.pk) == {second.pk: selected.order_id}
    assert ReportVersion.objects.get(pk=second.pk).further_completion_id == selected.pk
    current = selectors.detail(signer, case.pk, selected.order_id)
    assert current.issued_number == second.number and current.status == "Reported"
    assert current.completion_id is None and not current.tokens
    assert not status.awaiting().exists()
    assert links.for_addendum(signer, case.pk, selected.pk) is None
    assert version_pdf(viewer_signer, first.number) == original
    assert version_content(viewer_signer, first.number) == original_body
    doc = version_content(viewer_signer, second.number)
    assert doc["addition"]["results"] == shown.results
    assert doc["addition"]["original"]["signature"] == original_body["signature"]
    assert doc["signature"]["signer"]["id"] == viewer_signer.pk
    data = version_pdf(viewer_signer, second.number)[1]
    printed = subprocess.check_output([poppler_program("pdftotext"), "-raw", "-", "-"], input=data)
    assert " ".join(shown.results.split()) in " ".join(printed.decode().split())
    assert set(
        ReportDestination.objects.filter(recipient=recipient).values_list("version_id", flat=True)
    ) == {first.pk, second.pk}
    event = AuditEvent.objects.get(action=services.ADDENDUM_ACTION)
    assert event.actor == viewer_signer and event.after["further_completion"] == selected.pk
    for value in (TEXT, RESULTS, selected.output):
        assert value not in json.dumps(event.after)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, selected.pk, seen=shown.seen)
    assert ReportVersion.objects.count() == 2


def test_unrelated_additions_are_independent_and_cannot_claim_or_drop_an_order(
    linked, signer, histotechnologist
):
    case, target, selected = linked
    second = complete(signer, histotechnologist, case, target)
    shown = review(signer, case, target, selected.pk)
    ordinary = review(signer, case, target, None, results=shown.results)
    assert ordinary.seen != shown.seen
    for pk, seen, results in (
        (None, shown.seen, shown.results),
        (selected.pk, ordinary.seen, RESULTS),
        (selected.pk, shown.seen, RESULTS + " Changed."),
        (selected.pk, "0" * 64, RESULTS),
        (second.pk, shown.seen, RESULTS),
    ):
        with pytest.raises(ValidationError) as refused:
            issue(signer, case, target, pk, results=results, seen=seen)
        assert refused.value.code == "changed"
    independent = addendum(signer, case, target)
    assert ReportVersion.objects.get(pk=independent.pk).further_completion_id is None
    assert status.awaiting().count() == 2
    with pytest.raises(ValidationError):
        issue(signer, case, target, selected.pk, seen=shown.seen)
    issue(signer, case, target, selected.pk)
    assert status.awaiting().get().completion_id == second.pk


def test_wrong_or_ineligible_choices_do_not_reach_release(
    linked, signer, make_user, drafted, clinic
):
    case, target, selected = linked
    other = sign(signer, drafted)
    for actor in (make_user("unprivileged", "pathologist"), make_user("other", client=clinic)):
        with pytest.raises(PermissionDenied):
            review(actor, case, target, selected.pk)
        with pytest.raises(PermissionDenied):
            issue(actor, case, target, selected.pk, seen="a" * 64)
    for key in (True, str(selected.pk), 0, 2**63, selected.pk + 99):
        with pytest.raises(ValidationError):
            review(signer, case, target, key)
        with pytest.raises(ValidationError):
            issue(signer, case, target, key, seen="a" * 64)
    with pytest.raises(ValidationError):
        review(signer, drafted, other, selected.pk)
    with pytest.raises(ValidationError):
        issue(signer, drafted, other, selected.pk, seen="a" * 64)
    assert ReportVersion.objects.count() == 2


def test_results_are_required_and_the_prefix_counts_toward_the_limit(linked, signer):
    case, target, selected = linked
    limit = ADDENDUM_RESULTS_MAX - len(selected.prefix)
    for invalid in (
        "",
        " \t\r\n\u00a0",
        selected.prefix,
        selected.prefix + RESULTS,
        "x" * (limit + 1),
    ):
        with pytest.raises(ValidationError) as refused:
            review(signer, case, target, selected.pk, results=invalid)
        assert "results" in refused.value.message_dict
        with pytest.raises(ValidationError) as refused:
            issue(signer, case, target, selected.pk, results=invalid, seen="a" * 64)
        assert "results" in refused.value.message_dict
    exact = "x" * (limit - 2) + "\r\ny"
    assert (
        len(review(signer, case, target, selected.pk, results=exact).results)
        == ADDENDUM_RESULTS_MAX
    )
    assert ReportVersion.objects.count() == 1
    issue(signer, case, target, selected.pk, results=exact)


def test_replacement_chain_requires_its_current_target_and_preserves_the_first_issuer(
    linked, signer, viewer_signer
):
    case, first, selected = linked
    shown = review(signer, case, first, selected.pk)
    second = amendment(viewer_signer, case, first)
    third = amendment(viewer_signer, case, second, values=(("site:A", "Revised site"),))
    unrelated = addendum(signer, case, third)
    for wrong in (first, second, unrelated):
        with pytest.raises(ValidationError):
            review(signer, case, wrong, selected.pk)
    with pytest.raises(ValidationError):
        issue(signer, case, third, selected.pk, seen=shown.seen)
    updated = links.for_addendum(signer, case.pk, selected.pk)
    assert updated.target_id == first.pk and updated.current_target_id == third.pk
    before = {
        v.number: version_pdf(viewer_signer, v.number) for v in (first, second, third, unrelated)
    }
    added = issue(signer, case, third, selected.pk)
    assert ReportVersion.objects.get(pk=added.pk).supplements_id == third.pk
    doc = version_content(viewer_signer, added.number)
    assert doc["addition"]["original"]["version"]["number"] == third.number
    before[added.number] = version_pdf(viewer_signer, added.number)
    corrected = amendment(viewer_signer, case, added, values=(("site:A", "Further update"),))
    kept = version_content(viewer_signer, corrected.number)["amendment"]["preserved"]
    assert kept["target"] == third.number and kept["version"]["number"] == added.number
    assert kept["signature"] == doc["signature"]
    assert kept["results"] == selected.prefix + RESULTS
    assert links.issued_orders(signer, case.pk) == {added.pk: selected.order_id}
    assert not status.awaiting().exists()
    for number, old in before.items():
        assert version_pdf(viewer_signer, number) == old


def test_withdrawal_requires_another_output_and_a_new_review(linked, signer, histotechnologist):
    case, target, selected = linked
    order = Order.objects.get(pk=selected.order_id)
    seen = review(signer, case, target, selected.pk).seen
    work.invalidate(**step(signer, order, "invalidate"), reason="Synthetic correction.")
    with pytest.raises(ValidationError):
        issue(signer, case, target, selected.pk, seen=seen)
    work.produce(**step(histotechnologist, order, "produce"))
    latest = status.awaiting().get().completion_id
    assert latest != selected.pk
    with pytest.raises(ValidationError):
        review(signer, case, target, selected.pk)
    with pytest.raises(ValidationError):
        issue(signer, case, target, latest, seen=seen)
    assert review(signer, case, target, latest).results.endswith(f"-2\n{RESULTS}")
    issue(signer, case, target, latest)


def test_clock_or_transaction_failure_keeps_the_order_available(linked, signer, monkeypatch):
    case, target, selected = linked
    with monkeypatch.context() as patch:
        patch.setattr(
            services, "_database_clock", lambda: selected.recorded_at - timedelta(microseconds=1)
        )
        with pytest.raises(ValidationError) as refused:
            issue(signer, case, target, selected.pk)
        assert refused.value.code == "clock"

    def fail(_):
        assert ReportVersion.objects.filter(further_completion_id=selected.pk).exists()
        raise RuntimeError("Synthetic notice failure")

    with monkeypatch.context() as patch:
        patch.setattr(services.report_notices, "record_notices", fail)
        with pytest.raises(RuntimeError, match="Synthetic notice failure"):
            issue(signer, case, target, selected.pk)
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert not AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()
    assert status.awaiting().get().completion_id == selected.pk
    issue(signer, case, target, selected.pk)


def test_reported_work_cannot_be_withdrawn_or_lost_by_reversal(linked, signer):
    case, target, selected = linked
    reverse = guard("reports", "0014_further_completion")
    run(reverse)
    added = issue(signer, case, target, selected.pk)
    last = Event.objects.get(pk=selected.pk)
    with pytest.raises(IntegrityError, match="issued further-work order"), transaction.atomic():
        Event.objects.create(
            order=last.order,
            sequence=last.sequence + 1,
            actor=signer,
            patient=last.patient,
            output_number=last.output_number,
            kind=EventKind.INVALIDATED,
            reason="Synthetic withdrawal.",
        )
    with (
        pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0014"),
        transaction.atomic(),
    ):
        run(reverse)
    with pytest.raises(IntegrityError, match="never changed or deleted"), transaction.atomic():
        ReportVersion.objects.filter(pk=added.pk).update(further_completion_id=None)
    assert links.issued_orders(signer, case.pk) == {added.pk: selected.order_id}


def _insert_linked(case, signer, target, selected, *, results=None, at=None, **changes):
    """Build a consistent signature and body apart from the specific change under test."""
    original = ReportVersion.objects.with_content().get(pk=target.pk)
    instant = at or max(selected.recorded_at, original.signed_at)
    sequence = original.report.versions.count() + 1
    document = content.addendum(
        json.loads(original.content),
        text=TEXT,
        sequence=sequence,
        results=selected.prefix + RESULTS if results is None else results,
    )
    signed = content.signed(
        document, signer_id=signer.pk, signer_name=signoffs.name_of(signer), signed_at=instant
    )
    return insert_version(
        case,
        signer,
        report_id=original.report_id,
        document=signed,
        at=instant,
        signoff={"meaning": "addendum_signed"},
        row={
            "kind": "addendum",
            "number": document["version"]["number"],
            "sequence": sequence,
            "supplements_id": original.pk,
            "further_completion_id": selected.pk,
            **changes,
        },
    )[0]


def test_database_requires_the_actual_completion_output_time_and_target(linked, signer, drafted):
    case, target, selected = linked
    other = sign(signer, drafted)
    output = Event.objects.get(order_id=selected.order_id, kind=EventKind.OUTPUT)
    for wrong in (
        {"further_completion_id": output.pk},
        {"further_completion_id": selected.pk + 100},
        {"kind": "amendment"},
        {"at": selected.recorded_at - timedelta(microseconds=1)},
    ):
        with pytest.raises(IntegrityError, match="current completion"), transaction.atomic():
            _insert_linked(case, signer, target, selected, **wrong)
    with pytest.raises(IntegrityError, match="current completion"), transaction.atomic():
        _insert_linked(drafted, signer, other, selected)
    for bad in (
        "",
        RESULTS,
        selected.prefix,
        selected.prefix + " \n\t\u00a0",
        selected.prefix.replace(selected.output, "Other") + RESULTS,
    ):
        with (
            pytest.raises(IntegrityError, match="identifiers followed by results"),
            transaction.atomic(),
        ):
            _insert_linked(case, signer, target, selected, results=bad)
    # Tied times are legal. A second otherwise valid claim cannot reuse the completion.
    added = _insert_linked(case, signer, target, selected)
    insert_file(added)
    assert ReportVersion.objects.get(pk=added).signed_at == selected.recorded_at
    with pytest.raises(IntegrityError, match="further_completion_id"), transaction.atomic():
        _insert_linked(case, signer, target, selected)
    at_commit()


def test_database_refuses_unrelated_replaced_and_withdrawn_targets(linked, signer):
    case, first, selected = linked
    independent = addendum(signer, case, first)
    with pytest.raises(IntegrityError, match="current version"), transaction.atomic():
        _insert_linked(case, signer, independent, selected)
    replacement = amendment(signer, case, first)
    with pytest.raises(IntegrityError, match="current version"), transaction.atomic():
        _insert_linked(case, signer, first, selected, at=replacement.signed_at)
    order = Order.objects.get(pk=selected.order_id)
    work.invalidate(**step(signer, order, "invalidate"), reason="Synthetic correction.")
    with pytest.raises(IntegrityError, match="current completion"), transaction.atomic():
        _insert_linked(case, signer, replacement, selected)
