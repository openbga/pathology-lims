"""A consultation return removes only the material needed by the proposed work."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.selectors import current_revision
from consultations import return_selectors, returns
from consultations.models import ReturnLine
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from further_work import links, selectors, services
from further_work.models import Event, EventKind, Kind, Order, PanelOrder
from further_work.status import outstanding
from further_work.tests.test_domain import action, placement
from further_work.tests.test_panels import panel as panel
from further_work.tests.test_panels import requested
from histology.models import Slide
from histology.tests.conftest import he as he
from histology.tests.test_further_work import cancel, place, produce
from histology.tests.test_staining_services import check, cut, done, reject, stain
from labels.tests.test_concurrency import waiting
from processing import selectors as processing
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.consultations import diagnose
from requisitions.tests.helpers import gross
from signout.services import take_case
from stain_runs.tests import helpers as runs
from stain_runs.tests.conftest import required_stain as required_stain
from stations.models import Outcome
from stations.selectors import workspace
from stations.services import verify
from stations.tests.helpers import scan, scan_args, start, target

from .arrivals import consultation_args as consultation_args
from .arrivals import item
from .return_helpers import commit_checks, submit
from .return_helpers import outside as outside
from .test_material import arrive as arrive

pytestmark = pytest.mark.django_db


def void(user, case, batch):
    page = return_selectors.options(user, case.pk)
    current = next(row for row in page.batches if row.pk == batch.pk)
    returns.void(
        actor=user,
        case_id=case.pk,
        batch_id=batch.pk,
        token=current.void_token,
        reason="Example entry recorded in error.",
    )


def test_returned_source_blocks_reopening_only_its_completed_order(
    arrive, supervisor, pathologist, histotechnologist, outside, he, client
):
    case = arrive(item("a", "block"), item("b", parent_key="a"))
    original = Slide.objects.get()
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    bench = histotechnologist
    order = place(pathologist, case, original, Kind.RECUT, he)
    output = produce(bench, order)
    done(bench, case, output)
    other = place(pathologist, case, original, Kind.RECUT, he)
    released = produce(bench, other)
    cancel(pathologist, other)
    reject(bench, case, original, to_cut_again=False)
    client.force_login(bench)
    listing = reverse("histology:staining-case", args=[case.pk])
    url = reverse("histology:reject", args=[case.pk, output.pk])
    fields = client.get(url).context["form"].initial
    batch = returns.record(**submit(supervisor, case, outside, original.receipt_line))
    commit_checks()
    with pytest.raises(ValidationError, match="returned"):
        reject(bench, case, output)
    body = client.get(listing).content.decode()
    assert url not in body and "source was returned to the referring laboratory" in body
    assert reverse("histology:reject", args=[case.pk, released.pk]) in body
    stale = client.post(url, fields | {"reason": "Example correction.", "to_cut_again": "no"})
    for page in (stale, client.get(url)):
        assert page.context["retired"] and b"Order source returned" in page.content
        assert (
            b"out on a send-out" not in page.content
            and b'name="expected_revision"' not in page.content
        )
    output.refresh_from_db()
    assert not output.is_rejected and not outstanding().exists()
    assert order.events.count() == 2
    reject(bench, case, released, to_cut_again=False)
    void(supervisor, case, batch)
    assert url in client.get(listing).content.decode()
    reject(bench, case, output, to_cut_again=False)
    assert outstanding().get() == order
    commit_checks()


def test_stale_inventory_and_run_matches_do_not_count_a_returned_slide(
    arrive, supervisor, histotechnologist, required_stain, outside
):
    revision = current_revision(required_stain).pk
    case = arrive(item("a", stain_revision=revision), item("b", stain_revision=revision))
    first, sibling = Slide.objects.order_by("number")
    bench = histotechnologist
    assembly = target(case, "assembly")
    start(bench, case)
    identifier = first.receipt_line.label
    count = scan_args(bench, assembly, identifier)
    station = scan_args(bench, target(case, "staining", first), identifier)
    run = runs.start(bench, first, sibling)
    planned = runs.scan_args(bench, run, first)
    reject(bench, case, first, to_cut_again=False)
    returns.record(**submit(supervisor, case, outside, first.receipt_line))
    with pytest.raises(ValidationError, match="returned"):
        stain(bench, case, first, sibling)
    assert verify(**station).outcome == verify(**count).outcome == Outcome.STALE
    assert runs.services.scan(**planned).outcome == Outcome.STALE
    assert runs.scan(bench, run, sibling).outcome == Outcome.MATCHED
    runs.close(bench, run)
    check(bench, case, sibling)
    start(bench, case)
    assert [row.pk for row in workspace(bench, **assembly).expected] == [sibling.pk]
    assert scan(bench, assembly, sibling.receipt_line.label).outcome == Outcome.MATCHED
    assert runs.selectors.workspace(bench, run_id=run).missing == 1
    commit_checks()


def test_locally_made_material_keeps_its_own_eligibility_after_a_full_return(
    arrive, supervisor, histotechnologist, signer, lab, he, outside, synthetic_pdf
):
    case = arrive(
        item("a", "block"), item("b", parent_key="a"), item("c", "tissue", 2), parts=[{}, {}]
    )
    received = Slide.objects.get().block
    _, [local] = gross(supervisor, case.parts.get(sequence=2), ["Example local block"])
    bench = histotechnologist
    assert list(processing.eligible_blocks(bench)) == [local]
    [linked] = cut(bench, case, received)
    [independent] = cut(bench, case, local)
    done(bench, case, linked, independent)
    diagnose(case, signer, supervisor)
    version = sign(signer, case)
    with CaptureQueriesContext(connection) as before:
        assert len(selectors.options(signer, case.pk).sources) == 5
    returns.record(**submit(supervisor, case, outside))
    assert not return_selectors.owed(supervisor, case.pk).exists()
    with CaptureQueriesContext(connection) as after:
        choices = selectors.options(signer, case.pk)
    assert len(before) == len(after)
    assert [row.key for row in choices.sources] == [f"block:{local.pk}", f"slide:{independent.pk}"]
    assert selectors.orderable_case(signer, case.pk)
    order = services.place(**request_slide((case, independent, version), signer))
    assert outstanding().get() == order
    commit_checks()


@pytest.fixture
def issued(arrive, supervisor, signer, lab, punch, synthetic_pdf):
    case = arrive(item("a", "block"), item("b", parent_key="a"), parts=[{"procedure": punch}])
    diagnose(case, signer, supervisor)
    return case, Slide.objects.get(), sign(signer, case)


def request_slide(issued, signer):
    case, slide, version = issued
    return placement(
        case,
        slide,
        signer,
        source=f"slide:{slide.pk}",
        kind=Kind.UNSTAINED,
        revision_id=None,
        target_id=version.pk,
    )


@pytest.mark.parametrize("return_block", [True, False])
def test_signed_completion_remains_reportable_after_its_source_leaves(
    issued, supervisor, signer, histotechnologist, outside, panel, return_block
):
    case, slide, version = issued
    source = f"slide:{slide.pk}"
    fields = request_slide(issued, signer)
    order = services.place(**fields)
    services.produce(**action(histotechnologist, order, "produce"))
    reopen = action(signer, order, "invalidate")
    stale = request_slide(issued, signer)
    group = requested(case, slide, signer, panel, source=source, target_id=version.pk)
    item = slide.block if return_block else slide
    returns.record(**submit(supervisor, case, outside, item.receipt_line))
    choices = selectors.options(signer, case.pk)
    assert [row.key for row in choices.sources] == (
        [] if return_block else [f"block:{slide.block_id}"]
    )
    assert selectors.orderable_case(signer, case.pk) == (not return_block)
    assert bool(choices.panels) == (not return_block)
    assert services.place(**fields) == order
    with pytest.raises(ValidationError):
        services.place(**stale)
    with pytest.raises(ValidationError):
        services.place_panel(**group)
    with pytest.raises(ValidationError):
        services.invalidate(**reopen, reason="Example correction.")
    with pytest.raises(IntegrityError, match="returned"), transaction.atomic():
        Event.objects.create(
            order=order,
            patient_id=case.patient_id,
            sequence=3,
            actor=signer,
            kind=EventKind.INVALIDATED,
            output_number=1,
            reason="Example correction.",
        )
    assert Order.objects.get() == order and not PanelOrder.objects.exists()
    page = selectors.detail(signer, case.pk, order.pk)
    assert "returned" in page.blocked and "invalidate" not in page.tokens
    assert links.for_addendum(signer, case.pk, page.completion_id)
    addendum(signer, case, version, completion_id=page.completion_id, results="Example result.")
    assert selectors.detail(signer, case.pk, order.pk).status == "Reported"
    commit_checks()


def test_only_a_void_restores_sources_and_requires_fresh_review(
    issued, signer, supervisor, outside, panel
):
    case, slide, version = issued
    earlier = request_slide(issued, signer)
    group = requested(case, slide, signer, panel, source=earlier["source"], target_id=version.pk)
    batch = returns.record(**submit(supervisor, case, outside, slide.block.receipt_line))
    [row] = return_selectors.options(supervisor, case.pk).batches
    returns.correct(
        actor=supervisor,
        case_id=case.pk,
        batch_id=batch.pk,
        token=row.correct_token,
        returned_on=row.current.returned_on,
        carrier="Example corrected carrier",
        reason="Example update.",
    )
    assert not selectors.orderable_case(signer, case.pk)
    void(supervisor, case, batch)
    assert selectors.orderable_case(signer, case.pk)
    with pytest.raises(ValidationError):
        services.place(**earlier)
    with pytest.raises(ValidationError):
        services.place_panel(**group)
    current = requested(case, slide, signer, panel, source=earlier["source"], target_id=version.pk)
    assert len(services.place_panel(**current)) == 2
    assert not return_selectors.options(supervisor, case.pk).actionable
    commit_checks()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("return_first", [True, False])
@pytest.mark.parametrize("operation", ["place", "place_panel", "invalidate"])
def test_signed_order_and_return_of_its_linked_block_serialize(
    issued, signer, supervisor, histotechnologist, outside, panel, return_first, operation
):
    case, slide, version = issued
    write, request = services.place, request_slide(issued, signer)
    if operation == "place_panel":
        write = services.place_panel
        request = requested(
            case, slide, signer, panel, source=request["source"], target_id=version.pk
        )
    elif operation == "invalidate":
        order = services.place(**request)
        services.produce(**action(histotechnologist, order, "produce"))
        write = services.invalidate
        request = action(signer, order, "invalidate") | {"reason": "Example correction."}
    send = submit(supervisor, case, outside, slide.block.receipt_line)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if return_first:
                returns.record(**send)
                pending = waiting(pool, write, **request)
            else:
                write(**request)
                pending = waiting(pool, returns.record, **send)
        with pytest.raises(ValidationError):
            pending.result(timeout=20)
    assert ReturnLine.objects.exists() == return_first
    assert CustodyEvent.objects.filter(action=Action.SENT).exists() == return_first
    expected = 0 if return_first else (2 if operation == "place_panel" else 1)
    assert outstanding().count() == expected
    available = return_selectors.options(supervisor, case.pk).actionable
    assert [row.pk for row in available] == ([slide.receipt_line.pk] if return_first else [])
    action_name = (
        "further_work.invalidated" if operation == "invalidate" else "further_work.ordered"
    )
    assert AuditEvent.objects.filter(action=action_name).count() == expected
    assert PanelOrder.objects.exists() == (operation == "place_panel" and not return_first)
