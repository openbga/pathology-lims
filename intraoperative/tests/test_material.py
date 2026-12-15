"""Effective block flags, historical links, disposition and custody on local items."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from cases.tests.test_correction_services import move
from cases.tests.test_correction_services import other_patient as other_patient
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block
from histology.services import add_blocks, withdraw_block
from intraoperative import selectors, services
from intraoperative.models import Kind, Outcome, Result
from intraoperative.tests.factories import conversation, correlation, receipt, result
from intraoperative.tests.test_domain import REASON, ready
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.diagnosis import review_evidence, save_diagnosis

pytestmark = pytest.mark.django_db


def corrected(actor, saved, **changes):
    case_id = saved.entry.case_id
    fields = {
        "actor": actor,
        "case_id": case_id,
        "kind": saved.kind,
        "entry_id": saved.entry_id,
        "received_at": saved.received_at,
        "received_by_id": saved.received_by_id,
        "reason": REASON,
        "seen": selectors.review(actor, case_id, "correct", saved.entry_id).seen,
    }
    return services.correct(**(fields | changes))


def voided(actor, saved, **changes):
    case_id = saved.entry.case_id
    fields = {
        "actor": actor,
        "case_id": case_id,
        "entry_id": saved.entry_id,
        "reason": REASON,
        "seen": selectors.review(actor, case_id, "void", saved.entry_id).seen,
    }
    return services.void(**(fields | changes))


def links(slide):
    return {"block_ids": [slide.block_id], "slide_ids": [slide.pk]}


@pytest.fixture
def two_blocks(slide_case, assistant, histotechnologist):
    case, first = slide_case
    add_blocks(
        actor=assistant,
        case_id=case.pk,
        part_id=first.part_id,
        first_number=2,
        blocks=["Second synthetic block."],
    )
    second = Block.objects.get(part_id=first.part_id, number=2)
    (later,) = cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(second.pk, 1, 1)], kind="unstained"
    )
    return case, first, later


def test_result_correction_reviews_the_dispatched_block_and_its_slide(
    client, two_blocks, signer, supervisor, outside
):
    case, first, second = two_blocks
    saved = receipt(signer, case, kind=Kind.FROZEN)
    prior = result(
        signer,
        saved,
        block_ids=[first.block_id, second.block_id],
        slide_ids=[first.pk, second.pk],
    )
    correlation(signer, prior)
    assert ready(case, signer)
    dispatch.send(**sending(supervisor, case, outside, second.block))
    assert not ready(case, signer)
    client.force_login(signer)
    url = reverse("intraoperative:result", args=[case.pk, saved.entry_id])
    shown = client.get(url)
    form = shown.context["form"]
    assert "no-store" in shown["Cache-Control"]
    assert not form["remove_unavailable"].value()
    assert form["remove_unavailable"].help_text.startswith("Block A2, Slide A2-1.")
    assert list(form.fields["block_ids"].choices) == [(first.block_id, "A1")]
    assert list(form.fields["slide_ids"].choices) == [(first.pk, "A1-1")]
    fields = {
        "seen": form["seen"].value(),
        "preliminary": "Revised synthetic wording.",
        "deferred": "no",
        "call_id": prior.call_id,
        "reason": REASON,
        **links(first),
    }
    refused = client.post(url, fields)
    assert saved.entry.results.count() == 1
    assert refused.context["form"].errors.keys() == {"remove_unavailable"}
    assert refused.context["form"]["preliminary"].value() == fields["preliminary"]
    assert refused.context["form"]["reason"].value() == REASON
    assert not ready(case, signer)

    for invalid in ("false", "yes", ["on", "on"]):
        invalid_post = client.post(url, {**fields, "remove_unavailable": invalid})
        assert "remove_unavailable" in invalid_post.context["form"].errors
    confirmed = {**fields, "remove_unavailable": "on"}
    forged = client.post(url, {**confirmed, "block_ids": [first.block_id, second.block_id]})
    assert "block_ids" in forged.context["form"].errors
    assert saved.entry.results.count() == 1
    history = client.post(url, confirmed, follow=True)
    assert history.redirect_chain and "no-store" in history["Cache-Control"]
    revised = saved.entry.results.get(revision=2)
    assert revised.supersedes == prior and revised.reason == REASON
    assert prior.materials.count() == prior.material_count == 4
    assert revised.material_count == 2
    assert revised.materials.get(block_id=first.block_id)
    assert revised.materials.get(slide_id=first.pk)
    for text in (prior.preliminary, revised.preliminary, REASON, "A2-1", "Out on a send-out"):
        assert text.encode() in history.content
    assert b"Correlation needs review" in history.content
    assert not ready(case, signer)
    correlation(signer, revised, reason=REASON)
    assert ready(case, signer)


def test_marker_requires_exact_receipt_and_result_heads(
    two_blocks, signer, supervisor, histotechnologist
):
    case, first, later = two_blocks
    second = later.block
    initial = receipt(signer, case, kind=Kind.FROZEN)
    reported = result(signer, initial, **links(first))
    correlation(signer, reported)
    assert ready(case, signer)
    assert selectors.frozen_block_ids(histotechnologist, case.pk) == {first.block_id}
    updated = corrected(supervisor, initial, received_by_id=supervisor.pk)
    assert not ready(case, signer)
    assert not selectors.frozen_block_ids(histotechnologist, case.pk)
    assert not selectors.history(signer, case.pk)[1][0]["current"]
    confirmed = result(signer, updated, call_id=reported.call_id, reason=REASON, **links(first))
    assert selectors.frozen_block_ids(histotechnologist, case.pk) == {first.block_id}
    correlation(signer, confirmed, reason=REASON)
    replaced = result(signer, updated, call_id=reported.call_id, reason=REASON, **links(later))
    assert not ready(case, signer)
    assert selectors.frozen_block_ids(supervisor, case.pk) == {second.pk}
    gross = corrected(signer, updated, kind=Kind.GROSS)
    assert not selectors.frozen_block_ids(supervisor, case.pk)
    removals = (f"block:{second.pk}", f"slide:{later.pk}")
    for attempted in ((), True, removals[:1], removals + removals, (f"block:{first.block_id}",)):
        with pytest.raises(ValidationError, match="exact unavailable links"):
            result(
                signer, gross, call_id=reported.call_id, reason=REASON, remove_unavailable=attempted
            )
    changed = result(
        signer, gross, call_id=reported.call_id, reason=REASON, remove_unavailable=removals
    )
    assert changed.supersedes == replaced
    history = selectors.history(signer, case.pk)[1][0]
    assert [len(row["materials"]) for row in history["results"]] == [2, 2, 2, 0]
    assert history["results"][0]["materials"][0]["identifier"] == "A1"
    assert history["results"][2]["materials"][1]["identifier"] == "A2-1"
    assert not ready(case, signer)
    with pytest.raises(PermissionDenied):
        voided(supervisor, gross)
    voided(signer, gross)
    assert ready(case, signer)


def test_marker_removed_on_void_and_independent_entries_are_retained(slide_case, signer):
    case, slide = slide_case
    first, second = (receipt(signer, case, kind=Kind.FROZEN) for _ in range(2))
    for received in (first, second):
        result(signer, received, **links(slide))
    voided(signer, first)
    assert selectors.frozen_block_ids(signer, case.pk) == {slide.block_id}
    voided(signer, second)
    assert not selectors.frozen_block_ids(signer, case.pk)
    assert Result.objects.count() == 2


def test_previous_patient_cannot_supply_facts_after_a_return(
    slide_case, signer, supervisor, patient, other_patient
):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    recorded = result(signer, saved, **links(slide))
    correlation(signer, recorded)
    move(supervisor, case, patient, other_patient)
    assert not ready(case, signer)
    assert not selectors.frozen_block_ids(signer, case.pk)
    move(supervisor, case, other_patient, patient)
    assert not selectors.frozen_block_ids(signer, case.pk)
    history = selectors.history(signer, case.pk)[1][0]
    assert history["earlier_scope"] and history["can_void"] and not history["current"]
    assert not any(history[f"can_{action}"] for action in ("result", "correct", "correlate"))
    second = receipt(signer, case)
    assert not selectors.review(signer, case.pk, "result", second.entry_id).calls
    with pytest.raises(ValidationError):
        result(signer, second, call_id=recorded.call_id)
    move(supervisor, case, patient, other_patient)
    resolved = voided(signer, saved)
    assert resolved.patient_id == other_patient.pk
    assert resolved.supersedes.patient_id == patient.pk
    assert selectors.history(signer, case.pk)[1][0]["earlier_scope"]


def test_local_frozen_selection_rejects_wrong_sources_and_preserves_rejections(
    slide_case, signer, histotechnologist, assistant, another_case, grossed, parts
):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    call = conversation(signer, case)
    extra = Block.objects.filter(part=parts[0]).first()
    (other,) = cut_slides(
        actor=histotechnologist,
        case_id=parts[0].case_id,
        cuts=[Cut(extra.pk, 1, 1)],
        kind="unstained",
    )
    add_blocks(
        actor=assistant,
        case_id=case.pk,
        part_id=slide.part_id,
        first_number=2,
        blocks=["Excluded example."],
    )
    retired = Block.objects.get(part_id=slide.part_id, number=2)
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=retired.pk, expected_revision=1, reason=REASON
    )
    for blocks, slides in (
        ([], []),
        ([slide.block_id], []),
        ([], [slide.pk]),
        ([slide.block_id, slide.block_id], [slide.pk]),
        ([slide.block_id], [slide.pk, slide.pk]),
        ([slide.block_id], [True]),
        ([retired.pk], [slide.pk]),
        ([extra.pk], [other.pk]),
    ):
        with pytest.raises(ValidationError):
            result(signer, saved, block_ids=blocks, slide_ids=slides, call_id=call.pk)
    assert not Result.objects.exists()
    original = result(signer, saved, call_id=call.pk, **links(slide))
    correlation(signer, original)
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason=REASON,
        to_cut_again=False,
    )
    assert not ready(case, signer)
    history = selectors.history(signer, case.pk)[1][0]
    assert history["result"]["materials"][1]["status"] == "Rejected"
    second = receipt(signer, case, kind=Kind.FROZEN)
    with pytest.raises(ValidationError):
        result(signer, second, call_id=call.pk, **links(slide))
    voided(signer, second)
    correlation(signer, original, reason=REASON)
    assert ready(case, signer)


def test_touch_only_direct_local_slides_and_deferral_without_material(
    drafted, signer, histotechnologist, he, parts
):
    def direct(part, first, kind):
        return prepare_from_part(
            actor=histotechnologist,
            case_id=drafted.pk,
            part_id=part.pk,
            first=first,
            count=1,
            kind=kind,
            stain=he.pk,
        )[0]

    slide = direct(parts[0], 1, "touch")
    wrong_kind = direct(parts[0], 2, "smear")
    wrong_part = direct(parts[1], 1, "touch")
    saved = receipt(signer, drafted, kind=Kind.TOUCH)
    call = conversation(signer, drafted)
    seen = selectors.review(signer, drafted.pk, "result", saved.entry_id)
    assert seen.blocks == []
    assert seen.slides == [{"pk": slide.pk, "block_id": None, "identifier": "A-1"}]
    for ids in ([], [wrong_kind.pk], [wrong_part.pk]):
        with pytest.raises(ValidationError):
            result(signer, saved, call_id=call.pk, slide_ids=ids)
    recorded = result(signer, saved, call_id=call.pk, slide_ids=[slide.pk])
    assert recorded.materials.get().slide == slide
    deferred = receipt(signer, drafted, kind=Kind.FROZEN)
    postponed = result(signer, deferred, deferred=True, preliminary="Synthetic deferral.")
    assert postponed.deferred and not postponed.materials.exists()
    gross = receipt(signer, drafted)
    with pytest.raises(ValidationError):
        result(signer, gross, call_id=call.pk, slide_ids=[slide.pk])


def test_rejected_part_requires_disposition_review_and_keeps_its_report(
    assigned, signer, accessioner, reason, parts
):
    saved = receipt(signer, assigned)
    reported = result(signer, saved)
    blocked = raised(accessioner, assigned, reason, part=parts[0])
    assert not selectors.history(signer, assigned.pk)[1][0]["can_result"]
    assert [item["pk"] for item in selectors.review(signer, assigned.pk, "receive").parts] == [
        parts[1].pk
    ]
    with pytest.raises(ValidationError):
        receipt(accessioner, assigned, parts[0])
    decision = decided(accessioner, blocked, "reject", reviewed_material=True)
    save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=[parts[1].pk],
        text="Example B",
        expected_review=review_evidence(signer, assigned.pk),
    )
    shown = selectors.review(signer, assigned.pk, "correlate", saved.entry_id)
    assert shown.diagnosis is None and shown.entry["rejected"]
    assert shown.entry["disposition"] == decision.disposition
    assert shown.entry["condition"] == decision.condition
    with pytest.raises(ValidationError):
        correlation(signer, reported)
    resolved = correlation(signer, reported, outcome=Outcome.DEFERRED)
    assert resolved.diagnosis_revision is None and resolved.result == reported
    assert ready(assigned, signer)


def test_custody_changes_require_review_even_after_return(
    slide_case, signer, supervisor, outside, inside
):
    case, slide = slide_case
    first = receipt(signer, case, kind=Kind.FROZEN)
    current = result(signer, first, **links(slide))
    correlation(signer, current)
    request = dispatch.send(**sending(supervisor, case, outside, slide))
    assert not ready(case, signer)
    shown = selectors.review(signer, case.pk, "result", first.entry_id)
    assert not shown.slides
    with pytest.raises(ValidationError):
        result(signer, first, reason=REASON, **links(slide))
    returns.scan(**scanning(supervisor, request, inside))
    assert not ready(case, signer)
    correlation(signer, current, reason=REASON)
    assert ready(case, signer)


def test_slide_removal_must_match_the_review_even_after_return(
    client, slide_case, histotechnologist, signer, supervisor, outside, inside
):
    case, first = slide_case
    (second,) = cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(first.block_id, 2, 1)], kind="unstained"
    )
    saved = receipt(signer, case, kind=Kind.FROZEN)
    prior = result(signer, saved, block_ids=[first.block_id], slide_ids=[first.pk, second.pk])
    client.force_login(signer)
    url = reverse("intraoperative:result", args=[case.pk, saved.entry_id])
    before = client.get(url).context["form"]
    assert "remove_unavailable" not in before.fields
    sent = dispatch.send(**sending(supervisor, case, outside, second))
    shown = client.get(url).context["form"]
    assert shown["remove_unavailable"].help_text.startswith("Slide A1-2.")
    assert list(shown.fields["slide_ids"].choices) == [(first.pk, "A1-1")]
    data = {
        "seen": shown["seen"].value(),
        "call_id": prior.call_id,
        "preliminary": "Updated synthetic wording.",
        "deferred": "no",
        "reason": REASON,
        **links(first),
    }
    assert "remove_unavailable" in client.post(url, data).context["form"].errors
    confirmed = {**data, "remove_unavailable": "on"}
    stale = client.post(url, {**confirmed, "seen": before["seen"].value()})
    assert "seen" not in stale.context["form"].fields
    assert b"This consultation or case changed" in stale.content
    returns.scan(**scanning(supervisor, sent, inside))
    returned = client.post(url, confirmed)
    assert b"This consultation or case changed" in returned.content
    assert returned.context["form"]["preliminary"].value() == data["preliminary"]
    assert returned.context["form"]["reason"].value() == REASON
    assert "seen" not in returned.context["form"].fields
    assert saved.entry.results.count() == 1
    with pytest.raises(ValidationError, match="changed"):
        result(
            signer,
            saved,
            call_id=prior.call_id,
            reason=REASON,
            seen=data["seen"],
            remove_unavailable=(f"slide:{second.pk}",),
            **links(first),
        )
    fresh = client.get(url).context["form"]
    assert "remove_unavailable" not in fresh.fields
    assert set(fresh["slide_ids"].value()) == {first.pk, second.pk}
    restored = {**data, "seen": fresh["seen"].value(), "slide_ids": [first.pk, second.pk]}
    assert client.post(url, restored).status_code == 302
    assert saved.entry.results.get(revision=2).material_count == 3


def test_deferred_result_cannot_silently_drop_its_only_slide(
    client, slide_case, histotechnologist, he, signer, supervisor, outside
):
    case, block_slide = slide_case
    (touch,) = prepare_from_part(
        actor=histotechnologist,
        case_id=case.pk,
        part_id=block_slide.part_id,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    saved = receipt(signer, case, kind=Kind.TOUCH)
    prior = result(signer, saved, slide_ids=[touch.pk], deferred=True)
    dispatch.send(**sending(supervisor, case, outside, touch))
    client.force_login(signer)
    url = reverse("intraoperative:result", args=[case.pk, saved.entry_id])
    form = client.get(url).context["form"]
    assert form["remove_unavailable"].help_text.startswith("Slide A-1.")
    fields = {
        "call_id": prior.call_id,
        "preliminary": "Corrected synthetic deferral.",
        "reason": REASON,
        "seen": form["seen"].value(),
    }
    with pytest.raises(ValidationError, match="exact unavailable links"):
        result(signer, saved, **fields, deferred=True)
    with pytest.raises(ValidationError, match="exact unavailable links"):
        result(signer, saved, **fields, deferred=True, remove_unavailable=(f"block:{touch.pk}",))
    data = {**fields, "deferred": "yes"}
    assert "remove_unavailable" in client.post(url, data).context["form"].errors
    assert saved.entry.results.count() == 1
    assert client.post(url, {**data, "remove_unavailable": "on"}).status_code == 302
    assert saved.entry.results.get(revision=2).material_count == 0
    assert prior.materials.get().slide_id == touch.pk


@pytest.mark.parametrize("changed_type", [False, True])
def test_rejected_part_keeps_its_reported_material_on_correction(
    client, assigned, signer, histotechnologist, he, accessioner, parts, reason, changed_type
):
    (touch,) = prepare_from_part(
        actor=histotechnologist,
        case_id=assigned.pk,
        part_id=parts[0].pk,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    saved = receipt(signer, assigned, kind=Kind.TOUCH)
    prior = result(signer, saved, slide_ids=[touch.pk])
    if changed_type:
        corrected(signer, saved, kind=Kind.GROSS)
    issue = raised(accessioner, assigned, reason, part=parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    client.force_login(signer)
    url = reverse("intraoperative:result", args=[assigned.pk, saved.entry_id])
    response = client.get(url)
    form = response.context["form"]
    assert "remove_unavailable" not in form.fields
    fields = {
        "seen": form["seen"].value(),
        "call_id": prior.call_id,
        "preliminary": "Corrected synthetic wording.",
        "reason": REASON,
        "deferred": "yes",
    }
    refused = client.post(url, {**fields, "remove_unavailable": "on"})
    assert b"Keep the reported material on a rejected part" in refused.content
    assert saved.entry.results.count() == 1
    if changed_type:
        for page in (response, refused):
            assert b"Reported material must stay linked" in page.content
            assert b"earlier result stays unchanged" in page.content
            assert b">Correct preliminary result</button>" not in page.content
        assert prior.materials.get().slide_id == touch.pk
        history = client.get(reverse("intraoperative:history", args=[assigned.pk]))
        assert (
            reverse("intraoperative:void", args=[assigned.pk, saved.entry_id])
            in history.content.decode()
        )
        return
    assert list(form.fields["slide_ids"].choices) == [(touch.pk, "A-1 (Part rejected)")]
    assert client.post(url, {**fields, "slide_ids": [touch.pk]}).status_code == 302
    assert saved.entry.results.get(revision=2).materials.get().slide_id == touch.pk
