"""Additional black-box and database checks for the December 9 staining fix verification."""

import re
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from cases.status import status_of
from catalog.services import update_stain
from core.audit import record_event
from core.models import AuditEvent
from histology import forms, staining_views
from histology.checking import (
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Block, SendBack, Slide
from histology.services import withdraw_block
from histology.tests import test_review_slides_round1 as earlier
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_staining_review import commit_elsewhere, hidden

blocks = bench.blocks
ready = bench.ready
slide = bench.slide
demo_case = earlier.demo_case
pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse("histology:" + name, args=args)


def open_hold(supervisor, case):
    return send_back(
        actor=supervisor, case_id=case.pk, reason="Review the section.", seen_handoffs=0
    )


@pytest.mark.parametrize("first_reason", ["Review the section.", ""])
def test_correction_from_an_open_handoff_does_not_reopen_it_after_resolution(
    client, pathologist, supervisor, histotechnologist, case, ready, first_reason
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = hidden(client.get(address).context["form"])
    current = open_hold(supervisor, case)
    refused = client.post(address, {**original, "reason": first_reason}, follow=True)
    assert refused.status_code == 200
    assert status_of(supervisor, case) == "in_histology"
    form = refused.context.get("form")
    if form is None or not form.is_bound or "reason" not in form.fields:
        return  # No stale form is being offered for another submission.
    fields = hidden(form)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=current.pk)
    client.post(address, {**fields, "reason": "Review the section."}, follow=True)
    assert list(SendBack.objects.values_list("pk", flat=True)) == [current.pk]
    assert status_of(supervisor, case) == "ready_for_review"


def test_validation_refusal_does_not_report_an_open_handoff_as_resolved(
    client, pathologist, supervisor, case, ready
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = hidden(client.get(address).context["form"])
    current = open_hold(supervisor, case)
    refused = client.post(address, {**original, "reason": ""}, follow=True)
    assert SendBack.objects.get(pk=current.pk).resolved_at is None
    assert "and marked ready again since the form was drawn" not in refused.content.decode()


def test_pre_upgrade_reason_form_does_not_invent_a_handoff(client, pathologist, case, ready):
    client.force_login(pathologist)
    # Before the fix, SendBackForm had reason as its only field.
    page = client.post(url("send-back", case.pk), {"reason": "Review the section."}, follow=True)
    assert not SendBack.objects.filter(case=case).exists()
    assert "and marked ready again since the form was drawn" not in page.content.decode()


def test_absent_history_count_mismatch_is_a_domain_validation_error(pathologist, case, ready):
    assert not SendBack.objects.filter(case=case).exists()
    with pytest.raises(ValidationError):
        send_back(actor=pathologist, case_id=case.pk, reason="Review the section.", seen_handoffs=1)
    assert not SendBack.objects.filter(case=case).exists()


def rename_and_cut(actor, case, block, stain):
    update_stain(
        actor=actor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        name="Review routine",
        reason="Revised example stain.",
    )
    cut_slides(
        actor=actor, case_id=case.pk, cuts=[Cut(block.pk, 1, 1)], kind="initial", stain=stain.pk
    )


def block_ids(response):
    return [int(row["block"].value()) for row in response.context["counts"].forms]


@pytest.mark.django_db(transaction=True)
def test_first_cuts_get_offers_blocks_and_stain_from_one_snapshot(
    client, monkeypatch, histotechnologist, supervisor, case, blocks, he
):
    client.force_login(histotechnologist)
    original = forms.stain_choices

    def choices():
        commit_elsewhere(lambda: rename_and_cut(supervisor, case, blocks[0], he))
        return original()

    monkeypatch.setattr(forms, "stain_choices", choices)
    page = client.get(url("cut-case", case.pk))
    actual = (block_ids(page), page.context["form"]["stain"].value())
    assert actual in [
        ([blocks[0].pk, blocks[1].pk], f"{he.pk}.1"),
        ([blocks[1].pk], f"{he.pk}.2"),
    ]


@pytest.mark.parametrize("invalid_field", [None, "kind", "cut-1-count"])
@pytest.mark.django_db(transaction=True)
def test_first_cuts_redraw_refreshes_block_rows_alongside_stain(
    client, histotechnologist, supervisor, case, blocks, he, invalid_field
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = earlier.rendered_inputs(client.get(address).content.decode())
    data.update({"kind": "level", "cut-1-count": "3", "stain": f"{he.pk}.1"})
    if invalid_field:
        data[invalid_field] = ""
    commit_elsewhere(lambda: rename_and_cut(supervisor, case, blocks[0], he))
    page = client.post(address, data)
    assert page.status_code == 200
    assert page.context["form"]["stain"].value() == f"{he.pk}.2"
    assert Slide.objects.filter(block_id=blocks[1].pk).count() == 0
    assert block_ids(page) == [blocks[1].pk]
    remaining = page.context["counts"].forms[0]
    assert remaining["count"].value() == ("" if invalid_field == "cut-1-count" else "3")


@pytest.mark.django_db(transaction=True)
def test_redraw_of_an_invalid_block_cut_identifies_a_concurrent_withdrawal(
    client, monkeypatch, histotechnologist, supervisor, case, blocks, he
):
    client.force_login(histotechnologist)
    address = url("cut", case.pk, blocks[0].pk)
    data = earlier.rendered_inputs(client.get(address).content.decode())
    data["count"] = ""
    original = forms.CutForm.is_valid
    changed = False

    def validate(form):
        nonlocal changed
        if not changed:
            changed = True

            def withdraw_and_rename():
                withdraw_block(
                    actor=supervisor,
                    case_id=case.pk,
                    block_id=blocks[0].pk,
                    expected_revision=blocks[0].revision,
                    reason="Empty example cassette.",
                )
                update_stain(
                    actor=supervisor,
                    stain_id=he.pk,
                    expected_revision=he.revision,
                    name="Review routine",
                    reason="Revised example stain.",
                )

            commit_elsewhere(withdraw_and_rename)
        return original(form)

    monkeypatch.setattr(forms.CutForm, "is_valid", validate)
    response = client.post(address, data, follow=True)
    # This response either explains the withdrawal or it still offers the block with the new stain.
    if response.context.get("submit_label") == "Record slides" and not response.context["retired"]:
        assert response.context["form"]["stain"].value() == f"{he.pk}.2"
    assert Block.objects.get(pk=blocks[0].pk).withdrawn_at
    assert not Slide.objects.filter(block=blocks[0]).exists()
    assert (
        "withdrawn"
        in response.content.decode().lower().split("<main", 1)[-1].split("</main>", 1)[0]
    )


@pytest.mark.parametrize("reason", ["", "Folded example."])
def test_rejection_form_stops_offering_a_step_a_colleague_already_recorded(
    client, supervisor, histotechnologist, case, slide, reason
):
    client.force_login(histotechnologist)
    address = url("reject", case.pk, slide.pk)
    fields = hidden(client.get(address).context["form"])
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Previously rejected example.",
        to_cut_again=False,
    )
    response = client.post(
        address, {**fields, "reason": reason, "to_cut_again": "yes"}, follow=True
    )
    slide.refresh_from_db()
    assert slide.rejected_by_id == supervisor.pk
    assert not slide.to_cut_again
    controls = re.findall(
        r"<button\b([^>]*)>\s*Reject slide\s*</button>", response.content.decode(), re.I
    )
    assert not any("disabled" not in attrs for attrs in controls), controls


@pytest.mark.django_db(transaction=True)
def test_completed_recut_stops_offering_a_number_to_write_on_another_slide(
    client, monkeypatch, histotechnologist, supervisor, case, slide, he
):
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded example.",
        to_cut_again=True,
    )
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, slide.pk)
    form = client.get(address).context["form"]
    data = {**hidden(form), "stain": form["stain"].value()}

    def cut_after_colleague(**kwargs):
        commit_elsewhere(lambda: cut_again(**{**kwargs, "actor": supervisor}))
        return cut_again(**kwargs)

    monkeypatch.setattr(staining_views, "cut_again", cut_after_colleague)
    page = client.post(address, data, follow=True)
    assert list(Slide.objects.filter(replaces=slide).values_list("number", flat=True)) == [2]
    main = page.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
    assert "A1-2" in main
    assert "A1-3" not in main


@pytest.mark.parametrize(
    "action",
    [
        "stained",
        "checked",
        "scan",
        "reject",
        "cut-again",
        "ready-again",
        "cut",
        "prepare",
        "already-rejected",
        "not-awaiting",
        "not-ready-for-send-back",
        "ready-already-resolved",
        "ready-incomplete",
        "case-already-cut",
        "block-withdrawn",
    ],
)
def test_demo_bench_notice_remains_identifiable_when_delivered_to_an_ordinary_case(
    client, histotechnologist, pathologist, case, slide, demo_case, he, action
):
    client.force_login(histotechnologist)
    sources = list(Block.objects.filter(part__case=demo_case).order_by("number"))
    kwargs = {"actor": histotechnologist, "case_id": demo_case.pk}
    targets = cut_slides(
        **kwargs,
        cuts=[Cut(b.pk, 1, 1) for b in (sources[:1] if action == "block-withdrawn" else sources)],
        kind="initial",
        stain=he.pk,
    )
    target = targets[0]
    ids = [s.pk for s in targets]
    if action in {"checked", "scan", "ready-again", "ready-already-resolved", "ready-incomplete"}:
        record_stained(**kwargs, slides=ids)
    if action in {"stained", "checked"}:
        address = url(action, demo_case.pk)
        data = {f"{action}-slides": [target.pk]}
    elif action == "scan":
        address, data = url(action, demo_case.pk), {"identifier": "A1-1"}
    elif action == "reject":
        address = url(action, demo_case.pk, target.pk)
        data = {
            **hidden(client.get(address).context["form"]),
            "reason": "Folded example.",
            "to_cut_again": "yes",
        }
    elif action == "cut-again":
        reject_slide(
            **kwargs,
            slide_id=target.pk,
            expected_revision=target.revision,
            reason="Folded example.",
            to_cut_again=True,
        )
        address = url(action, demo_case.pk, target.pk)
        form = client.get(address).context["form"]
        data = {**hidden(form), "stain": form["stain"].value()}
    elif action in {"cut", "prepare"}:
        target_id = sources[0].pk if action == "cut" else sources[0].part_id
        address = url(action, demo_case.pk, target_id)
        form = client.get(address).context["form"]
        data = {
            **hidden(form),
            "count": 1,
            "kind": form["kind"].value(),
            "stain": form["stain"].value(),
        }
    elif action in {"already-rejected", "not-awaiting"}:
        if action == "already-rejected":
            reject_slide(
                **kwargs,
                slide_id=target.pk,
                expected_revision=target.revision,
                reason="Folded example.",
                to_cut_again=False,
            )
        view = "reject" if action == "already-rejected" else "cut-again"
        address, data = url(view, demo_case.pk, target.pk), None
    elif action == "not-ready-for-send-back":
        client.force_login(pathologist)
        address, data = url("send-back", demo_case.pk), None
    elif action == "case-already-cut":
        address, data = url("cut-case", demo_case.pk), None
    elif action == "block-withdrawn":
        unused = sources[1]
        withdraw_block(
            actor=pathologist,
            case_id=demo_case.pk,
            block_id=unused.pk,
            expected_revision=unused.revision,
            reason="Empty demonstration cassette.",
        )
        address, data = url("cut", demo_case.pk, unused.pk), None
    else:
        record_checked(**kwargs, slides=ids)
        current = send_back(
            actor=pathologist, case_id=demo_case.pk, reason="Inspect example.", seen_handoffs=0
        )
        if action == "ready-already-resolved":
            mark_ready_again(**kwargs, send_back_id=current.pk)
        if action == "ready-incomplete":
            cut_slides(**kwargs, cuts=[Cut(sources[0].pk, 2, 1)], kind="level", stain=he.pk)
        address, data = url("ready-again", demo_case.pk), {"send_back": current.pk}
    response = client.get(address) if data is None else client.post(address, data)
    assert response.status_code == 302
    other = client.get(url("staining-case", case.pk))
    assert not other.context["case"].is_demonstration
    notices = [str(message) for message in other.context["messages"]]
    assert notices and any("demonstration" in msg.lower() for msg in notices), notices


@pytest.mark.parametrize("migration", ["0005_slide_staining", "0006_staining_database_rules"])
@pytest.mark.parametrize("action, should_refuse", [("slide.cut_again", True), ("slide.cut", False)])
def test_reverse_guards_distinguish_the_recut_event_from_legacy_cut(
    migration, action, should_refuse, supervisor
):
    with transaction.atomic():
        record_event(actor=supervisor, action=action, obj=Slide(pk=1), after={"slide": "A1-1"})
    assert AuditEvent.objects.filter(action=action).exists()
    guard = import_module(f"histology.migrations.{migration}").Migration.operations[-1]
    with connection.cursor() as cursor:
        if should_refuse:
            with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
                cursor.execute(guard.reverse_sql)
        else:
            cursor.execute(guard.reverse_sql)
