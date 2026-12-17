"""Independent fix verification, round 2 (W1, W2, W6, W7, W9): concurrent ordinary bench
operations on synthetic cases; each page drawn again after a save that did not go through agrees
with one reading (histology.redraw)."""

import re
from html import unescape

import pytest
from django.core.exceptions import ValidationError

from cases.status import status_of
from catalog.services import update_stain
from core.models import AuditEvent
from histology import microtomy_views, staining_views
from histology.checking import (
    handoffs,
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import SendBack, Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere, hidden
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)
REASON = "Review the example section."


def button(response, label):
    return (
        re.search(
            r"<button\b(?![^>]*\bdisabled\b)[^>]*>\s*" + re.escape(label) + r"\s*</button>",
            response.content.decode(),
        )
        is not None
    )


def main_text(response):
    body = response.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", body)).split())


def reject(actor, case, slide, replace=False):
    slide.refresh_from_db()
    return reject_slide(
        actor=actor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded example.",
        to_cut_again=replace,
    )


def cut(actor, case, block, first, stain):
    return cut_slides(
        actor=actor, case_id=case.pk, cuts=[Cut(block.pk, first, 1)], kind="level", stain=stain.pk
    )[0]


def hold(actor, case):
    return send_back(actor=actor, case_id=case.pk, reason=REASON, seen_handoffs=handoffs(case.pk))


def finish(actor, case, slide, method):
    args = {"actor": actor, "case_id": case.pk, "slides": [slide.pk]}
    if method == "reject":
        reject(actor, case, slide)
    else:
        record_stained(**args)
        record_checked(**args)


@pytest.mark.parametrize("first_reason", [REASON, ""])
@pytest.mark.parametrize(
    "sequence", ["cut-check", "cut-reject", "handoff-then-cut", "reject-replace"]
)
def test_a_redraw_that_showed_in_histology_requires_a_ready_reading_before_a_new_hold(
    client, case, ready, slide, blocks, he, pathologist, supervisor, first_reason, sequence
):
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    opened = hidden(client.get(address).context["form"])
    if sequence == "handoff-then-cut":
        earlier = hold(supervisor, case)
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=earlier.pk)
    if sequence == "reject-replace":
        reject(supervisor, case, slide, replace=True)
    else:
        extra = cut(supervisor, case, blocks[0], 2, he)
    retired = client.post(address, {**opened, "reason": first_reason})
    assert retired.status_code == 200
    assert retired.context["case"].status == "in_histology"
    assert not button(retired, "Send back to histology")
    fields = hidden(retired.context["form"])
    # Even an additional POST while the case is still in histology only returns a retired form.
    retry = client.post(address, {**fields, "reason": REASON})
    assert not button(retry, "Send back to histology")
    fields = hidden(retry.context["form"])
    if sequence == "reject-replace":
        extra = cut_again(
            actor=supervisor, case_id=case.pk, slide_id=slide.pk, first=2, stain=he.pk
        )
    finish(supervisor, case, extra, "reject" if sequence == "cut-reject" else "check")
    assert status_of(supervisor, case) == "ready_for_review"
    before = list(SendBack.objects.filter(case=case).values_list("pk", flat=True))
    events = AuditEvent.objects.filter(action="case.sent_back").count()
    client.post(address, {**fields, "reason": REASON})
    assert list(SendBack.objects.filter(case=case).values_list("pk", flat=True)) == before
    assert AuditEvent.objects.filter(action="case.sent_back").count() == events
    # A fresh page for the ready case permits one legitimate hold.
    fresh = client.get(address)
    assert button(fresh, "Send back to histology")
    assert (
        client.post(address, {**hidden(fresh.context["form"]), "reason": REASON}).status_code == 302
    )


@pytest.mark.parametrize("reason", ["", REASON])
def test_handoff_claim_survives_two_cycles_and_refreshed_ready_form_saves_once(
    client, case, ready, pathologist, supervisor, reason
):
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    opened = hidden(client.get(address).context["form"])
    for _ in range(2):
        earlier = hold(supervisor, case)
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=earlier.pk)
    first = client.post(address, {**opened, "reason": reason})
    assert first.context["case"].status == "ready_for_review"
    assert button(first, "Send back to histology")
    assert "marked ready again" in main_text(first)
    assert SendBack.objects.count() == 2
    assert first.context["form"]["reason"].value() == reason
    valid = {**hidden(first.context["form"]), "reason": REASON}
    assert client.post(address, valid).status_code == 302
    duplicate = client.post(address, valid)
    assert not button(duplicate, "Send back to histology")
    assert SendBack.objects.count() == 3
    assert AuditEvent.objects.filter(action="case.sent_back").count() == 3


def after_refusal(monkeypatch, module, name, colleague):
    service = getattr(module, name)

    def run(**kwargs):
        try:
            return service(**kwargs)
        except ValidationError:
            # The service has rolled back. Commit ordinary colleague work before the view rereads.
            commit_elsewhere(colleague)
            raise

    monkeypatch.setattr(module, name, run)


@pytest.mark.parametrize("sequence", ["slides-finished", "new-hold"])
def test_send_back_refusal_agrees_with_header_and_button_on_the_same_response(
    client, monkeypatch, pathologist, supervisor, case, ready, blocks, he, sequence
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = {**hidden(client.get(address).context["form"]), "reason": REASON}
    if sequence == "slides-finished":
        extra = cut(supervisor, case, blocks[0], 2, he)
        after_refusal(
            monkeypatch, staining_views, "send_back", lambda: reject(supervisor, case, extra)
        )
    else:
        previous = hold(supervisor, case)
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=previous.pk)
        after_refusal(monkeypatch, staining_views, "send_back", lambda: hold(supervisor, case))
    page = client.post(address, original)
    is_ready = status_of(supervisor, case) == "ready_for_review"
    assert page.context["ready"] == button(page, "Send back to histology") == is_ready
    assert page.context["form"]["reason"].value() == REASON
    text = main_text(page)
    if is_ready:
        assert "This case is not ready for review" not in text
    else:
        assert "and marked ready again by" not in text or "still there" in text


def test_retired_rejection_identifies_the_rejection_even_if_the_first_refusal_was_stale(
    client, monkeypatch, supervisor, histotechnologist, case, slide
):
    client.force_login(histotechnologist)
    address = url("reject", case.pk, slide.pk)
    data = {**hidden(client.get(address).context["form"]), "reason": REASON, "to_cut_again": "yes"}
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide.pk])
    after_refusal(
        monkeypatch, staining_views, "reject_slide", lambda: reject(supervisor, case, slide)
    )
    page = client.post(address, data)
    assert not button(page, "Reject slide")
    assert page.context["target"].rejected
    assert page.context["form"]["reason"].value() == REASON
    assert "it is now stained" not in main_text(page)
    assert (
        "rejected by" in main_text(page).lower()
        or "rejected already, by" in main_text(page).lower()
    )


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again"])
def test_current_slide_number_is_consistent_between_refusal_and_redrawn_form(
    client, monkeypatch, supervisor, histotechnologist, case, parts, blocks, slide, he, route
):
    client.force_login(histotechnologist)
    if route == "prepare":
        address = url(route, case.pk, parts[0].pk)
        source, initial, module, service = "A", 1, microtomy_views, "prepare_from_part"

        def advance(first):
            return prepare_from_part(
                actor=supervisor,
                case_id=case.pk,
                part_id=parts[0].pk,
                kind="touch",
                stain=he.pk,
                count=1,
                first=first,
            )
    else:
        source, initial = "A1", 2
        if route == "cut":
            address, module, service = (
                url(route, case.pk, blocks[0].pk),
                microtomy_views,
                "cut_slides",
            )
        else:
            reject(supervisor, case, slide, replace=True)
            address, module, service = url(route, case.pk, slide.pk), staining_views, "cut_again"

        def advance(first):
            return cut(supervisor, case, blocks[0], first, he)

    data = rendered_inputs(client.get(address).content.decode())
    assert data["first"] == str(initial)
    advance(initial)
    after_refusal(monkeypatch, module, service, lambda: advance(initial + 1))
    page = client.post(address, data)
    assert int(page.context["form"]["first"].value()) == initial + 2
    assert f"{source}-{initial + 2}" in main_text(page)
    assert f"its next slide is now {source}-{initial + 1}," not in main_text(page)


def test_completed_recut_names_the_replacement_after_an_unrelated_field_refusal(
    client, monkeypatch, supervisor, histotechnologist, case, slide, he
):
    reject(supervisor, case, slide, replace=True)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, slide.pk)
    data = rendered_inputs(client.get(address).content.decode())
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        name="Review routine stain",
        reason="Revised example.",
    )
    after_refusal(
        monkeypatch,
        staining_views,
        "cut_again",
        lambda: cut_again(
            actor=supervisor, case_id=case.pk, slide_id=slide.pk, first=2, stain=he.pk
        ),
    )
    page = client.post(address, data)
    assert not button(page, "Record the slide")
    assert page.context["target"].replaced_by == "A1-2"
    assert "A1-2" in main_text(page)
    assert "highlighted field" not in main_text(page)


@pytest.mark.parametrize("invalid", [False, True])
def test_first_cut_redraw_with_no_uncut_blocks_has_no_record_action(
    client, histotechnologist, supervisor, case, blocks, he, invalid
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    fields = rendered_inputs(client.get(address).content.decode())
    if invalid:
        fields["cut-0-count"] = ""
    commit_elsewhere(
        lambda: cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(b.pk, 1, 1) for b in blocks],
            kind="initial",
            stain=he.pk,
        )
    )
    answer = client.post(address, fields, follow=True)
    assert Slide.objects.count() == 2
    assert all(code in main_text(answer) for code in ("A1", "A2"))
    assert not button(answer, "Record slides")


@pytest.mark.parametrize("invalid", [False, True])
def test_withdrawal_before_post_preserves_the_operators_cut_entries(
    client, histotechnologist, supervisor, case, blocks, he, pas, invalid
):
    client.force_login(histotechnologist)
    address = url("cut", case.pk, blocks[0].pk)
    data = rendered_inputs(client.get(address).content.decode())
    data.update(count="" if invalid else "7", kind="deeper", stain=f"{pas.pk}.1")
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=blocks[0].pk,
        expected_revision=blocks[0].revision,
        reason="Empty example cassette.",
    )
    answer = client.post(address, data, follow=True)
    assert not Slide.objects.exists()
    assert not button(answer, "Record slides")
    assert "withdrawn" in main_text(answer).lower()
    form = answer.context.get("form")
    rendered = rendered_inputs(answer.content.decode())
    assert (
        form is not None
        and rendered.get("kind") == "deeper"
        and rendered.get("stain") == f"{pas.pk}.1"
    )
    assert rendered.get("count") == data["count"]


def test_first_cut_refusal_accounts_for_every_block_the_drawn_form_accepted(
    client, supervisor, histotechnologist, case, parts, blocks, he
):
    # Valid lab data: a part can have over 500 blocks, added in batches of at most 200.
    for first, count in [(3, 200), (203, 200), (403, 99)]:
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=first,
            blocks=["Synthetic section"] * count,
        )
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    page = client.get(address)
    data = rendered_inputs(page.content.decode())
    # A page that already explains the limit and only offers a supported batch is safe.
    if int(data["cut-TOTAL_FORMS"]) <= 500:
        assert "500" in main_text(page)
        return
    assert data["cut-500-count"] == "1"
    for index in range(1, 500):
        data[f"cut-{index}-count"] = "0"
    data["cut-500-count"] = "4"
    answer = client.post(address, data)
    assert not Slide.objects.exists()
    refreshed = rendered_inputs(answer.content.decode())
    if refreshed.get("cut-500-count") == "4":
        return
    # An explicit blocking limit is also an actionable refusal. A silently shortened
    # form must not record a partial batch as if all the operator's counts were retained.
    limit_errors = answer.context["counts"].non_form_errors() or answer.context["form"].errors
    if limit_errors and "500" in str(limit_errors):
        return
    if not button(answer, "Record slides"):
        assert "500" in main_text(answer) or "A501" in main_text(answer)
        return
    saved = client.post(address, refreshed)
    actual = list(
        Slide.objects.filter(part__case=case)
        .order_by("block__number", "number")
        .values_list("block__number", "number")
    )
    assert saved.status_code != 302 or actual == [(1, 1), (501, 1), (501, 2), (501, 3), (501, 4)], (
        refreshed.get("cut-TOTAL_FORMS"),
        limit_errors,
        actual,
    )
