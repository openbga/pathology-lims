"""Hold, rejection and case closure have different effects on an existing roster."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.tests.issued import cancel_case
from core.models import AuditEvent
from custody.models import CustodyEvent
from custody.tests.helpers import location
from histology.services import withdraw_block
from processing import selectors, services
from processing.models import Attempt, Embedding, Expected, Member, Run
from requisitions.models import RejectedPart
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, gross, raised
from requisitions.tests.test_concurrency import in_order
from stations.models import Scan

from .helpers import embed_args, end_args, scan_args, start, start_args
from .test_run_pages import confirmed, url
from .test_selectors import _reading

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["edit", "confirm"])
def test_rejected_part_leaves_the_picker_and_reopens_the_roster_for_review(
    client, histotechnologist, supervisor, case, parts, material, accessioner, reason, action
):
    user = histotechnologist
    client.force_login(user)
    _, [sibling] = gross(supervisor, parts[1], ["Synthetic block"])
    issue = raised(accessioner, case, reason, material.part)
    address = url("start")
    lookup = reverse("lookup", args=["processing-cassettes"])
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [material.block.pk, material.uncut.pk, sibling.pk],
    }
    before = client.get(lookup, {"q": case.number}).json()["results"]
    assert [row["value"] for row in before] == list(map(str, fields["block_ids"]))
    review = confirmed(client.post(address, fields))
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert client.get(lookup, {"q": case.number}).json()["results"] == [before[-1]]
    with pytest.raises(ValidationError, match="Choose active cassettes"):
        selectors.review(user, **fields)
    assert client.post(address, fields).context["review"] is None
    edited = client.post(address, {**review, "action": "edit"} if action == "edit" else review)
    assert edited.context["review"] is None and not Run.objects.exists()
    assert edited.context["form"]["block_ids"].value() == [sibling.pk]
    assert "token" not in edited.context["form"].fields
    assert [(row.item.identifier, row.status) for row in edited.context["unavailable"]] == [
        (row["text"], "Part rejected") for row in before[:2]
    ]
    assert b"Part rejected" in edited.content
    revised = client.post(address, {**fields, "block_ids": [sibling.pk]})
    assert client.post(address, confirmed(revised)).status_code == 302
    assert Expected.objects.get().block_id == sibling.pk


def test_holds_allow_processing_rejection_retains_counts_and_blocks_new_work(
    case, material, histotechnologist, supervisor, accessioner, reason, billing
):
    user = histotechnologist
    bench = location(supervisor)
    whole = raised(accessioner, case, reason)
    issue = raised(accessioner, case, reason, material.part)
    pk = start(user, material.block, material.uncut)
    first = scan_args(user, pk) | {"location_id": bench.pk}
    counted = services.scan(**first)
    assert counted.outcome == "matched" and counted.verified_at
    embedding = embed_args(user, case, material.block)
    saved = services.embed(**embedding)
    waiting = scan_args(user, pk, 1) | {"location_id": bench.pk}
    pending = embed_args(user, case, material.uncut)
    decided(accessioner, whole)
    decided(accessioner, issue, "reject", reviewed_material=True)

    retry = services.scan(**first)
    assert retry.scan_id == counted.scan_id and retry.outcome == "stale" and not retry.verified_at
    assert services.embed(**embedding).already
    with pytest.raises(ValidationError) as denied:
        services.embed(**pending)
    assert denied.value.code == "rejected"
    stale = services.scan(**waiting)
    assert stale.outcome == "stale" and not stale.verified_at
    assert services.scan(**waiting) == stale
    observation = CustodyEvent.objects.get(scan_id=stale.scan_id)
    assert observation.action == "observed" and observation.proposed_location_id == bench.pk
    assert observation.destination_id is observation.handler_id is None
    assert Attempt.objects.count() == Scan.objects.count() == CustodyEvent.objects.count() == 2
    assert Member.objects.get().attempt.scan_id == counted.scan_id
    assert Embedding.objects.get().embedded_at == saved.embedded_at

    page, detail_queries = _reading(selectors.workspace, user, run_id=pk)
    panel, case_queries = _reading(selectors.case_blocks, billing, case.pk)
    assert detail_queries <= 20 and case_queries <= 12
    assert (page.expected, page.counted, page.missing) == (2, 1, 1)
    assert not (page.next_id or page.locations)
    for row in (*page.rows, *panel.values()):
        assert row.status == "Part rejected" and not (row.token or row.embed_token)
    assert page.rows[0].scanned_by == user.username and page.rows[0].embedded_by == user.username
    assert panel[material.block.pk].other_runs[0].run_id == pk
    assert panel[material.block.pk].embedded_at == saved.embedded_at
    assert not panel[material.uncut.pk].other_runs
    services.end(**end_args(user, pk))
    sealed = selectors.workspace(user, run_id=pk)
    assert sealed.ended_at and sealed.missing == 1 and sealed.counted == 1


@pytest.mark.parametrize("status", ["Part rejected", "Cancelled", "Withdrawn"])
def test_inactive_embedding_link_and_pending_form_explain_the_change(
    client, case, material, supervisor, accessioner, reason, status
):
    client.force_login(supervisor)
    address = url("embed", case.pk, material.uncut.pk)
    form = confirmed(client.get(address))
    if status == "Part rejected":
        issue = raised(accessioner, case, reason, material.part)
        decided(accessioner, issue, "reject", reviewed_material=True)
    elif status == "Withdrawn":
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=material.uncut.pk,
            expected_revision=1,
            reason="Unused example",
        )
    else:
        cancel_case(actor=supervisor, case_id=case.pk, reason="Example duplicate.")
    blocked = client.get(address)
    assert f"{status}.".encode() in blocked.content
    for response in (blocked, client.post(address, form)):
        assert response.context["form"] is None and b"Embedding unavailable" in response.content
    assert not Embedding.objects.exists()


def test_rejecting_all_remaining_parts_closes_the_case_but_the_run_can_end(
    case, material, supervisor, accessioner, reason
):
    pk = start(supervisor, material.block)
    scan = scan_args(supervisor, pk)
    ending = end_args(supervisor, pk)
    issue = raised(accessioner, case, reason)
    decided(accessioner, issue, "reject", reviewed_material=True, cancel=True)
    with pytest.raises(ValidationError) as closed:
        services.scan(**scan)
    assert closed.value.code == "closed" and not Scan.objects.exists()
    services.end(**ending)
    page = selectors.workspace(supervisor, run_id=pk)
    assert page.ended_at and page.missing == 1
    assert page.rows[0].status == "Cancelled · Part rejected"


def test_failed_observation_rolls_back_the_station_and_custody_records(
    case, material, supervisor, accessioner, reason, monkeypatch
):
    bench = location(supervisor)
    fields = scan_args(supervisor, start(supervisor, material.block))
    issue = raised(accessioner, case, reason, material.part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    before = AuditEvent.objects.count()

    def interrupt(*, action, **kwargs):
        assert action == services.ATTEMPTED
        raise RuntimeError("No audit")

    monkeypatch.setattr(services, "record_event", interrupt)
    with pytest.raises(RuntimeError, match="No audit"):
        services.scan(**fields, location_id=bench.pk)
    assert AuditEvent.objects.count() == before
    assert not any(model.objects.exists() for model in (Scan, Attempt, Member, CustodyEvent))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["start", "scan", "embed"])
@pytest.mark.parametrize("reject_first", [True, False])
def test_rejection_and_processing_serialize_on_the_case(
    case, material, histotechnologist, accessioner, reason, operation, reject_first
):
    user = histotechnologist
    issue = raised(accessioner, case, reason, material.part)
    reject = partial(decide, **deciding(accessioner, issue, "reject", reviewed_material=True))
    if operation == "start":
        change = partial(services.start, **start_args(user, material.block))
    elif operation == "embed":
        change = partial(services.embed, **embed_args(user, case, material.block))
    else:
        change = partial(services.scan, **scan_args(user, start(user, material.block)))
    if reject_first:
        if operation == "scan":
            assert in_order(reject, change, refusal=None).outcome == "stale"
            assert CustodyEvent.objects.get().action == "observed"
        else:
            assert in_order(reject, change).code == "rejected"
    elif operation == "start":
        # A planned row does not change the material the accessioner reviewed.
        in_order(change, reject, refusal=None)
    else:
        assert in_order(change, reject).code == "changed"
    assert RejectedPart.objects.exists() == (reject_first or operation == "start")
    assert Run.objects.exists() == (
        operation == "scan" or (operation == "start" and not reject_first)
    )
    assert Member.objects.exists() == (operation == "scan" and not reject_first)
    assert Embedding.objects.exists() == (operation == "embed" and not reject_first)
