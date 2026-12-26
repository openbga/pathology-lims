"""Fresh consultation examples through the normal demonstration commands."""

import os
import secrets

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases, demo_submission
from cases.status import ACCESSIONED, status_of
from catalog.selectors import default_stain
from clients.services import set_portal_access
from consultations import return_selectors, returns, selectors
from consultations.models import (
    Consultation,
    ReceiptKind,
    ReceiptLine,
    ReceiptRevision,
    ReturnBatch,
    SourceRevision,
)
from core import demo
from core.models import Lab
from custody import selectors as custody_selectors
from custody.models import Action, CustodyEvent, Location, LocationKind
from custody.services import handover
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Grossing, Slide, SlideKind
from histology.seed import finish_demo_slides
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from labels.models import LabelKind
from referrals import dispatch_selectors
from referrals import returns as referral_returns
from referrals.models import Dispatch
from reports.models import ReportVersion
from reports.selectors import version_content
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from signout.diagnosis import review_evidence, save_diagnosis
from signout.services import take_case

from .return_helpers import cancel, commit_checks, submit

pytestmark = pytest.mark.django_db
MIXED = "DEMO-REQ-007"
TISSUE = "DEMO-REQ-020"


@pytest.fixture
def cases(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", secrets.token_urlsafe(24))
    call_command("seed_demo", verbosity=0)
    commit_checks()
    return demo_cases((MIXED, TISSUE))


def test_fresh_consultation_inventory_and_staff_routes(cases, client):
    accessioner = User.objects.get(username="demo_client_services")
    supervisor = User.objects.get(username="demo_supervisor")
    assert demo.is_sealed(Lab.objects.get())
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 25
    assert not User.objects.filter(client__account_number="EXREF").exists()
    assert not ReportVersion.objects.exists() and not ReturnBatch.objects.exists()
    assert set(Consultation.objects.values_list("case_id", flat=True)) == {
        case.pk for case in cases.values()
    }
    for key, stage, containers, wording in (
        (MIXED, ACCESSIONED, [1, None], "Synthetic outside wording for the soft-tissue example."),
        (
            TISSUE,
            IN_HISTOLOGY,
            [1, 1],
            "Synthetic outside wording for the skin and lymph node example.",
        ),
    ):
        case = cases[key]
        assert case.submission_id == demo_submission(key)
        assert case.submitter_reference == key and case.client.account_number == "EXREF"
        assert status_of(supervisor, case) == stage
        assert (
            list(case.parts.order_by("sequence").values_list("containers", flat=True)) == containers
        )
        source = selectors.latest_source(supervisor, case.pk)
        assert source.sequence == 1 and source.actor == accessioner
        assert source.diagnosis == wording and source.reference == key
        assert source.diagnosis != case.clinical_diagnosis
        assert source.site.code == "LAB" and source.site_id == case.site_id
        assert source.clinician.family_name == "Example-Novak"
        assert source.clinician.is_active and source.affiliation.is_active
        assert source.clinician_id == case.ordering_clinician_id
        assert source.affiliation.client_id == case.client_id and source.affiliation.site_id is None
        for line in selectors.receipt_lines(supervisor, case.pk):
            assert line.placement.action == Action.PLACED
            assert line.placement.destination.code == "DEMO-GROSS"
            assert (
                line.placement.handler_id == line.actor_id == line.received_by_id == accessioner.pk
            )
            assert line.received_at == case.received_at

    mixed = cases[MIXED]
    tissue, block, linked, independent = selectors.receipt_lines(supervisor, mixed.pk)
    assert [
        (line.kind, line.label.removeprefix(mixed.number))
        for line in (tissue, block, linked, independent)
    ] == [
        (ReceiptKind.TISSUE, "-A"),
        (ReceiptKind.BLOCK, "-B1"),
        (ReceiptKind.SLIDE, "-B1-1"),
        (ReceiptKind.SLIDE, "-B-1"),
    ]
    assert tissue.revisions.get().marking == "Demo container 1" and not tissue.part.container_label
    assert block.block.received and linked.slide.block_id == block.block_id
    assert independent.slide.block_id is None and independent.unmarked
    assert not Grossing.objects.filter(part__case=mixed).exists()
    for slide in (linked.slide, independent.slide):
        assert slide.kind == SlideKind.RECEIVED
        assert slide.cut_at is slide.stain_revision_id is slide.checked_at is None
    assert list(
        ReceiptRevision.objects.filter(line__consultation_id=cases[TISSUE].pk)
        .order_by("line__sequence")
        .values_list("marking", flat=True)
    ) == ["Demo container 1", "Demo container 2"]

    client.force_login(supervisor)
    detail = client.get(reverse("cases:detail", args=[mixed.pk]))
    assert detail.status_code == 200
    source_url = reverse("cases:consultation-source", args=[mixed.pk])
    assert source_url.encode() in detail.content
    assert client.get(source_url).status_code == 200
    receipt_url = reverse("cases:consultation-receipt", args=[mixed.pk, linked.pk])
    assert receipt_url.encode() in detail.content
    assert client.get(receipt_url).status_code == 200
    for kind in LabelKind:
        url = reverse("labels:print", args=[mixed.pk, kind])
        assert url.encode() in detail.content
        assert client.get(url).status_code == 200


def test_demo_can_record_handover_and_partial_return(cases, client):
    supervisor = User.objects.get(username="demo_supervisor")
    case = cases[MIXED]
    line = selectors.receipt_lines(supervisor, case.pk).get(unmarked=True)
    scope = {"case_id": case.pk, "kind": line.material_kind, "item_id": line.item_id}
    initial = custody_selectors.history(supervisor, **scope)
    assert initial.received and initial.token
    assert all(place.kind != LocationKind.EXTERNAL for place in initial.locations)
    cabinet = next(place for place in initial.locations if place.code == "DEMO-CABINET")
    client.force_login(supervisor)
    assert client.get(reverse("custody:history", kwargs=scope)).status_code == 200
    assert client.get(reverse("custody:handover", kwargs=scope)).status_code == 200
    moved = handover(actor=supervisor, token=initial.token, destination_id=cabinet.pk, **scope)
    assert moved.action == Action.MOVED and moved.previous_id == line.placement_id

    options = return_selectors.options(supervisor, case.pk)
    assert len(options.owed) == 4 and not options.actionable
    cancel(supervisor, case)
    options = return_selectors.options(supervisor, case.pk)
    assert options.owed == options.actionable
    outside = Location.objects.get(code="DEMO-REFERRAL-ALT")
    item = next(row for row in options.actionable if row.pk == line.pk)
    batch = returns.record(**submit(supervisor, case, outside, item))
    commit_checks()
    sent = batch.lines.get().sent
    assert batch.confirmed_client_id == case.client_id
    assert sent.destination.location_id == outside.pk and sent.previous_id == moved.pk
    remaining = return_selectors.options(supervisor, case.pk)
    assert len(remaining.owed) == 3 and item.pk not in [row.pk for row in remaining.owed]
    assert not ReportVersion.objects.exists()


def test_rerun_keeps_the_consultation_receipts_and_custody(cases):
    models = (Case, Consultation, SourceRevision, ReceiptLine, ReceiptRevision, CustodyEvent)
    before = {model: list(model.objects.order_by("pk").values()) for model in models}
    call_command("seed_demo", verbosity=0)
    assert {model: list(model.objects.order_by("pk").values()) for model in models} == before


def test_tissue_consultation_keeps_local_work_and_signs_to_ordering_site(
    cases, synthetic_pdf, client
):
    case = cases[TISSUE]
    bench = User.objects.get(username="demo_histotechnologist")
    pathologist = User.objects.get(username="demo_pathologist")
    dispatch = Dispatch.objects.get(case=case)
    detail = dispatch_selectors.detail(bench, case.pk, dispatch.pk)
    (out,) = (line for line in detail.lines if line.out)
    cabinet = next(place for place in detail.locations if place.code == "DEMO-CABINET")
    referral_returns.scan(
        actor=bench,
        case_id=case.pk,
        dispatch_id=dispatch.pk,
        line_id=out.pk,
        token=out.return_token,
        identifier=out.identifier,
        location_revision_id=cabinet.pk,
    )
    assert not dispatch_selectors.outstanding().filter(dispatch=dispatch).exists()
    remaining = Block.objects.filter(part__case=case, slides__isnull=True)
    assert remaining.count() == 2
    cut_slides(
        actor=bench,
        case_id=case.pk,
        cuts=[Cut(block_id, 1, 1) for block_id in remaining.values_list("pk", flat=True)],
        kind=SlideKind.INITIAL,
        stain=default_stain().pk,
    )
    slides = Slide.objects.filter(part__case=case).select_related("stain_revision")
    finish_demo_slides(bench, case.pk, slides)
    assert status_of(pathologist, case) == READY_FOR_REVIEW
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    save_diagnosis(
        actor=pathologist,
        case_id=case.pk,
        parts=list(case.parts.values_list("pk", flat=True)),
        text="Synthetic local interpretation for the two received containers.",
        expected_review=review_evidence(pathologist, case.pk),
    )
    issued = sign(pathologist, case, password=os.environ["DEMO_PASSWORD"])
    commit_checks()
    signed = version_content(pathologist, issued.number)
    assert signed["consultation"]["reference"] == TISSUE
    assert [
        row["identifier"] for part in signed["consultation"]["parts"] for row in part["items"]
    ] == [
        f"{case.number}-A",
        f"{case.number}-B",
    ]
    assert selectors.latest_source(pathologist, case.pk).diagnosis not in str(signed)
    assert "Demo container 1" not in str(signed)
    assert len(return_selectors.options(bench, case.pk).owed) == 2

    pdf_url = reverse("portal:download", args=[issued.number])
    client.force_login(User.objects.get(username="demo_client_site"))
    assert client.get(pdf_url).status_code == 404
    portal = User.objects.create_user(
        username="synthetic_referring_site",
        email="portal@reflab.example.invalid",
        client=case.client,
    )
    set_portal_access(
        actor=User.objects.get(username="demo_client_services"),
        user_id=portal.pk,
        expected_client_id=case.client_id,
        sites=[case.site],
    )
    client.force_login(portal)
    assert client.get(pdf_url).status_code == 200
