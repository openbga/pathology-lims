"""Fresh single-output attempts on signed cases use only their own evidence."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction

from cases.status import status_of
from catalog.selectors import current_revision
from catalog.services import create_stain
from core.models import AuditEvent
from further_work import links, selectors, services
from further_work.models import Event, EventKind, Kind, Observation
from further_work.status import awaiting, outstanding
from histology.models import Slide
from reports.models import ReportVersion
from reports.stage import SIGNED_OUT
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import grant_sign_out, sign
from stain_runs.models import Outcome, Reaction

from .test_domain import action, placement

pytestmark = pytest.mark.django_db


@pytest.fixture
def issued(slide_case, signer, synthetic_pdf):
    case, slide = slide_case
    sign(signer, case)
    return case, slide, ReportVersion.objects.get()


def change(user, order, operation, **fields):
    return getattr(services, operation)(**action(user, order, operation), **fields)


def controlled_order(issued, signer, supervisor, kind=Kind.SPECIAL):
    case, slide, version = issued
    stain = create_stain(
        actor=supervisor, code="FW01", name="Example catalog entry", kind=kind, needs_control=True
    )
    order = services.place(
        **placement(
            case,
            slide,
            signer,
            target_id=version.pk,
            revision_id=current_revision(stain).pk,
            kind=kind,
        )
    )
    return order


def test_followup_preserves_signed_material_and_controls_addendum(
    issued, signer, histotechnologist, pathologist
):
    case, slide, target = issued
    before = list(Slide.objects.values())
    assert selectors.options(pathologist, case.pk) is None
    with pytest.raises(ValidationError):
        services.place(**placement(case, slide, signer))
    order = services.place(**placement(case, slide, signer, target_id=target.pk))
    assert order.assignment_id is None and order.target_id == target.pk
    assert status_of(signer, case) == SIGNED_OUT
    assert list(outstanding()) == [order]
    made = change(histotechnologist, order, "produce")
    assert made.slide_id is None and made.output_number == 1
    detail = selectors.detail(histotechnologist, case.pk, order.pk)
    assert detail.output == f"{case.number}-FWORK-1-1" and set(detail.tokens) == {"stain"}
    change(histotechnologist, order, "stain")
    done = change(histotechnologist, order, "check")
    assert done.kind == EventKind.COMPLETED and done.output_number == 1
    assert not outstanding().exists()
    assert awaiting().get().completion_id == done.pk
    detail = selectors.detail(signer, case.pk, order.pk)
    assert detail.completion_id == done.pk and detail.status == "Awaiting addendum"
    with pytest.raises(PermissionDenied):
        links.for_addendum(pathologist, case.pk, done.pk)
    colleague = grant_sign_out(pathologist)
    completion = links.for_addendum(colleague, case.pk, done.pk, lock=True)
    assert completion.current_target_id == target.pk
    assert completion.prefix == f"Further work {detail.number}, output {detail.output}\n"
    assert links.for_addendum(colleague, case.pk, made.pk) is None
    assert list(Slide.objects.values()) == before
    assert ReportVersion.objects.get().content_sha256 == target.content_sha256


def test_unstained_repeat_retains_earlier_completion(issued, signer, histotechnologist):
    case, slide, target = issued
    order = services.place(
        **placement(case, slide, signer, kind=Kind.UNSTAINED, revision_id=None, target_id=target.pk)
    )
    with (
        pytest.raises(IntegrityError, match="Complete the unstained output"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        Event.objects.create(
            order=order,
            patient_id=case.patient_id,
            sequence=1,
            actor=histotechnologist,
            output_number=1,
            kind=EventKind.OUTPUT,
        )
        cursor.execute("SET CONSTRAINTS further_unstained_complete IMMEDIATE")
    change(histotechnologist, order, "produce")
    was = awaiting().get().completion_id
    with pytest.raises(ValidationError):
        change(signer, order, "invalidate", reason=" ")
    change(signer, order, "invalidate", reason="Check a fresh output.")
    assert links.for_addendum(signer, case.pk, was) is None
    assert not awaiting().exists() and outstanding().get() == order
    detail = selectors.detail(histotechnologist, case.pk, order.pk)
    assert detail.next_output == f"{case.number}-FWORK-1-2"
    change(histotechnologist, order, "produce")
    now = awaiting().get().completion_id
    assert now != was and links.for_addendum(signer, case.pk, now).output == detail.next_output
    assert order.events.filter(kind=EventKind.COMPLETED).count() == 2


def test_run_repeats_bind_only_exact_identifier_and_latest_result(
    issued, signer, supervisor, histotechnologist
):
    case, slide, _ = issued
    order = controlled_order(issued, signer, supervisor)
    user = histotechnologist
    change(user, order, "produce")
    initial = selectors.detail(user, case.pk, order.pk)
    assert "check" not in initial.tokens
    cancel = action(signer, order, "cancel")
    with pytest.raises(ValidationError):
        change(user, order, "start", stainer="Example")
    change(user, order, "start", stainer="Example", fluorescent=False)
    with pytest.raises(ValidationError):
        services.cancel(**cancel, reason="Busy.")
    attempt = action(user, order, "scan")
    unknown = "UNRECOGNIZED-EXAMPLE"
    for invalid in ("", " ", "\0", "X" * 129):
        with pytest.raises(ValidationError):
            services.scan(**attempt, identifier=invalid)
    mismatch = services.scan(**attempt, identifier=unknown)
    assert mismatch.observation == Observation.MISMATCH and not mismatch.match_digest
    assert services.scan(**attempt, identifier=unknown) == mismatch
    with pytest.raises(ValidationError):
        services.scan(**attempt, identifier=initial.output)
    assert "end" not in selectors.detail(user, case.pk, order.pk).tokens
    assert (
        change(user, order, "scan", identifier=initial.source).observation == Observation.MISMATCH
    )
    match = change(user, order, "scan", identifier=initial.output)
    assert match.observation == Observation.MATCHED and len(match.match_digest) == 64
    repeat = change(user, order, "scan", identifier=initial.output)
    assert repeat.observation == Observation.ALREADY and repeat.run_id == match.run_id
    assert not selectors.detail(signer, case.pk, order.pk).tokens
    result = change(user, order, "end", reaction=Reaction.MISSING)
    assert result.outcome == Outcome.MISSING
    assert set(selectors.detail(user, case.pk, order.pk).tokens) == {"start"}
    change(user, order, "start", stainer="Second", fluorescent=True)
    change(user, order, "scan", identifier=initial.output)
    with pytest.raises(ValidationError):
        change(user, order, "end", reaction=Reaction.ACCEPTABLE, control_reference="Example")
    result = change(
        user,
        order,
        "end",
        positive=Reaction.ACCEPTABLE,
        negative=Reaction.UNACCEPTABLE,
        control_reference="Control B",
    )
    assert result.outcome == Outcome.UNACCEPTABLE
    change(user, order, "start", stainer="Third", fluorescent=False)
    change(user, order, "scan", identifier=initial.output)
    acceptable = change(
        user, order, "end", reaction=Reaction.ACCEPTABLE, control_reference="Control C"
    )
    assert acceptable.outcome == Outcome.ACCEPTABLE
    stale = action(user, order, "check")
    change(user, order, "start", stainer="Fourth", fluorescent=False)
    change(user, order, "scan", identifier=initial.output)
    with pytest.raises(ValidationError):
        services.check(**stale)
    change(user, order, "abandon", reason="Entered in error.")
    with pytest.raises(ValidationError):
        services.check(**stale)
    done = change(user, order, "check")
    assert done.output_number == 1 and awaiting().get().completion_id == done.pk
    assert order.events.filter(observation=Observation.MATCHED).count() == 4
    audit = list(
        AuditEvent.objects.filter(object_type="further_work.event").values("after", "reason")
    )
    assert "Control C" not in str(audit) and unknown not in str(audit)
    assert unknown not in str(list(order.events.values()))
    assert Slide.objects.get(pk=slide.pk).revision == slide.revision


def test_postgresql_refuses_forged_or_incomplete_evidence(
    issued, signer, supervisor, histotechnologist
):
    case, slide, _ = issued
    order = controlled_order(issued, signer, supervisor, Kind.IHC)
    user = histotechnologist
    change(user, order, "produce")

    def refused(kind, **kwargs):
        sequence = order.events.count() + 1
        with pytest.raises(IntegrityError), transaction.atomic():
            Event.objects.create(
                order=order,
                actor=user,
                sequence=sequence,
                patient_id=case.patient_id,
                kind=kind,
                output_number=1,
                **kwargs,
            )

    refused(EventKind.COMPLETED)
    refused(EventKind.OUTPUT)
    refused(EventKind.STARTED, stainer="Example", fluorescent=True)
    refused(EventKind.COMPLETED, slide=slide)
    change(user, order, "stain")
    refused(EventKind.COMPLETED)
    run = change(user, order, "start", stainer="Example")
    refused(EventKind.STARTED, stainer="Overlapping run")
    refused(EventKind.SCANNED, run=run, observation=Observation.MATCHED)
    refused(EventKind.SCANNED, run=run, observation=Observation.ALREADY)
    controls = dict(
        run=run,
        outcome=Outcome.ACCEPTABLE,
        control_reference="Example",
        positive=Reaction.ACCEPTABLE,
        negative=Reaction.ACCEPTABLE,
    )
    refused(EventKind.ENDED, **controls)
    detail = selectors.detail(user, case.pk, order.pk)
    change(user, order, "scan", identifier=detail.output)
    refused(EventKind.ENDED, **(controls | {"negative": Reaction.MISSING}))
    refused(EventKind.ENDED, **(controls | {"control_reference": ""}))
    refused(EventKind.ENDED, **controls, reaction=Reaction.MISSING)
    refused(EventKind.COMPLETED)
    change(
        user,
        order,
        "end",
        positive=Reaction.ACCEPTABLE,
        negative=Reaction.ACCEPTABLE,
        control_reference="Example",
    )
    refused(EventKind.ENDED, **controls)
    change(user, order, "check")
    refused(EventKind.COMPLETED)


def test_current_addendum_authority_required_after_review(issued, signer, pathologist):
    case, slide, target = issued
    order = services.place(**placement(case, slide, signer, target_id=target.pk))
    cancel = action(signer, order, "cancel")
    signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        services.cancel(**cancel, reason="Grant removed.")
    colleague = grant_sign_out(pathologist)
    event = change(colleague, order, "cancel", reason="No longer needed.")
    assert event.actor_id == colleague.pk and order.ordered_by_id == signer.pk


def test_run_without_controls_still_requires_a_match(issued, signer, histotechnologist, supervisor):
    case, slide, target = issued
    stain = create_stain(
        actor=supervisor,
        code="EX-S",
        name="Example optional run",
        kind=Kind.SPECIAL,
        needs_control=False,
    )
    order = services.place(
        **placement(
            case,
            slide,
            signer,
            kind=Kind.SPECIAL,
            revision_id=current_revision(stain).pk,
            target_id=target.pk,
        )
    )
    user = histotechnologist
    change(user, order, "produce")
    change(user, order, "start", stainer="Example")
    detail = selectors.detail(user, case.pk, order.pk)
    assert set(detail.tokens) == {"scan", "abandon"}
    change(user, order, "scan", identifier=detail.output)
    with pytest.raises(ValidationError):
        change(user, order, "end", reaction=Reaction.ACCEPTABLE, control_reference="Example")
    assert change(user, order, "end").outcome == Outcome.NOT_REQUIRED
    assert change(user, order, "check").pk == awaiting().get().completion_id
