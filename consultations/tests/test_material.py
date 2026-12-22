"""Physical readiness, real local work and bench access for synthetic consultations."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.models import Case, StageChange
from cases.selectors import case_facts, readable_cases
from cases.status import ACCESSIONED, status_of, with_status
from catalog.selectors import current_revision
from consultations.selectors import receipt_lines
from core.models import AuditEvent
from histology.checking import histology_work, mark_ready_again, reject_slide, send_back
from histology.microtomy import prepare_from_part, replacement_kind
from histology.models import Block, Grossing, SendBack, Slide, SlideKind
from histology.selectors import case_slides, grossing_queue, microtomy_queue, staining_queue
from histology.services import gross_part, withdraw_block
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW, ready_for_review, slides_complete
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_dashboard import dashboard, figures
from histology.tests.test_pages import gross_post
from histology.tests.test_staining_review_round3_redraw import main_text
from histology.tests.test_staining_services import check, cut, done, recut, reject, stain
from processing import selectors as processing
from processing.models import Embedding
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, gross, raised
from stain_runs.tests import helpers as runs
from stain_runs.tests.conftest import required_stain as required_stain
from stations.identifiers import resolve
from stations.selectors import workspace
from stations.tests.helpers import scan, start, target

from .arrivals import MARKING, item
from .arrivals import consultation_args as consultation_args
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db


@pytest.fixture
def arrive(accessioner, consultation_args):
    def create(*items, **fields):
        case = accession_case(actor=accessioner, **consultation_args(items=list(items), **fields))
        commit_checks()
        return case

    return create


def assert_stage(user, case, stage, *, complete=False):
    scope = readable_cases(user).filter(pk=case.pk)
    row = (
        with_status(scope)
        .values("status", physical=slides_complete(), ready=ready_for_review())
        .get()
    )
    ready = stage == READY_FOR_REVIEW
    assert row == dict(status=stage, physical=complete or ready, ready=ready)
    assert case_facts(user, case.pk).status == stage
    assert StageChange.objects.filter(case=case).last().stage == stage
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT consultations_material_complete(%s), further_work_ready(%s)",
            [case.pk, case.pk],
        )
        assert cursor.fetchone() == (complete or ready, ready)


def test_outside_only_has_no_implied_work_and_allows_normal_handoff(
    arrive, histotechnologist, pathologist, billing, supervisor, he
):
    case = arrive(item())
    bench = histotechnologist
    part = case.parts.get()
    slide = Slide.objects.get()
    assert_stage(bench, case, READY_FOR_REVIEW)
    assert not (
        grossing_queue(bench).exists()
        or microtomy_queue(bench).exists()
        or staining_queue(bench).exists()
    )
    [row] = case_slides(bench, case.pk)
    assert row.outside and not row.to_stain and not row.can_check and not row.unstained
    assert row.step == "Received for review" and not row.cut_by and not row.cut_at
    assert not row.control and not row.stain
    with pytest.raises(PermissionDenied):
        reject(billing, case, slide, to_cut_again=False)
    for step in (stain, check):
        with pytest.raises(ValidationError, match="no local stain request"):
            step(bench, case, slide)
    with pytest.raises(ValidationError, match="source block"):
        reject(bench, case, slide)
    with pytest.raises(ValidationError, match="source block"):
        replacement_kind(SlideKind.RECEIVED, False)
    with pytest.raises(ValidationError, match="tissue container"):
        gross(supervisor, part)
    with pytest.raises(ValidationError, match="tissue container"):
        prepare_from_part(
            actor=bench, case_id=case.pk, part_id=part.pk, first=2, count=1, kind="touch", stain=he
        )
    with pytest.raises(ValidationError):
        prepare_from_part(
            actor=bench,
            case_id=case.pk,
            part_id=part.pk,
            first=2,
            count=1,
            kind="received",
            stain=he,
        )
    assert not Grossing.objects.exists() and not Block.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=["slide.stained", "slide.checked", "slide.cut", "slide.rejected"]
    ).exists()
    sent = send_back(
        actor=pathologist,
        case_id=case.pk,
        reason="Check the grouping.",
        seen_handoffs=0,
        seen_work=histology_work(case.pk),
    )
    assert_stage(bench, case, IN_HISTOLOGY, complete=True)
    assert staining_queue(bench).get()["sent_back"]
    mark_ready_again(actor=bench, case_id=case.pk, send_back_id=sent.pk)
    assert_stage(bench, case, READY_FOR_REVIEW)
    slide.refresh_from_db()
    assert slide.cut_at is slide.cut_by_id is slide.stained_at is slide.checked_at is None


def test_received_block_needs_its_own_slide_and_local_replacements_are_numbered(
    arrive, histotechnologist, pathologist, he, supervisor
):
    case = arrive(item("a", "block"), item("b", "block"), item("c", parent_key="a"), item("d"))
    bench = histotechnologist
    a, b = Block.objects.order_by("number")
    assert_stage(bench, case, IN_HISTOLOGY)
    assert microtomy_queue(bench).get()["block_pk"] == b.pk
    [aside] = cut(bench, case, b, kind="unstained")
    assert microtomy_queue(bench).get()["block_pk"] == b.pk
    assert_stage(bench, case, IN_HISTOLOGY)
    [local] = cut(bench, case, b, kind="recut")
    assert local.number == aside.number + 1 and local.cut_by == bench
    assert not microtomy_queue(bench).exists()
    assert staining_queue(bench).get()["to_stain"] == 1
    done(bench, case, local)
    assert_stage(bench, case, READY_FOR_REVIEW)
    sent = send_back(actor=pathologist, case_id=case.pk, reason="Check one slide.", seen_handoffs=0)
    original = Slide.objects.get(block=a)
    reject(bench, case, original)
    assert staining_queue(bench).get()["to_cut_again"] == 1
    assert microtomy_queue(bench).get()["cut_again"]
    assert_stage(bench, case, IN_HISTOLOGY)
    with pytest.raises(ValidationError):
        mark_ready_again(actor=bench, case_id=case.pk, send_back_id=sent.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        SendBack.objects.filter(pk=sent.pk).update(resolved_at=timezone.now(), resolved_by=bench)
    replacement = recut(bench, case, original)
    assert replacement.block == a and replacement.replaces == original
    assert (
        replacement.kind == SlideKind.RECUT
        and replacement.number == 2
        and replacement.cut_by == bench
    )
    assert not hasattr(replacement, "receipt_line")
    done(bench, case, replacement)
    assert_stage(bench, case, IN_HISTOLOGY, complete=True)
    mark_ready_again(actor=bench, case_id=case.pk, send_back_id=sent.pk)
    assert_stage(bench, case, READY_FOR_REVIEW)
    assert receipt_lines(bench, case.pk).count() == 4
    assert receipt_lines(bench, case.pk, active=True).count() == 3
    with pytest.raises(ValidationError):
        withdraw_block(
            actor=supervisor, case_id=case.pk, block_id=a.pk, expected_revision=1, reason="In use."
        )


def test_no_empty_group_even_when_a_sibling_is_ready(
    arrive, supervisor, accessioner, histotechnologist, reason
):
    case = arrive(item(), item("b", "block", 2), item("c", group=3), parts=[{}, {}, {}])
    a, b, c = case.parts.order_by("sequence")
    bench = histotechnologist
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=b.blocks.get().pk,
        expected_revision=1,
        reason="Incorrect item.",
    )
    assert_stage(bench, case, IN_HISTOLOGY)
    assert not microtomy_queue(bench).exists()
    reject(bench, case, a.slides.get(), to_cut_again=False)
    assert_stage(bench, case, IN_HISTOLOGY)
    for part in (a, b):
        issue = raised(accessioner, case, reason, part)
        decided(accessioner, issue, "reject", reviewed_material=True)
    assert_stage(bench, case, READY_FOR_REVIEW)
    reject(bench, case, c.slides.get(), to_cut_again=False)
    assert_stage(bench, case, IN_HISTOLOGY)
    assert receipt_lines(bench, case.pk).count() == 3
    assert not receipt_lines(bench, case.pk, active=True).exists()


def test_received_slide_history_and_queues_use_the_actual_local_request(
    arrive, client, supervisor, histotechnologist, he
):
    case = arrive(item(), item("b", stain_revision=current_revision(he).pk))
    bench = histotechnologist
    outside = Slide.objects.get(stain_revision=None)
    requested = Slide.objects.get(stain_revision__isnull=False)
    pending = figures(dashboard(client, bench))["slides_to_stain"]
    assert pending["count"] == 1 and pending["oldest_at"] == case.received_at
    reject(bench, case, outside, to_cut_again=False)
    assert figures(dashboard(client, supervisor))["slides_rejected"]["count"] == 0
    reject(bench, case, requested, to_cut_again=False)
    counted = figures(dashboard(client, supervisor))["slides_rejected"]
    assert counted["count"] == 1
    assert client.get(counted["url"]).context["page_obj"].paginator.count == 1
    url = reverse("histology:rejected")
    assert client.get(url, {"kind": "unstained"}).context["page_obj"].paginator.count == 0
    exempt = client.get(url, {"kind": "no_request"})
    assert exempt.context["page_obj"].paginator.count == 1
    assert "No local request" in main_text(exempt)


def test_requested_local_stain_needs_current_control_and_check(
    arrive, required_stain, histotechnologist, accessioner, reason
):
    revision = current_revision(required_stain)
    case = arrive(item(), item("b", stain_revision=revision.pk))
    bench = histotechnologist
    outside = Slide.objects.get(stain_revision=None)
    requested = Slide.objects.get(stain_revision=revision)
    assert_stage(bench, case, IN_HISTOLOGY)
    assert staining_queue(bench).get()["to_stain"] == 1
    with pytest.raises(ValidationError):
        runs.start(bench, outside)
    stain(bench, case, requested)
    with pytest.raises(ValidationError):
        check(bench, case, requested)
    run = runs.start(bench, requested)
    runs.scan(bench, run, requested)
    runs.close(bench, run)
    assert staining_queue(bench).get()["to_check"] == 1
    assert_stage(bench, case, IN_HISTOLOGY)
    check(bench, case, requested)
    requested.refresh_from_db()
    assert requested.cut_at is requested.cut_by_id is None
    assert requested.stained_by == requested.checked_by == bench
    assert_stage(bench, case, READY_FOR_REVIEW)
    issue = raised(accessioner, case, reason)
    assert_stage(bench, case, READY_FOR_REVIEW)
    decided(accessioner, issue)
    assert_stage(bench, case, READY_FOR_REVIEW)


def test_mixed_case_counts_only_containers_and_resumes_after_hold(
    arrive, accessioner, supervisor, histotechnologist, reason, he
):
    case = arrive(
        item(),
        item("b", "tissue", 2),
        item("c", "block", 2),
        item("d", group=2, parent_key="c"),
        parts=[{}, {}],
    )
    bench = histotechnologist
    tissue = case.parts.get(sequence=2)
    issue = raised(accessioner, case, reason, tissue)
    queue = grossing_queue(supervisor).get()
    assert queue["holding"] and queue["to_gross"] == queue["remaining_parts"] == 1
    assert_stage(bench, case, ACCESSIONED)
    with pytest.raises(ValidationError, match="hold"):
        gross(supervisor, tissue)
    decided(accessioner, issue)
    with pytest.raises(ValidationError, match="B2"):
        gross(supervisor, tissue, ["Local record"])
    _, [local] = gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=tissue.pk,
        first_number=2,
        description="Example local record.",
        submission="entire",
        tissue_kept=False,
        blocks=["Local record"],
    )
    assert local.number == 2 and not local.received
    assert not grossing_queue(bench).exists()
    assert microtomy_queue(bench).get()["block_pk"] == local.pk
    assert list(processing.eligible_blocks(bench)) == [local]
    assert_stage(bench, case, IN_HISTOLOGY)
    [slide] = cut(bench, case, local)
    done(bench, case, slide)
    assert_stage(bench, case, READY_FOR_REVIEW)


def test_station_targets_are_real_items_with_applicable_work(
    arrive, supervisor, histotechnologist, he
):
    bench = histotechnologist
    case = arrive(
        item("a", "block"),
        item("b", parent_key="a"),
        item("c", stain_revision=current_revision(he).pk),
    )
    part = case.parts.get()
    block = part.blocks.get()
    linked = block.slides.get()
    direct = part.slides.get(block=None)
    assert resolve(bench, part.label) is None and resolve(bench, MARKING) is None
    for line in receipt_lines(bench, case.pk):
        scanned = resolve(bench, line.label)
        assert (scanned.kind, scanned.pk) == (line.material_kind, line.item_id)
    for station, source in (
        ("grossing", part),
        ("microtomy", part),
        ("embedding", block),
        ("staining", linked),
    ):
        with pytest.raises(Case.DoesNotExist):
            workspace(supervisor, **target(case, station, source))
    assert not processing.eligible_blocks(bench).exists()
    assert not processing.case_blocks(bench, case.pk)
    with pytest.raises(ValidationError):
        processing.review(bench, processor="Example", program="Example", block_ids=[block.pk])
    with pytest.raises(IntegrityError), transaction.atomic():
        Embedding.objects.create(case=case, block=block, actor=bench, submission_id=uuid4())
    assert not Embedding.objects.exists()
    scope = target(case, "staining", direct)
    assert workspace(bench, **scope).origin is None
    assert scan(bench, scope, f"{part.label}-1").outcome == "matched"
    scope = target(case, "microtomy", block)
    assert workspace(bench, **scope).origin is None
    [local] = cut(bench, case, block)
    parent = scan(bench, scope, f"{part.label}1")
    children = workspace(bench, **scope, confirmed=parent.confirmed).expected
    assert [row.pk for row in children] == [local.pk]
    assert scan(bench, scope, f"{part.label}1-1", parent.confirmed).outcome == "mismatch"
    assert scan(bench, scope, f"{part.label}1-2", parent.confirmed).outcome == "matched"
    start(bench, case)
    assembly = target(case, "assembly")
    assert [row.pk for row in workspace(bench, **assembly).expected] == [
        direct.pk,
        linked.pk,
        local.pk,
    ]
    assert scan(bench, assembly, f"{part.label}1-1").outcome == "matched"


def test_direct_writes_cannot_invent_local_work(arrive, supervisor, billing, he):
    case = arrive(item(), item("b", "block"), item("c", parent_key="b"))
    part = case.parts.get()
    slide = Slide.objects.get(block=None)
    with pytest.raises(IntegrityError), transaction.atomic():
        Grossing.objects.create(
            part=part,
            description="Example",
            grossed_by=supervisor,
            submission="none",
            tissue_kept=False,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Block.objects.create(part=part, content_note="Example", created_by=supervisor, number=2)
    with pytest.raises(IntegrityError), transaction.atomic():
        Slide.objects.create(
            part=part,
            number=2,
            kind="touch",
            stain_revision=current_revision(he),
            cut_by=supervisor,
        )
    for fields in (
        {"stained_by": supervisor, "stained_at": timezone.now()},
        {"rejected_at": timezone.now(), "rejected_by": billing, "rejected_reason": "Example."},
        {
            "rejected_at": timezone.now(),
            "rejected_by": supervisor,
            "rejected_reason": "Example.",
            "to_cut_again": True,
        },
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Slide.objects.filter(pk=slide.pk).update(**fields)
    with pytest.raises(IntegrityError), transaction.atomic():
        Block.objects.update(
            withdrawn_by=supervisor, withdrawn_at=timezone.now(), withdrawn_reason="Example."
        )
    assert_stage(supervisor, case, READY_FOR_REVIEW)


def test_physical_group_and_real_local_actions_on_pages(client, arrive, supervisor):
    case = arrive(item())
    part = case.parts.get()
    outside = part.slides.get()
    client.force_login(supervisor)
    for name in ("gross", "blocks", "prepare"):
        assert client.get(reverse(f"histology:{name}", args=[case.pk, part.pk])).status_code == 404
    for name in ("case", "slides", "staining-case"):
        page = client.get(reverse(f"histology:{name}", args=[case.pk]))
        assert page.status_code == 200
        for wrong in (
            "Gross part A",
            "Make preparations",
            "Scan preparations",
            "Cut, to stain",
            "Every part grossed",
            "Every expected slide",
        ):
            assert wrong not in main_text(page)
        assert b'datetime=""' not in page.content and MARKING.encode() not in page.content
        assert "no-store" in page["Cache-Control"]
    assert b"Received for review" in page.content and b"No local request" in page.content
    assert not page.context["expected"] and not page.context["show_scan"]
    assert client.get(reverse("histology:cut-again", args=[case.pk, outside.pk])).status_code == 404
    url = reverse("histology:reject", args=[case.pk, outside.pk])
    opened = client.get(url)
    form = opened.context["form"]
    assert [k for k, _ in form.fields["to_cut_again"].choices] == ["no"]
    fields = dict(
        expected_revision=form["expected_revision"].value(),
        seen_controls=form["seen_controls"].value(),
        reason="Example rejection.",
    )
    refused = client.post(url, {**fields, "to_cut_again": "yes"})
    assert refused.status_code == 200 and refused.context["form"].has_error("to_cut_again")
    assert client.post(url, {**fields, "to_cut_again": "no"}).status_code == 302
    assert (
        b"No material for review"
        in client.get(reverse("histology:staining-case", args=[case.pk])).content
    )


def test_tissue_without_a_procedure_can_be_recorded_without_a_placeholder(
    client, arrive, supervisor
):
    case = arrive(item(kind="tissue"), item("b", "block"), item("c", parent_key="b"))
    tissue = case.parts.get()
    client.force_login(supervisor)
    url = reverse("histology:gross", args=[case.pk, tissue.pk])
    page = client.get(url)
    form = page.context["form"]
    assert form["first_number"].value() == 2
    assert form["expected_procedure_id"].value() == 0
    fields = gross_post(
        tissue,
        description="Synthetic observation.",
        first_number=2,
        expected_procedure_id=0,
        submission="none",
    )
    assert client.post(url, fields).status_code == 302
    assert_stage(supervisor, case, READY_FOR_REVIEW)
    assert tissue.blocks.count() == 1 and tissue.blocks.get().received
    assert tissue.grossing.submission == "none" and tissue.procedure_id is None


@pytest.mark.django_db(transaction=True)
def test_rejection_rechecks_slide_after_concurrent_local_work(
    arrive, he, histotechnologist, supervisor
):
    case = arrive(item(stain_revision=current_revision(he).pk))
    slide = Slide.objects.get()
    attempt = partial(
        reject_slide,
        actor=supervisor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Earlier review.",
        to_cut_again=False,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            stain(histotechnologist, case, slide)
            pid, request = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), request)
        with pytest.raises(ValidationError, match="changed"):
            request.result(timeout=WAIT)
    slide.refresh_from_db()
    assert slide.stained_by == histotechnologist and not slide.rejected_by_id
    assert not AuditEvent.objects.filter(action="slide.rejected").exists()
    assert status_of(supervisor, case) == IN_HISTOLOGY


def test_readiness_and_queues_use_constant_query_counts(arrive, histotechnologist, he):
    bench = histotechnologist
    revision = current_revision(he)

    def add():
        arrive(item(kind="block"), item("b", stain_revision=revision.pk))

    def counts(total):
        with CaptureQueriesContext(connection) as queries:
            assert (
                list(with_status(readable_cases(bench)).values_list("status", flat=True))
                == [IN_HISTOLOGY] * total
            )
            assert len(list(staining_queue(bench))) == len(list(microtomy_queue(bench))) == total
            assert not list(grossing_queue(bench))
        return len(queries)

    add()
    counts(1)
    one = counts(1)
    for _ in range(39):
        add()
    assert counts(40) == one
