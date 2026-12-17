"""Part rejection stops new work without erasing a stain run or blocking abandonment."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.status import status_of
from core.models import AuditEvent
from custody.models import CustodyEvent
from custody.tests.helpers import location
from histology.checking import record_checked
from histology.models import Slide
from histology.selectors import case_slides
from histology.status import IN_HISTOLOGY
from histology.tests.test_dashboard import figures, listed
from reports.tests.conftest import nothing_signed, sign
from requisitions.models import RejectedPart
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, raised
from requisitions.tests.test_concurrency import in_order
from stain_runs import selectors, services
from stain_runs.eligibility import checking_reasons
from stain_runs.models import Attempt, Expected, Member, Result, Run
from stations.models import Scan

from .helpers import abandon_args, close, end_args, scan, scan_args, start, start_args
from .test_checking import _additional_slide
from .test_run_pages import initial, noted, url
from .test_selectors import _reading

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["edit", "confirm"])
def test_rejected_block_and_direct_slides_leave_choices_and_review_keeps_eligible_rows(
    client, case, roster, accessioner, reason, histotechnologist, action
):
    slide, direct, other = roster
    user = histotechnologist
    client.force_login(user)
    issue = raised(accessioner, case, reason, slide.part)
    lookup = reverse("lookup", args=["stain-run-slides"])
    fields = {"stainer": "Example", "slide_ids": [s.pk for s in roster]}
    assert len(client.get(lookup, {"q": case.number}).json()["results"]) == 2
    review = initial(client.post(url("start"), fields))
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert client.get(lookup, {"q": case.number}).json()["results"] == []
    assert selectors.available(user).get().pk == other.pk
    for item in (slide, direct):
        refused = client.get(url("start", query={"slide": item.pk}))
        assert b"proposed slide is no longer available" in refused.content
        assert not noted(refused)
    with pytest.raises(ValidationError, match="Choose available slides"):
        selectors.review(user, **fields)
    response = client.post(url("start"), review | {"action": action, "fluorescent": "no"})
    assert response.context["review"] is None and not Run.objects.exists()
    assert response.context["form"]["slide_ids"].value() == [other.pk]
    assert noted(response) == {str(case.pk), str(other.part.case_id)}
    assert {row.item.pk for row in response.context["unavailable"]} == {slide.pk, direct.pk}
    assert response.content.count(b"Part rejected") >= 2
    revised = client.post(url("start"), fields | {"slide_ids": [other.pk]})
    assert client.post(url("start"), initial(revised) | {"fluorescent": "no"}).status_code == 302
    assert Expected.objects.get().slide_id == other.pk


def test_hold_allows_work_while_missing_controls_block_checks_and_active_repeats_only_are_counted(
    client, case, another_case, roster, accessioner, reason, histotechnologist, billing
):
    slide, direct, other = roster
    user = histotechnologist
    whole = raised(accessioner, case, reason)
    issue = raised(accessioner, case, reason, direct.part)
    pk = start(user, *roster)
    for item in roster:
        assert scan(user, pk, item).outcome == "matched"
    close(user, pk, "missing")
    assert status_of(user, another_case) == IN_HISTOLOGY
    for item in (slide, direct):
        with pytest.raises(ValidationError, match="missing"):
            record_checked(actor=user, case_id=case.pk, slides=[item])
    client.force_login(user)

    def repeats():
        figure = figures(client.get(reverse("dashboard")))["slides_to_stain_again"]
        assert listed(client, figure["url"]) == figure["count"]
        return figure["count"]

    assert repeats() == 3
    repeat = start(user, direct)
    scan(user, repeat, direct)
    close(user, repeat)
    record_checked(actor=user, case_id=case.pk, slides=[direct], by_scan=True)
    checked = Slide.objects.get(pk=direct.pk).checked_at
    assert checked and repeats() == 2
    decided(accessioner, whole)
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert repeats() == 1 and selectors.to_repeat(user).get()["pk"] == other.pk
    panel, queries = _reading(selectors.case_controls, billing, case.pk)
    assert queries <= 12
    assert panel[direct.pk].latest.run_id == repeat and len(panel[direct.pk].history) == 2
    assert panel[slide.pk].latest.run_id == pk
    assert not any(row.blocked or row.can_start for row in panel.values())
    assert Slide.objects.get(pk=direct.pk).checked_at == checked
    rows = {row.pk: row for row in case_slides(user, case.pk)}
    for item in (slide, direct):
        assert not (rows[item.pk].can_check or rows[item.pk].to_check)
    assert checking_reasons(user, [slide.pk])[slide.pk] == "Part rejected."
    with pytest.raises(ValidationError) as denied:
        record_checked(actor=user, case_id=case.pk, slides=[slide])
    assert denied.value.code == "rejected"


def test_completing_a_repeat_during_a_hold_does_not_release_the_case(
    renderer, slide_case, supervisor, signer, accessioner, reason, required_stain
):
    case, checked = slide_case
    extra = _additional_slide(supervisor, case, checked, required_stain)
    hold = raised(accessioner, case, reason)
    for reaction in ("missing", "acceptable"):
        pk = start(supervisor, extra)
        scan(supervisor, pk, extra)
        close(supervisor, pk, reaction)
        assert status_of(supervisor, case) == IN_HISTOLOGY
    record_checked(actor=supervisor, case_id=case.pk, slides=[extra])
    with pytest.raises(ValidationError, match="requisition holds"):
        sign(signer, case)
    assert nothing_signed()
    decided(accessioner, hold)
    assert sign(signer, case)


def test_counted_rejection_stales_matching_retries_and_blocks_all_but_abandonment(
    case, roster, supervisor, accessioner, reason, monkeypatch
):
    slide, direct, other = roster
    bench = location(supervisor)
    earlier = start(supervisor, other)
    scan(supervisor, earlier, other)
    close(supervisor, earlier, "missing")
    issue = raised(accessioner, case, reason, slide.part)
    pk = start(supervisor, *roster)
    fields = scan_args(supervisor, pk, slide) | {"location_id": bench.pk}
    first = services.scan(**fields)
    assert first.outcome == "matched" and first.verified_at
    partner = scan_args(supervisor, pk, other)
    services.scan(**partner)
    pending = scan_args(supervisor, pk, direct)
    previous = end_args(supervisor, pk, reaction="acceptable", control_reference="Example")
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError, match="changed"):
        services.end(**previous)
    for retry in (fields, partner):
        observed = services.scan(**retry)
        assert observed.outcome == "stale" and not observed.verified_at
    assert Attempt.objects.filter(expected__run_id=pk).count() == 2
    assert Member.objects.filter(expected__run_id=pk).count() == 2
    stale = services.scan(**pending, location_id=bench.pk)
    assert stale.outcome == "stale" and not stale.verified_at
    observation = CustodyEvent.objects.get(scan_id=stale.scan_id)
    assert observation.action == "observed" and observation.destination_id is None
    assert observation.handler_id is None and observation.proposed_location_id == bench.pk
    assert Scan.objects.get(pk=first.scan_id).outcome == "matched"
    page, queries = _reading(selectors.workspace, supervisor, run_id=pk)
    assert queries <= 20 and page.abandon_token
    assert not (page.end_token or page.next_id or page.locations)
    assert all(not row.token for row in page.rows)
    assert (page.expected, page.counted, page.missing) == (3, 2, 1)
    assert [row.status for row in page.rows] == ["Part rejected", "Part rejected", ""]
    abandon = abandon_args(supervisor, pk)
    before = AuditEvent.objects.count()
    audit = services.record_event

    def fail_second_case(**kwargs):
        if kwargs["after"]["case"] == other.part.case_id:
            raise RuntimeError("Interrupted audit")
        return audit(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail_second_case)
        with pytest.raises(RuntimeError, match="Interrupted audit"):
            services.abandon(**abandon)
    assert AuditEvent.objects.count() == before and not Result.objects.filter(run_id=pk).exists()
    assert services.abandon(**abandon) == services.abandon(**abandon) == pk
    assert selectors.to_repeat(supervisor).get()["run_id"] == earlier
    assert not Slide.objects.filter(part__case=case, stained_at__isnull=False).exists()
    assert selectors.workspace(supervisor, run_id=pk).counted == 2


def test_unscanned_rejection_requires_review_but_allows_remaining_work(
    case, roster, supervisor, accessioner, reason
):
    slide, direct, other = roster
    pk = start(supervisor, *roster)
    scan(supervisor, pk, other)
    waiting = scan_args(supervisor, pk, direct)
    end = end_args(supervisor, pk, reaction="missing")
    issue = raised(accessioner, case, reason, slide.part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError, match="changed"):
        services.end(**end)
    assert services.scan(**waiting).outcome == "stale"
    current = selectors.workspace(supervisor, run_id=pk)
    assert current.end_token and not current.abandon_token
    assert [row.item.pk for row in current.rows if row.token] == [other.pk]
    close(supervisor, pk)
    assert Slide.objects.get(pk=other.pk).stained_at
    assert not Slide.objects.filter(part__case=case, stained_at__isnull=False).exists()
    assert selectors.workspace(supervisor, run_id=pk).missing == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["start", "scan", "end", "check"])
@pytest.mark.parametrize("reject_first", [True, False])
def test_rejection_and_new_work_serialize_on_the_same_case(
    action, reject_first, case, roster, histotechnologist, accessioner, reason
):
    user = histotechnologist
    slide = roster[1]
    issue = raised(accessioner, case, reason, slide.part)
    if action == "start":
        work = partial(services.start, **start_args(user, slide))
    else:
        pk = start(user, slide)
        if action == "scan":
            work = partial(services.scan, **scan_args(user, pk, slide))
        else:
            scan(user, pk, slide)
            if action == "end":
                work = partial(services.end, **end_args(user, pk, reaction="missing"))
            else:
                close(user, pk)
                work = partial(record_checked, actor=user, case_id=case.pk, slides=[slide])
    reject = partial(decide, **deciding(accessioner, issue, "reject", reviewed_material=True))
    if reject_first:
        if action == "scan":
            assert in_order(reject, work, refusal=None).outcome == "stale"
            assert CustodyEvent.objects.get().action == "observed"
        elif action == "end":
            assert "changed" in str(in_order(reject, work))
            services.abandon(**abandon_args(user, pk))
        else:
            assert in_order(reject, work).code == "rejected"
    elif action == "start":
        # A reviewed list without any count makes no change to the slide.
        in_order(work, reject, refusal=None)
    else:
        assert in_order(work, reject).code == "changed"
    assert RejectedPart.objects.exists() == (reject_first or action == "start")
    slide.refresh_from_db()
    if action == "start":
        assert Run.objects.exists() != reject_first
    elif action == "scan":
        assert Member.objects.exists() != reject_first
    elif action == "end":
        assert bool(slide.stained_at) != reject_first
        assert Result.objects.get().outcome == ("abandoned" if reject_first else "missing")
    else:
        assert bool(slide.checked_at) != reject_first
