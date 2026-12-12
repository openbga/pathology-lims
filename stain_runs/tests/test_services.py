"""Scanned and unscanned rows stay distinct, including after closure and retries."""

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from custody.models import CustodyEvent
from histology.checking import histology_work, record_checked
from histology.selectors import case_slides
from stain_runs import selectors, services
from stain_runs.models import Attempt, Expected, Member, Outcome, Result, Run
from stain_runs.tests.helpers import close, end_args, scan, scan_args, start, start_args
from stations.models import Scan

pytestmark = pytest.mark.django_db


def test_independent_cases_first_match_and_exact_retries(
    roster, case, another_case, histotechnologist, supervisor, billing
):
    slide, direct, other = roster
    user = histotechnologist
    before = histology_work(case.pk)
    fields = start_args(user, *roster)
    pk = services.start(**fields)
    assert services.start(**fields) == pk
    assert not Scan.objects.exists() and histology_work(case.pk) == before
    page = selectors.workspace(user, run_id=pk)
    assert page.missing == page.expected == 3 and page.counted == 0
    assert not page.end_token and page.abandon_token
    assert page.operator == user.username
    assert {row.item.identifier for row in page.rows} == {
        f"{case.number}-A1-3",
        f"{case.number}-A-2",
        f"{another_case.number}-A1-1",
    }
    assert Expected.objects.count() == 3 and page.stain_revision_id == slide.stain_revision_id
    args = scan_args(user, pk, direct)
    accepted = services.scan(**args)
    assert accepted.outcome == "matched" and not accepted.already
    assert services.scan(**args) == accepted
    assert scan(supervisor, pk, direct).already
    assert histology_work(case.pk) == before + 1
    assert scan(user, pk, other).outcome == "matched"
    assert Scan.objects.count() == Attempt.objects.count() == CustodyEvent.objects.count() == 3
    assert Member.objects.count() == 2
    assert Member.objects.get(slide=direct).attempt.scan_id == accepted.scan_id
    finish = end_args(supervisor, pk, reaction="acceptable", control_reference="ZZ-001")
    late = scan_args(user, pk, slide)
    assert services.end(**finish) == services.end(**finish) == pk
    assert services.scan(**args) == accepted
    with pytest.raises(ValidationError):
        services.scan(**late)
    with pytest.raises(ValidationError):
        services.end(**(finish | {"reaction": "unacceptable"}))
    assert histology_work(case.pk) == before + 3
    assert Run.objects.count() == Result.objects.count() == 1
    page = selectors.workspace(user, run_id=pk)
    assert (page.expected, page.counted, page.missing) == (3, 2, 1)
    assert page.outcome == Outcome.ACCEPTABLE and page.ended_by == supervisor.username
    assert not page.end_token and not page.abandon_token and all(not r.token for r in page.rows)
    summary = selectors.runs(user).get()
    assert summary["counted"] == 2 and summary["ended_at"] == page.ended_at
    assert summary["operator"] == user.username and summary["outcome"] == page.outcome
    assert not selectors.to_repeat(user).exists()
    slide.refresh_from_db()
    direct.refresh_from_db()
    other.refresh_from_db()
    assert not slide.stained_at and other.stained_at == direct.stained_at
    assert direct.stained_by_id == supervisor.pk
    assert AuditEvent.objects.filter(action="slide.stained").count() == 2
    events = AuditEvent.objects.filter(action=services.ENDED)
    assert {e.after["case"] for e in events} == {case.pk, another_case.pk}
    rows = {row.pk: row for row in case_slides(billing, case.pk)}
    assert not rows[slide.pk].control.latest
    assert rows[direct.pk].can_check and rows[direct.pk].control.latest.run_id == pk
    assert rows[direct.pk].control.latest.scanned_by == user.username
    record_checked(actor=user, case_id=case.pk, slides=[direct], by_scan=True)


def test_failed_then_accepted_retains_history(roster, case, supervisor):
    slide, _, _ = roster
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    close(supervisor, pk, "missing")
    slide.refresh_from_db()
    first = (slide.stained_at, slide.stained_by_id, slide.revision)
    assert selectors.to_repeat(supervisor).get()["pk"] == slide.pk
    with pytest.raises(ValidationError, match="missing"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
    new = start(supervisor, slide)
    assert selectors.to_repeat(supervisor).count() == 1
    scan(supervisor, new, slide)
    assert not selectors.to_repeat(supervisor).exists()
    with pytest.raises(ValidationError, match="still open"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
    close(supervisor, new)
    slide.refresh_from_db()
    assert (slide.stained_at, slide.stained_by_id, slide.revision) == first
    assert AuditEvent.objects.filter(action="slide.stained").count() == 1
    control = selectors.case_controls(supervisor, case.pk)[slide.pk]
    assert [r.run_id for r in control.history] == [new, pk]
    assert control.latest == control.history[0] and not control.blocked
    record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
