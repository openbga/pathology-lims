"""One fresh slide and the real checking, rejection and replacement records."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from cases.status import status_of
from catalog.selectors import current_revision
from catalog.services import create_reason, update_stain
from further_work import history, links, selectors, services
from further_work.models import Event, EventKind, Kind
from further_work.status import FURTHER_WORK, outstanding
from histology.checking import histology_work
from histology.microtomy import cut_again, prepare_from_part
from histology.models import Block, Slide
from histology.status import READY_FOR_REVIEW
from histology.tests.test_staining_services import cut, done, reject
from reports.tests.conftest import *  # noqa: F403
from reports.tests.test_database import insert_version
from requisitions.tests.helpers import decided, gross, raised
from signout.services import assign_case

from .test_domain import action, placement

pytestmark = pytest.mark.django_db


def test_link_and_check_new_slide_within_real_service_savepoints(
    slide_case, signer, histotechnologist
):
    case, source = slide_case
    user = histotechnologist
    before = histology_work(case.pk)
    order = services.place(**placement(case, source, signer))
    assert histology_work(case.pk) == before + 1
    with pytest.raises(IntegrityError, match="outstanding further work"), transaction.atomic():
        insert_version(case, signer, at=timezone.now())
    with transaction.atomic():
        values = action(user, order, "produce")
        made = services.produce(**values)
        assert services.produce(**values) == made
        assert made.slide_id != source.pk and made.slide.replaces_id is None
        assert made.slide.number == 2 and made.slide.kind == "level"
    assert status_of(user, case) == FURTHER_WORK and made.order == order
    done(user, case, made.slide)
    assert order.events.get(kind=EventKind.COMPLETED).slide_id == made.slide_id
    assert status_of(user, case) == READY_FOR_REVIEW
    reject(user, case, made.slide)
    assert status_of(user, case) == FURTHER_WORK and outstanding().get() == order
    again = cut_again(
        actor=user,
        case_id=case.pk,
        slide_id=made.slide_id,
        first=3,
        stain=source.stain_revision.stain_id,
    )
    assert again.replaces_id == made.slide_id and again.kind == "recut"
    done(user, case, again)
    assert status_of(user, case) == READY_FOR_REVIEW
    assert list(order.events.order_by("sequence").values_list("kind", "slide_id")) == [
        ("output", made.slide_id),
        ("completed", made.slide_id),
        ("rejected", made.slide_id),
        ("output", again.pk),
        ("completed", again.pk),
    ]
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS further_slide_steps, further_slide_replacement IMMEDIATE")


def test_ordinary_later_slide_cannot_be_adopted_or_reuse_earlier_form(
    slide_case, signer, histotechnologist
):
    case, source = slide_case
    user = histotechnologist
    order = services.place(**placement(case, source, signer))
    stale = action(user, order, "produce")
    (existing,) = cut(user, case, source.block, kind="level")
    with pytest.raises(ValidationError):
        services.produce(**stale)
    with pytest.raises(IntegrityError, match="new slide"), transaction.atomic():
        Event.objects.create(
            order=order,
            sequence=1,
            kind=EventKind.OUTPUT,
            slide=existing,
            actor=user,
            patient_id=case.patient_id,
        )
    new = services.produce(**action(user, order, "produce"))
    assert new.slide.number == existing.number + 1
    reject(user, case, new.slide, to_cut_again=False)
    detail = selectors.detail(signer, case.pk, order.pk)
    assert detail.blocked and set(detail.tokens) == {"cancel"}
    services.cancel(**action(signer, order, "cancel"), reason="Output rejected.")
    assert not outstanding().exists() and status_of(user, case) != READY_FOR_REVIEW
    done(user, case, existing)
    assert status_of(user, case) == READY_FOR_REVIEW


def test_direct_output_and_recut_stay_on_retired_revision(
    slide_case, signer, histotechnologist, pas, supervisor
):
    case, slide = slide_case
    user = histotechnologist
    (source,) = prepare_from_part(
        actor=user,
        case_id=case.pk,
        part_id=slide.part_id,
        first=1,
        count=1,
        kind="smear",
        stain=slide.stain_revision.stain_id,
    )
    done(user, case, source)
    request = placement(case, slide, signer, source=f"slide:{source.pk}")
    with pytest.raises(ValidationError):
        services.place(**request)
    revision = current_revision(pas)
    order = services.place(**(request | {"kind": Kind.SPECIAL, "revision_id": revision.pk}))
    update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=pas.revision,
        is_active=False,
        reason="Retire the old example.",
    )
    event = services.produce(**action(user, order, "produce"))
    assert event.slide.kind == "smear" and event.slide.block_id is None
    assert event.slide.stain_revision_id == revision.pk
    reject(user, case, event.slide)
    assert links.pinned_revision(event.slide_id) == (True, revision)
    again = cut_again(actor=user, case_id=case.pk, slide_id=event.slide_id, first=3, stain=pas.pk)
    assert again.replaces_id == event.slide_id and again.stain_revision_id == revision.pk
    done(user, case, again)
    assert not outstanding().exists()


def test_automatic_unstained_completion_and_failure_roll_back_together(
    monkeypatch, slide_case, signer, histotechnologist
):
    case, source = slide_case
    order = services.place(**placement(case, source, signer, kind=Kind.UNSTAINED, revision_id=None))
    args = action(histotechnologist, order, "produce")
    record = history.record_event

    def fail_completion(**values):
        if values["action"] == "further_work.completed":
            raise RuntimeError("Audit unavailable.")
        return record(**values)

    with monkeypatch.context() as patch:
        patch.setattr(history, "record_event", fail_completion)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            services.produce(**args)
    assert Slide.objects.count() == 1 and not Event.objects.exists()
    output = services.produce(**args)
    assert output.slide.number == 2 and output.slide.kind == "unstained"
    assert order.events.get(kind=EventKind.COMPLETED).slide_id == output.slide_id
    assert status_of(signer, case) == READY_FOR_REVIEW


def test_rejected_part_stops_order_and_leaves_other_material_in_review(
    case, parts, signer, histotechnologist, he, assistant, supervisor, accessioner
):
    part, other = parts
    gross(assistant, part, ["Example"])
    gross(assistant, other)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    block = Block.objects.get(part=part)
    (source,) = cut(histotechnologist, case, block)
    done(histotechnologist, case, source)
    order = services.place(**placement(case, source, signer))
    args = action(histotechnologist, order, "produce")
    reason = create_reason(actor=supervisor, code="FWR", name="Example issue")
    issue = raised(accessioner, case, reason, part)
    decision = decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError):
        services.produce(**args)
    row = selectors.detail(signer, case.pk, order.pk)
    assert not row.outstanding and not row.tokens and row.rejection_id == decision.pk
    assert not outstanding().exists() and not order.events.exists()
    assert status_of(signer, case) == READY_FOR_REVIEW
