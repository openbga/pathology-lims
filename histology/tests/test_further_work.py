"""Before sign-out an order gets a new audited slide and follows its replacements."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from cases.status import status_of
from cases.tests.issued import cancel_case
from catalog.selectors import current_revision
from catalog.services import create_reason, create_stain
from core.models import AccessKind, AccessRecord, AuditEvent
from custody.models import Action, CustodyEvent
from further_work import history, selectors, services
from further_work.models import Event, EventKind, Kind
from further_work.status import FURTHER_WORK, outstanding
from histology import microtomy, microtomy_views, staining_views
from histology.checking import handoffs, histology_work, record_checked, send_back
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import Block, SendBack, Slide, SlideKind
from histology.selectors import staining_queue
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_services import check, cut, done, reject, stain
from reports.tests import conftest as reports
from requisitions.tests.helpers import decided, gross, raised
from signout.services import assign_case
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db

fresh_limits = reports.fresh_limits
lab = reports.lab
signer = reports.signer
slide_case = reports.slide_case
blocks = bench.blocks
slide = bench.slide
ready = bench.ready


def place(actor, case, source, kind, stain=None):
    prefix = "block" if isinstance(source, Block) else "slide"
    return services.place(
        actor=actor,
        case_id=case.pk,
        token=selectors.options(actor, case.pk).token,
        source=f"{prefix}:{source.pk}",
        kind=kind,
        revision_id=current_revision(stain).pk if stain else None,
        reason="Example further work.",
    )


def review(actor, order, action):
    detail = selectors.detail(actor, order.case_id, order.pk)
    return dict(actor=actor, case_id=order.case_id, order_id=order.pk, token=detail.tokens[action])


def produce(actor, order):
    return services.produce(**review(actor, order, "produce")).slide


def cancel(actor, order):
    return services.cancel(**review(actor, order, "cancel"), reason="Example withdrawn.")


def steps(order):
    return list(order.events.order_by("sequence").values_list("kind", "slide_id"))


def test_mixed_batch_uses_new_numbers_and_returns_only_when_ordinary_slides_are_done(
    client, slide_case, signer, histotechnologist, he
):
    case, source = slide_case
    actor = histotechnologist
    level = place(signer, case, source.block, Kind.LEVEL, he)
    deeper = place(signer, case, source, Kind.DEEPER, he)
    recut = place(signer, case, source, Kind.RECUT, he)
    plain = place(signer, case, source.block, Kind.UNSTAINED)
    assert status_of(actor, case) == FURTHER_WORK
    assert not staining_queue(actor).exists()
    stale = review(actor, deeper, "produce")
    one = produce(actor, level)
    with pytest.raises(ValidationError, match="changed"):
        services.produce(**stale)
    two = produce(actor, deeper)
    three = produce(actor, recut)
    four = produce(actor, plain)
    assert [(s.number, s.kind) for s in (one, two, three, four)] == [
        (2, SlideKind.LEVEL),
        (3, SlideKind.DEEPER),
        (4, SlideKind.RECUT),
        (5, SlideKind.UNSTAINED),
    ]
    assert all(s.block == source.block and s.replaces_id is None for s in (one, two, three, four))
    assert four.stain_revision_id is None
    assert steps(plain) == [(EventKind.OUTPUT, four.pk), (EventKind.COMPLETED, four.pk)]
    assert outstanding().count() == 3
    assert AuditEvent.objects.filter(action="slide.cut", actor=actor).count() == 5
    (ordinary,) = cut(actor, case, source.block)
    stain(actor, case, one, two, three)
    client.force_login(actor)
    page = client.get(reverse("histology:staining-case", args=[case.pk]))
    assert [s.order.pk for s in page.context["to_check"]] == [level.pk, deeper.pk, recut.pk]
    assert page.context["to_stain"][0].order is None
    assert b"Example further work." not in page.content
    with pytest.raises(ValidationError):
        check(actor, case, two, ordinary)
    assert not Slide.objects.filter(pk=two.pk, checked_at__isnull=False).exists()
    assert steps(deeper) == [(EventKind.OUTPUT, two.pk)]
    check(actor, case, three, one, two)
    assert not outstanding().exists()
    assert status_of(actor, case) == IN_HISTOLOGY
    for order, made in ((level, one), (deeper, two), (recut, three)):
        assert steps(order) == [(EventKind.OUTPUT, made.pk), (EventKind.COMPLETED, made.pk)]
    assert not CustodyEvent.objects.filter(action=Action.CHECKED).exists()
    done(actor, case, ordinary)
    assert status_of(actor, case) == READY_FOR_REVIEW


@pytest.mark.parametrize("direct", [False, True])
def test_frozen_catalog_output_survives_retirement_rejection_and_another_replacement(
    client, slide_case, signer, histotechnologist, he, pas, supervisor, direct
):
    case, source = slide_case
    actor = histotechnologist
    if direct:
        (source,) = prepare_from_part(
            actor=actor,
            case_id=case.pk,
            part_id=source.part_id,
            kind=SlideKind.TOUCH,
            first=1,
            count=1,
            stain=he,
        )
        done(actor, case, source)
    order = place(signer, case, source, Kind.SPECIAL, pas)
    rename(supervisor, pas, "Revised catalog entry")
    retire(supervisor, pas)
    output = produce(actor, order)
    assert output.stain_revision_id == order.stain_revision_id
    assert output.block == source.block
    assert output.kind == (SlideKind.TOUCH if direct else SlideKind.INITIAL)
    done(actor, case, output)
    assert status_of(actor, case) == READY_FOR_REVIEW
    reject(actor, case, output, reason="Replacement requested.")
    assert status_of(actor, case) == FURTHER_WORK
    assert selectors.detail(actor, case.pk, order.pk).status == "Waiting for a recut"
    for wrong in (dict(stain=he), dict(stain=pas, stain_seen=2)):
        with pytest.raises(ValidationError, match="revision"):
            cut_again(actor=actor, case_id=case.pk, slide_id=output.pk, first=3, **wrong)
    client.force_login(actor)
    address = reverse("histology:cut-again", args=[case.pk, output.pk])
    page = client.get(address)
    data = rendered_inputs(page.content.decode())
    assert "ordered" in data and "stain" not in data
    assert b"revision 1" in page.content and b"Revised catalog entry" not in page.content
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_id=str(case.pk), request_ref=page.wsgi_request.request_id
    ).exists()
    for invalid in (
        dict(stain=f"{he.pk}.1"),
        dict(ordered=""),
        dict(ordered=["1", data["ordered"]]),
    ):
        assert client.post(address, data | invalid).status_code == 200
        assert not Slide.objects.filter(replaces=output).exists()
    client.force_login(supervisor)
    assert b"no longer matches" in client.post(address, data).content
    assert not Slide.objects.filter(replaces=output).exists()
    client.force_login(actor)
    assert client.post(address, data).status_code == 302
    replacement = Slide.objects.get(replaces=output)
    assert replacement.stain_revision_id == order.stain_revision_id
    assert replacement.kind == (SlideKind.TOUCH if direct else SlideKind.RECUT)
    reject(actor, case, replacement)
    last = cut_again(
        actor=actor, case_id=case.pk, slide_id=replacement.pk, first=4, stain=pas, stain_seen=1
    )
    assert last.replaces == replacement and last.stain_revision_id == order.stain_revision_id
    done(actor, case, last)
    assert status_of(actor, case) == READY_FOR_REVIEW
    assert steps(order) == [
        ("output", output.pk),
        ("completed", output.pk),
        ("rejected", output.pk),
        ("output", replacement.pk),
        ("rejected", replacement.pk),
        ("output", last.pk),
        ("completed", last.pk),
    ]
    assert order.events.get(kind="rejected", slide=output).reason == "Replacement requested."
    assert AuditEvent.objects.filter(action="slide.cut_again", actor=actor).count() == 2


def test_controlled_order_requires_a_counted_acceptable_repeat_and_keeps_scan_custody(
    slide_case, signer, supervisor, histotechnologist
):
    case, source = slide_case
    actor = histotechnologist
    choice = create_stain(
        actor=supervisor, code="ZZC", name="Example control", kind="special", needs_control=True
    )
    order = place(signer, case, source.block, Kind.SPECIAL, choice)
    made = produce(actor, order)
    stain(actor, case, made)

    def attempt():
        return record_checked(actor=actor, case_id=case.pk, slides=[made.pk], by_scan=True)

    with pytest.raises(ValidationError):
        attempt()
    first = start(actor, made)
    scan(actor, first, made)
    close(actor, first, "unacceptable")
    with pytest.raises(ValidationError):
        attempt()
    repeat = start(actor, made)
    scan(actor, repeat, made)
    with pytest.raises(ValidationError):
        attempt()
    assert steps(order) == [("output", made.pk)]
    assert not CustodyEvent.objects.filter(checked_slide=made).exists()
    close(actor, repeat)
    attempt()
    assert steps(order)[-1] == ("completed", made.pk)
    assert CustodyEvent.objects.get(checked_slide=made).handler == actor
    assert status_of(actor, case) == READY_FOR_REVIEW


def test_unsuccessful_order_audit_rolls_back_check_custody_and_events(
    slide_case, signer, histotechnologist, he, monkeypatch
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source.block, Kind.LEVEL, he)
    made = produce(actor, order)
    stain(actor, case, made)
    before = AuditEvent.objects.count()

    def fail(**kwargs):
        assert kwargs["action"] == "further_work.completed"
        raise RuntimeError("Example audit failure")

    monkeypatch.setattr(history, "record_event", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        record_checked(actor=actor, case_id=case.pk, slides=[made.pk], by_scan=True)
    made.refresh_from_db()
    assert made.checked_at is None and not CustodyEvent.objects.filter(checked_slide=made).exists()
    assert AuditEvent.objects.count() == before
    assert steps(order) == [("output", made.pk)]


def test_cancellation_removes_only_its_link_and_leaves_the_slide_pending(
    client, slide_case, signer, histotechnologist, he
):
    case, source = slide_case
    actor = histotechnologist
    one = place(signer, case, source.block, Kind.LEVEL, he)
    two = place(signer, case, source, Kind.RECUT, he)
    first = produce(actor, one)
    second = produce(actor, two)
    cancel(signer, one)
    client.force_login(actor)
    page = client.get(reverse("histology:staining-case", args=[case.pk]))
    ordinary, linked = page.context["to_stain"]
    assert ordinary.pk == first.pk and ordinary.order is None
    assert linked.pk == second.pk and linked.order.pk == two.pk
    done(actor, case, second)
    assert status_of(actor, case) == IN_HISTOLOGY
    done(actor, case, first)
    assert status_of(actor, case) == READY_FOR_REVIEW
    assert steps(one) == [("output", first.pk), ("cancelled", None)]


@pytest.mark.parametrize("during_save", [False, True])
def test_cancellation_refreshes_a_pinned_recut_and_leaves_the_ordinary_replacement_due(
    client, monkeypatch, slide_case, signer, histotechnologist, he, pas, during_save
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source.block, Kind.LEVEL, he)
    output = produce(actor, order)
    reject(actor, case, output)
    client.force_login(actor)
    url = reverse("histology:cut-again", args=[case.pk, output.pk])
    data = rendered_inputs(client.get(url).content.decode())

    def cancelled(**kwargs):
        cancel(signer, order)
        return cut_again(**kwargs)

    with monkeypatch.context() as patch:
        if during_save:
            patch.setattr(staining_views, "cut_again", cancelled)
        else:
            cancel(signer, order)
        page = client.post(url, data)
    assert page.status_code == 200 and b"no longer matches" in page.content
    assert not Slide.objects.filter(replaces=output).exists()
    assert status_of(actor, case) == IN_HISTOLOGY
    fresh = rendered_inputs(page.content.decode())
    assert "ordered" not in fresh and fresh["stain"] == f"{he.pk}.1"
    assert client.post(url, fresh | {"stain": f"{pas.pk}.1"}).status_code == 302
    replacement = Slide.objects.get(replaces=output)
    assert replacement.stain_revision.stain_id == pas.pk
    done(actor, case, replacement)
    assert status_of(actor, case) == READY_FOR_REVIEW
    assert steps(order) == [("output", output.pk), ("rejected", output.pk), ("cancelled", None)]


@pytest.mark.parametrize("cancel_first", [True, False])
def test_manual_return_is_independent_of_reopening_an_unstained_order(
    client, slide_case, signer, histotechnologist, cancel_first
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source.block, Kind.UNSTAINED)
    output = produce(actor, order)
    reject(actor, case, output)
    replacement = cut_again(actor=actor, case_id=case.pk, slide_id=output.pk, first=3)
    assert replacement.kind == SlideKind.UNSTAINED and replacement.stain_revision_id is None
    assert steps(order)[-1] == ("completed", replacement.pk)
    returned = send_back(
        actor=signer,
        case_id=case.pk,
        seen_handoffs=handoffs(case.pk),
        seen_work=histology_work(case.pk),
        reason="Example return.",
    )
    reject(actor, case, replacement, to_cut_again=False)
    assert selectors.detail(actor, case.pk, order.pk).status == "Output rejected"
    assert status_of(actor, case) == FURTHER_WORK
    if cancel_first:
        cancel(signer, order)
        assert status_of(actor, case) == IN_HISTOLOGY
    client.force_login(actor)
    page = client.get(reverse("histology:staining-case", args=[case.pk]))
    assert page.context["can_ready_again"]
    saved = client.post(
        reverse("histology:ready-again", args=[case.pk]), {"send_back": returned.pk}, follow=True
    )
    assert saved.status_code == 200
    if not cancel_first:
        assert b"The send-back was resolved." in saved.content
        assert status_of(actor, case) == FURTHER_WORK
        cancel(signer, order)
    assert status_of(actor, case) == READY_FOR_REVIEW


def test_order_then_cancellation_invalidates_both_return_and_signing_evidence(
    client, slide_case, signer, he
):
    case, source = slide_case
    client.force_login(signer)
    url = reverse("histology:send-back", args=[case.pk])
    form = rendered_inputs(client.get(url).content.decode())
    seen = reports.seen_by(signer, case)
    initial = histology_work(case.pk)
    order = place(signer, case, source, Kind.LEVEL, he)
    assert histology_work(case.pk) == initial + 1
    cancel(signer, order)
    assert status_of(signer, case) == READY_FOR_REVIEW
    assert histology_work(case.pk) == initial + 2
    with pytest.raises(ValidationError, match="changed since you opened it"):
        reports.sign(signer, case, seen=seen)
    assert reports.nothing_signed()
    refused = client.post(url, form | {"reason": "Example return."})
    assert refused.status_code == 200 and b"further work changed" in refused.content
    assert refused.context["form"]["reason"].value() == "Example return."
    assert not SendBack.objects.exists()
    fresh = rendered_inputs(refused.content.decode())
    assert int(fresh["seen_work"]) == initial + 2
    assert client.post(url, fresh | {"reason": "Example return."}).status_code == 302


def test_hold_allows_ordered_bench_work_but_rejected_part_stops_it(
    case, ready, slide, supervisor, accessioner, pathologist, histotechnologist, he
):
    actor = histotechnologist
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    reason = create_reason(actor=supervisor, code="FW", name="Example review")
    issue = raised(accessioner, case, reason, slide.part)
    order = place(pathologist, case, slide.block, Kind.LEVEL, he)
    due = place(pathologist, case, slide, Kind.UNSTAINED)
    made = produce(actor, order)
    stain(actor, case, made)
    stale = review(actor, due, "produce")
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError):
        services.produce(**stale)
    with pytest.raises(ValidationError, match="rejected part"):
        check(actor, case, made)
    assert steps(order) == [("output", made.pk)] and not steps(due)
    assert not outstanding().exists() and not staining_queue(actor).exists()
    assert status_of(actor, case) == READY_FOR_REVIEW


def test_source_loss_cannot_credit_ordinary_output_or_borrow_an_old_check(
    slide_case, signer, histotechnologist, he
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source, Kind.LEVEL, he)
    made = produce(actor, order)
    reject(actor, case, source, to_cut_again=False)
    done(actor, case, made)
    assert selectors.detail(actor, case.pk, order.pk).status == "Source rejected"
    assert steps(order) == [("output", made.pk)] and status_of(actor, case) == FURTHER_WORK
    cancel(signer, order)
    assert status_of(actor, case) == READY_FOR_REVIEW


@pytest.mark.parametrize("route", ["reject", "cut-again"])
def test_clock_refusal_keeps_the_form_and_explains_when_to_retry(
    client, monkeypatch, slide_case, signer, histotechnologist, route
):
    case, source = slide_case
    order = place(signer, case, source, Kind.UNSTAINED)
    output = produce(histotechnologist, order)
    if route == "cut-again":
        reject(histotechnologist, case, output)
    client.force_login(histotechnologist)
    url = reverse(f"histology:{route}", args=[case.pk, output.pk])
    fields = rendered_inputs(client.get(url).content.decode())
    if route == "reject":
        fields.update(reason="Example fold.", to_cut_again="yes")
    create = Event.objects.create

    def behind(**values):
        return create(**values, recorded_at=order.ordered_at)

    with monkeypatch.context() as patch:
        patch.setattr(Event.objects, "create", behind)
        refused = client.post(url, fields)
    assert refused.status_code == 200
    assert refused.context["form"].has_error("__all__", "time_order")
    assert b"The server clock is behind" in refused.content
    assert b"changed while you were saving" not in refused.content
    if route == "reject":
        assert refused.context["form"]["reason"].value() == fields["reason"]
    assert client.post(url, fields).status_code == 302


def test_rejection_refuses_a_new_or_cancelled_source_link_and_refreshes_its_warning(
    client, slide_case, signer, histotechnologist
):
    case, source = slide_case
    client.force_login(histotechnologist)
    url = reverse("histology:reject", args=[case.pk, source.pk])
    fields = rendered_inputs(client.get(url).content.decode())
    order = place(signer, case, source, Kind.UNSTAINED)
    for expected in (1, 0):
        response = client.post(url, fields | {"reason": "Example rejection.", "to_cut_again": "no"})
        assert response.status_code == 200
        assert response.context["source_count"] == expected
        assert (b"This slide is the source of" in response.content) == bool(expected)
        assert b"no longer matches" in response.content
        assert b"Check how rejection affects any open orders." in response.content
        assert response.context["form"]["reason"].value() == "Example rejection."
        source.refresh_from_db()
        assert not source.is_rejected
        fields = rendered_inputs(response.content.decode())
        if expected:
            cancel(signer, order)
    assert (
        client.post(
            url, fields | {"reason": "Example rejection.", "to_cut_again": "no"}
        ).status_code
        == 302
    )


@pytest.mark.parametrize("direct", [False, True])
def test_ordered_recut_is_still_available_with_an_empty_catalog(
    client, case, parts, supervisor, pathologist, histotechnologist, pas, direct, monkeypatch
):
    actor = histotechnologist
    gross(supervisor, parts[1])
    _, recorded = gross(supervisor, parts[0], [] if direct else ["Example block"])
    if direct:
        (source,) = prepare_from_part(
            actor=actor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="smear",
            stain=pas,
        )
        form = reverse("histology:prepare", args=[case.pk, parts[0].pk])
    else:
        (block,) = recorded
        (source,) = cut_slides(
            actor=actor,
            case_id=case.pk,
            cuts=[Cut(block.pk, 1, 1)],
            kind="initial",
            stain=pas,
        )
        form = reverse("histology:cut", args=[case.pk, block.pk])
    done(actor, case, source)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    order = place(pathologist, case, source, Kind.SPECIAL, pas)
    output = produce(actor, order)
    reject(actor, case, output)
    retire(supervisor, pas)
    client.force_login(actor)
    monkeypatch.setattr(microtomy_views, "MAX_SLIDE_NUMBER", 3)
    url = reverse("histology:cut-again", args=[case.pk, output.pk])
    for response in (client.get(form), client.post(form, {})):
        assert response.context["retired"]
        assert b"cut it again from Staining and checking" in response.content
        if not direct:
            assert f'href="{url}"'.encode() in response.content
    page = client.get(url)
    assert not page.context["retired"]
    fields = rendered_inputs(page.content.decode())
    assert client.post(url, fields).status_code == 302
    assert Slide.objects.get(replaces=output).stain_revision_id == order.stain_revision_id


def test_signed_ordered_slide_does_not_reopen_on_a_stale_rejection(
    client, slide_case, signer, histotechnologist
):
    case, source = slide_case
    order = place(signer, case, source.block, Kind.UNSTAINED)
    made = produce(histotechnologist, order)
    client.force_login(histotechnologist)
    url = reverse("histology:reject", args=[case.pk, made.pk])
    page = client.get(url)
    assert page.context["ordered_output"]
    data = rendered_inputs(page.content.decode())
    reports.sign(signer, case)
    assert (
        client.post(url, data | {"reason": "Example rejection.", "to_cut_again": "yes"}).status_code
        == 302
    )
    with pytest.raises(ValidationError, match="closed"):
        reject(histotechnologist, case, made)
    made.refresh_from_db()
    assert not made.is_rejected
    assert steps(order) == [("output", made.pk), ("completed", made.pk)]
    assert status_of(signer, case) == "signed_out"


def test_recut_reservation_applies_to_new_orders(
    slide_case, signer, histotechnologist, he, monkeypatch
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source.block, Kind.LEVEL, he)
    reject(actor, case, source)
    monkeypatch.setattr(microtomy, "MAX_SLIDE_NUMBER", 2)
    with pytest.raises(ValidationError, match="kept"):
        produce(actor, order)
    assert not steps(order)
    replacement = cut_again(actor=actor, case_id=case.pk, slide_id=source.pk, first=2, stain=he)
    assert replacement.number == 2
    with pytest.raises(ValidationError, match="at most"):
        produce(actor, order)
    assert not steps(order) and Slide.objects.count() == 2


def test_cut_and_check_recheck_role_and_case_before_any_change(
    client, slide_case, case, signer, supervisor, histotechnologist, he, accessioner
):
    target, source = slide_case
    actor = histotechnologist
    order = place(signer, target, source.block, Kind.LEVEL, he)
    pending = review(actor, order, "produce")
    actor.groups.clear()
    with pytest.raises(PermissionDenied):
        services.produce(**pending)
    made = produce(supervisor, order)
    with pytest.raises(PermissionDenied):
        check(signer, target, made)
    with pytest.raises(ValidationError):
        stain(supervisor, case, made)
    reject(supervisor, target, made)
    client.force_login(supervisor)
    assert client.get(reverse("histology:cut-again", args=[case.pk, made.pk])).status_code == 404
    url = reverse("histology:cut-again", args=[target.pk, made.pk])
    data = rendered_inputs(client.get(url).content.decode())
    client.force_login(signer)
    assert client.post(url, data).status_code == 403
    cancel_case(actor=accessioner, case_id=target.pk, reason="Example cancellation.")
    with pytest.raises(ValidationError, match="closed"):
        cut_again(actor=supervisor, case_id=target.pk, slide_id=made.pk, first=3, stain=he)
    assert not Slide.objects.filter(replaces=made).exists() and not outstanding().exists()


@pytest.mark.django_db(transaction=True)
def test_cancellation_and_check_allow_only_one_terminal_order_event(
    slide_case, signer, histotechnologist, he
):
    case, source = slide_case
    actor = histotechnologist
    order = place(signer, case, source, Kind.LEVEL, he)
    made = produce(actor, order)
    stain(actor, case, made)
    claim = review(signer, order, "cancel")
    checking, cancelling = bench.race(
        [
            bench.checker(actor, case, made),
            lambda: services.cancel(**claim, reason="Example cancellation."),
        ]
    )
    # A cancellation releases the slide to ordinary work. The actual check can still be recorded.
    assert checking[0] == "ok"
    last = ("cancelled", None) if cancelling[0] == "ok" else ("completed", made.pk)
    assert steps(order) == [("output", made.pk), last]
    assert status_of(actor, case) == READY_FOR_REVIEW
    assert (
        AuditEvent.objects.filter(
            action__in=["further_work.completed", "further_work.cancelled"]
        ).count()
        == 1
    )
