"""Ordering from registered sources uses the ordinary work ledger and assignment."""

from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from cases.status import status_of
from catalog.selectors import current_revision
from core.models import AuditEvent
from further_work import selectors, services
from further_work.models import Kind, Order, PanelOrder
from further_work.status import FURTHER_WORK, outstanding
from further_work.tests.test_panels import panel as panel
from histology.models import Block, Slide, SlideKind
from histology.status import READY_FOR_REVIEW
from histology.tests.conftest import he as he
from histology.tests.conftest import pas as pas
from histology.tests.test_further_work import cancel, place, produce
from histology.tests.test_staining_services import done, recut, reject
from signout.services import take_case

from .arrivals import consultation_args as consultation_args
from .arrivals import item
from .test_intake import commit_checks
from .test_material import arrive as arrive

pytestmark = pytest.mark.django_db


def test_eligible_sources_and_ordinary_resolution(
    arrive, pathologist, histotechnologist, he, supervisor, panel
):
    case = arrive(item("a", "block"), item("b", parent_key="a"), item("c"))
    bench = histotechnologist
    block = Block.objects.get()
    linked = block.slides.get()
    assert not selectors.options(pathologist, case.pk)
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    assert selectors.orderable_case(pathologist, case.pk)
    choices = selectors.options(pathologist, case.pk)
    assert not choices.panels
    assert [source.key for source in choices.sources] == [f"block:{block.pk}", f"slide:{linked.pk}"]
    fields = dict(
        actor=pathologist,
        token=choices.token,
        case_id=case.pk,
        source=f"slide:{linked.pk}",
        kind=Kind.RECUT,
        revision_id=current_revision(he).pk,
        reason="Example request.",
    )
    with pytest.raises((PermissionDenied, ValidationError)):
        services.place(**(fields | {"actor": supervisor}))
    first = services.place(**fields)
    assert services.place(**fields) == first
    assert first.slide_id == linked.pk and first.part_id == linked.part_id
    assert status_of(pathologist, case) == FURTHER_WORK
    assert AuditEvent.objects.filter(actor=pathologist, action="further_work.ordered").count() == 1
    second = place(pathologist, case, block, Kind.LEVEL, he)
    made = produce(bench, first)
    assert made.kind == SlideKind.RECUT and made.number == 2 and made.cut_by == bench
    assert made.block == block and not made.replaces_id and not hasattr(made, "receipt_line")
    done(bench, case, made)
    assert status_of(pathologist, case) == FURTHER_WORK
    cancel(pathologist, second)
    assert status_of(pathologist, case) == READY_FOR_REVIEW
    reject(bench, case, made)
    assert status_of(pathologist, case) == FURTHER_WORK
    replacement = recut(bench, case, made)
    assert replacement.replaces_id == made.pk and replacement.stain_revision == made.stain_revision
    done(bench, case, replacement)
    assert not outstanding().exists() and status_of(pathologist, case) == READY_FOR_REVIEW
    assert list(first.events.order_by("sequence").values_list("kind", flat=True)) == [
        "output",
        "completed",
        "rejected",
        "output",
        "completed",
    ]
    assert case.consultation.lines.count() == 3


def test_independent_received_slide_cannot_be_copied_as_local_output(
    arrive, pathologist, pas, client, panel
):
    case = arrive(item())
    independent = Slide.objects.get()
    assignment = take_case(actor=pathologist, case_id=case.pk, seen=None)
    assert status_of(pathologist, case) == READY_FOR_REVIEW
    assert not selectors.orderable_case(pathologist, case.pk)
    choices = selectors.options(pathologist, case.pk)
    assert not choices.sources and not choices.panels
    client.force_login(pathologist)
    response = client.get(reverse("further_work:order", args=[case.pk]))
    assert response.status_code == 200 and b"No available source" in response.content
    with pytest.raises(ValidationError):
        place(pathologist, case, independent, Kind.SPECIAL, pas)
    revision = current_revision(pas)
    with pytest.raises(IntegrityError, match="active source slide"), transaction.atomic():
        Order.objects.create(
            case=case,
            part=independent.part,
            sequence=1,
            slide=independent,
            ordered_by=pathologist,
            patient=case.patient,
            assignment=assignment,
            kind=Kind.SPECIAL,
            stain_revision=revision,
            checksum=revision.data_sha256,
            reason="Synthetic request.",
            submission_id=uuid4(),
        )
    assert not Order.objects.exists() and Slide.objects.count() == 1


def test_panel_sources_require_a_recorded_procedure_including_under_lock(
    arrive, pathologist, client, panel, punch, histotechnologist
):
    case = arrive(
        item("a", "block"),
        item("b", parent_key="a"),
        item("c", "block", 2),
        item("d", group=2, parent_key="c"),
        parts=[{}, {"procedure": punch}],
    )
    a, b = Block.objects.order_by("part__sequence")
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    client.force_login(pathologist)
    url = reverse("further_work:order-panel", args=[case.pk, panel.pk])
    opened = client.get(url)
    assert opened.status_code == 200
    form = opened.context["form"]
    assert [value for value, _ in form.fields["source"].widget.choices] == [
        "",
        f"block:{b.pk}",
        f"slide:{b.slides.get().pk}",
    ]
    fields = {"token": form["token"].value(), "reason": "Synthetic request."}
    refused = client.post(url, {**fields, "source": f"block:{a.pk}"})
    assert refused.status_code == 200 and not PanelOrder.objects.exists()
    assert not Order.objects.exists()
    valid = {**fields, "source": f"block:{b.pk}"}
    assert client.post(url, valid).status_code == 302
    assert client.post(url, valid).status_code == 302
    commit_checks()
    batch = PanelOrder.objects.get()
    assert batch.procedure == punch and batch.part == b.part and batch.orders.count() == 2
    assert status_of(pathologist, case) == FURTHER_WORK
    for order in batch.orders.all():
        assert order.block == b and order.stain_revision_id
        cancel(pathologist, order)
    assert status_of(histotechnologist, case) == READY_FOR_REVIEW
