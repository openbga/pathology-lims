"""The return roster follows physical receipts, even outside the active workflow."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.models import Case, Part
from cases.services import accession_case
from clients.services import update_client, update_site
from consultations import return_guards as guards
from consultations import return_selectors as selectors
from consultations import returns
from consultations.models import ReturnBatch
from consultations.selectors import receipt_lines
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from custody.selectors import case_panel, history
from custody.tests.helpers import edit, location, move, scope
from histology.models import Block, Slide
from histology.services import withdraw_block
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import recut, reject
from referrals import dispatch
from referrals import dispatch_selectors as sendouts
from referrals.tests.test_dispatch import sending
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stations.models import Kind, Outcome
from stations.selectors import lookup_token
from stations.services import lookup

from .arrivals import DIAGNOSIS, MARKING, item
from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, commit_checks, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside
from .return_helpers import referral as referral

pytestmark = pytest.mark.django_db


def test_holds_explicit_rejection_and_return_without_closing_case(
    mixed, outside, supervisor, reason
):
    group, container = Part.objects.filter(case_id=mixed.pk)
    issue = raised(supervisor, mixed, reason, group)
    assert not selectors.options(supervisor, mixed.pk).actionable
    decided(supervisor, issue, "reject", reviewed_material=True)
    page = selectors.options(supervisor, mixed.pk)
    assert len(page.actionable) == 2 and len(page.owed) == 3
    assert set(
        receipt_lines(supervisor, mixed.pk, active=True).values_list("part_id", flat=True)
    ) == {container.pk}
    assert all(row.status == "Part rejected" for row in page.actionable)
    returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    [remaining] = selectors.owed(supervisor, mixed.pk)
    assert remaining.part_id == container.pk
    assert not selectors.options(supervisor, mixed.pk).actionable
    assert Case.objects.filter(guards.has_owed(), pk=mixed.pk).exists()
    assert not Part.objects.filter(guards.is_returned(Kind.PART)).exists()
    assert Block.objects.filter(guards.is_returned(Kind.BLOCK)).count() == 1
    assert Slide.objects.filter(guards.is_returned(Kind.SLIDE)).count() == 1
    guards.require_available(parts=[group.pk, container.pk])
    with pytest.raises(ValidationError, match="returned"):
        guards.require_available(slides=[Slide.objects.get().pk])
    cancel(supervisor, mixed)
    returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    assert not Case.objects.filter(guards.has_owed()).exists()
    assert Part.objects.filter(guards.is_returned(Kind.PART)).get() == container


def test_requested_recut_and_local_replacement_are_separate(
    mixed, outside, supervisor, he, referral
):
    original = Slide.objects.get()
    reject(supervisor, mixed, original)
    pending = selectors.options(supervisor, mixed.pk)
    assert not pending.actionable
    assert pending.items[1].unavailable == "In use for other work"
    replacement = recut(supervisor, mixed, original)
    [ready] = selectors.options(supervisor, mixed.pk).actionable
    assert ready.item_id == original.pk and ready.status == "Rejected"
    returns.record(**submit(supervisor, mixed, outside, ready))
    commit_checks()
    assert not Slide.objects.filter(guards.is_returned(Kind.SLIDE), pk=replacement.pk).exists()
    assert not CustodyEvent.objects.filter(kind=Kind.SLIDE, item_id=replacement.pk).exists()
    [choice] = sendouts.options(supervisor, mixed.pk).items
    assert choice.key == f"slide:{replacement.pk}" and not choice.unavailable
    with pytest.raises(ValidationError, match="available"):
        dispatch.send(**sending(supervisor, mixed, referral, original))
    sent = dispatch.send(**sending(supervisor, mixed, referral, replacement))
    commit_checks()
    assert sent.lines.get().item_id == replacement.pk
    assert selectors.owed(supervisor, mixed.pk).count() == 2


def test_withdrawal_preserves_only_the_affected_obligation(
    consultation_args, accessioner, supervisor, outside
):
    case = accession_case(
        actor=accessioner, **consultation_args(items=[item("a", "block"), item("b")])
    )
    block = Block.objects.get()
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Synthetic withdrawal.",
    )
    [ready] = selectors.options(supervisor, case.pk).actionable
    assert ready.kind == Kind.BLOCK and ready.status == "Withdrawn"
    returns.record(**submit(supervisor, case, outside, ready))
    commit_checks()
    assert selectors.owed(supervisor, case.pk).get().kind == "slide"


def test_internal_handling_cannot_clear_location_or_bypass_the_return(
    client, mixed, outside, supervisor, receiving_location
):
    first = Part.objects.filter(case_id=mixed.pk).first()
    with pytest.raises(Case.DoesNotExist):
        history(supervisor, **scope(mixed, first))
    slide = Slide.objects.get()
    office = location(supervisor, "DESK", "office")
    assert history(supervisor, **scope(mixed, slide)).locations == tuple(
        sorted((office, receiving_location), key=lambda obj: obj.name)
    )
    for kwargs in ({}, {"correction": True, "reason": "Wrong destination."}):
        with pytest.raises(ValidationError, match="active destination"):
            move(supervisor, mixed, slide, outside, **kwargs)
    moved = move(supervisor, mixed, slide, office)
    with pytest.raises(ValidationError, match="known location"):
        move(supervisor, mixed, slide, None, correction=True, reason="Incorrect entry.")
    client.force_login(supervisor)
    url = reverse("custody:correct", kwargs=scope(mixed, slide))
    form = client.get(url).context["form"]
    locations = dict(form.fields["destination_id"].widget.choices)
    assert 0 not in locations and outside.pk not in locations and receiving_location.pk in locations
    rejected = client.post(
        url, {"token": form["token"].value(), "destination_id": 0, "reason": "Wrong desk."}
    )
    assert rejected.context["form"].has_error("destination_id")
    corrected = move(
        supervisor, mixed, slide, receiving_location, correction=True, reason="Wrong internal desk."
    )
    assert corrected.previous_id == moved.pk
    cancel(supervisor, mixed)
    batch = returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    sent = batch.lines.get(receipt__slide=slide).sent
    assert sent.previous_id == corrected.pk and sent.source.location == receiving_location
    assert not selectors.owed(supervisor, mixed.pk).exists()


def test_closed_lookup_is_only_an_observation_and_does_not_invalidate_a_void(
    mixed, outside, supervisor
):
    cancel(supervisor, mixed)
    batch = returns.record(**submit(supervisor, mixed, outside))
    [record] = selectors.options(supervisor, mixed.pk).batches
    item = record.items[0]
    found = lookup(actor=supervisor, token=lookup_token(supervisor), identifier=item.identifier)
    assert found.outcome == Outcome.FOUND
    observed = CustodyEvent.objects.get(action=Action.OBSERVED)
    assert observed.previous == batch.lines.get(receipt_id=item.pk).sent
    current = case_panel(supervisor, mixed)
    assert len(current) == 3 and all(
        row.status == guards.RETURNED and not row.can_move for row in current
    )
    returns.void(
        actor=supervisor,
        case_id=mixed.pk,
        batch_id=batch.pk,
        token=record.void_token,
        reason="Mistaken submission.",
    )
    commit_checks()
    assert selectors.owed(supervisor, mixed.pk).count() == 3


def test_roles_and_case_boundaries(
    mixed,
    supervisor,
    outside,
    make_user,
    referring_lab,
    accessioner,
    accession_args,
    histotechnologist,
    billing,
):
    ordinary = accession_case(actor=accessioner, **accession_args())
    for denied in [
        make_user("portal-test", client=referring_lab),
        make_user("owner", is_superuser=True),
        make_user("inactive", "supervisor", is_active=False),
    ]:
        for page in (selectors.options, selectors.owed):
            with pytest.raises(PermissionDenied):
                page(denied, mixed.pk)
    for key in (True, "1", 2**63, ordinary.pk):
        with pytest.raises(Case.DoesNotExist):
            selectors.options(supervisor, key)
    cancel(supervisor, mixed)
    for reader in (histotechnologist, billing):
        page = selectors.options(reader, mixed.pk)
        assert page.items == page.owed and not page.token and not page.actionable
    [tissue] = selectors.options(accessioner, mixed.pk).actionable
    assert tissue.kind == Kind.PART
    request = submit(accessioner, mixed, outside, tissue)
    for other in (histotechnologist, billing):
        with pytest.raises(PermissionDenied):
            returns.record(**(request | {"actor": other}))
    returned = returns.record(**request)
    [batch] = selectors.options(accessioner, mixed.pk).batches
    assert batch.correct_token and not batch.void_token and not batch.void_unavailable
    assert not selectors.options(billing, mixed.pk).batches[0].correct_token
    accessioner.groups.clear()
    with pytest.raises(PermissionDenied):
        returns.record(**request)
    both = make_user("both", "client_services", "histotechnologist")
    returns.record(**submit(both, mixed, outside))
    commit_checks()
    assert returned.lines.get().receipt.kind == "tissue"
    assert not selectors.owed(supervisor, mixed.pk).exists()


def test_confirmation_and_exact_selection_required_even_before_first_submission(
    supervisor, outside, mixed, receiving_location, make_user
):
    cancel(supervisor, mixed)
    other = location(supervisor, "OTHER2", "external")
    page = selectors.options(supervisor, mixed.pk)
    first, second, _ = page.actionable
    review = dict(
        token=page.token, line_ids=[first.pk], location_revision_id=outside.revisions.get().pk
    )
    for changes in (
        {"line_ids": []},
        {"line_ids": [first.pk] * 2},
        {"line_ids": [True]},
        {"line_ids": [2**62]},
        {"location_revision_id": receiving_location.revisions.get().pk},
    ):
        with pytest.raises(ValidationError):
            selectors.review(supervisor, mixed.pk, **(review | changes))
    args = submit(supervisor, mixed, outside, first)
    for change in (
        {"token": page.token},
        {"token": args["token"] + "x"},
        {"actor": make_user("rival", "supervisor")},
        {"line_ids": [first.pk, first.pk]},
        {"line_ids": [second.pk]},
        {"location_revision_id": other.revisions.get().pk},
        {"confirmed": 1},
        {"confirmed": False},
        {"returned_on": args["returned_on"] + timedelta(days=1)},
        {"returned_on": args["returned_on"] - timedelta(days=1)},
        {"returned_on": None},
        {"carrier": "  "},
        {"carrier": "x" * 161},
        {"carrier": "\x00"},
    ):
        with pytest.raises(ValidationError):
            returns.record(**(args | change))
    assert not ReturnBatch.objects.exists() and CustodyEvent.objects.count() == 3
    saved = returns.record(**args)
    for change in (
        {"line_ids": [second.pk]},
        {"location_revision_id": other.revisions.get().pk},
        {"carrier": "Changed carrier"},
        {"confirmed": False},
    ):
        with pytest.raises(ValidationError):
            returns.record(**(args | change))
    assert ReturnBatch.objects.get() == saved


def test_renamed_or_retired_organization_and_site_need_fresh_review(
    mixed, supervisor, referring_lab, referring_site, outside
):
    cancel(supervisor, mixed)
    post = submit(supervisor, mixed, outside)
    update_site(
        actor=supervisor,
        site_id=referring_site.pk,
        expected_revision=1,
        is_active=False,
        name="Previous example site",
        reason="Site retired.",
    )
    with pytest.raises(ValidationError, match="changed"):
        returns.record(**post)
    post = submit(supervisor, mixed, outside)
    update_client(
        actor=supervisor,
        client_id=referring_lab.pk,
        expected_revision=1,
        is_active=False,
        name="Previous example organization",
        reason="Organization retired.",
    )
    with pytest.raises(ValidationError, match="changed"):
        returns.record(**post)
    saved = returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    assert (
        saved.confirmed_client_id == referring_lab.pk and saved.source.site_id == referring_site.pk
    )
    [batch] = selectors.options(supervisor, mixed.pk).batches
    assert batch.client == "Previous example organization" and batch.site == "Previous example site"


def test_current_endpoints_and_retired_origin_reactivation(
    mixed, supervisor, outside, receiving_location
):
    cancel(supervisor, mixed)
    review = submit(supervisor, mixed, outside)
    retired = edit(supervisor, outside, is_active=False)
    with pytest.raises(ValidationError, match="changed"):
        returns.record(**review)
    page = selectors.options(supervisor, mixed.pk)
    assert page.owed and not page.locations and not page.token
    current = edit(supervisor, retired, is_active=True)
    with pytest.raises(ValidationError, match="changed"):
        returns.record(**review)
    post = submit(supervisor, mixed, current)
    absent = edit(supervisor, receiving_location, is_active=False)
    with pytest.raises(ValidationError, match="changed"):
        returns.record(**post)
    saved = returns.record(**submit(supervisor, mixed, current))
    [blocked] = selectors.options(supervisor, mixed.pk).batches
    assert (
        blocked.correct_token
        and not blocked.void_token
        and "Reactivate" in blocked.void_unavailable
    )
    active = edit(supervisor, absent, is_active=True)
    [ready] = selectors.options(supervisor, mixed.pk).batches
    assert ready.void_token and not ready.void_unavailable
    returns.void(
        actor=supervisor,
        case_id=mixed.pk,
        batch_id=saved.pk,
        token=ready.void_token,
        reason="Mistaken submission.",
    )
    commit_checks()
    assert all(r.location == active for r in case_panel(supervisor, mixed))


def test_history_is_bounded_and_excludes_private_intake(
    accessioner, supervisor, outside, consultation_args, caplog
):
    def measure(n):
        case = accession_case(
            actor=accessioner, **consultation_args(items=[item(str(i)) for i in range(n)])
        )
        cancel(supervisor, case)
        args = submit(supervisor, case, outside)
        returns.record(**args)
        commit_checks()
        with CaptureQueriesContext(connection) as queries:
            page = selectors.options(supervisor, case.pk)
            assert len(page.items) == len(page.batches[0].items) == n
            assert all(row.identifier for row in page.items)
        sql = " ".join(q["sql"] for q in queries)
        for field in ("marking", "diagnosis", "container_label", "password"):
            assert f'"{field}"' not in sql
        audit = str(list(AuditEvent.objects.filter(action="consultation.returned").values("after")))
        for value in (MARKING.strip(), DIAGNOSIS.strip(), "outside wording"):
            assert value not in audit + str(page) + args["token"] + caplog.text
        assert args["carrier"] not in audit
        return len(queries)

    small = measure(1)
    assert measure(40) == small <= 30
