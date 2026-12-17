"""Round-five first-cut row validation and recovery, using invented two-block cases."""

import pytest

from core.models import AuditEvent
from histology import forms, microtomy_views
from histology.models import Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import after_refusal, button, main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db


def opened(client, supervisor, case):
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data.update({"cut-0-count": "2", "cut-1-count": "4"})
    return address, data


@pytest.mark.parametrize("index", ["2", "same-names", "00"])
def test_a_block_named_twice_never_saves_one_of_two_conflicting_counts(
    client, supervisor, case, blocks, he, index
):
    address, data = opened(client, supervisor, case)
    if index == "same-names":
        # The transmitted row fields themselves repeat. Django's test client encodes repeated
        # values as separate controls with the same names, just as a browser's FormData does.
        for field in ("block", "first", "count"):
            key = f"cut-0-{field}"
            data[key] = [data[key], "7" if field == "count" else data[key]]
    else:
        if index == "2":
            data["cut-TOTAL_FORMS"] = data["cut-INITIAL_FORMS"] = "3"
        # Both labels name A1. "00" is an overlapping textual index that ROW_FIELD recognizes.
        for field in ("block", "first", "count"):
            data[f"cut-{index}-{field}"] = "7" if field == "count" else data[f"cut-0-{field}"]
    events = AuditEvent.objects.filter(action="slide.cut").count()
    page = client.post(address, data)
    assert (
        page.status_code,
        list(Slide.objects.values_list("block__number", "number")),
        AuditEvent.objects.filter(action="slide.cut").count() - events,
    ) == (200, [], 0)
    assert "incomplete or out of date" in main_text(page)


@pytest.mark.parametrize("lost_block", ["duplicate", "missing"])
def test_refused_first_cut_preserves_conflicting_or_unidentified_row_quantity(
    client, supervisor, case, blocks, he, lost_block
):
    address, data = opened(client, supervisor, case)
    if lost_block == "duplicate":
        data["cut-1-block"] = data["cut-0-block"]
    else:
        del data["cut-1-block"]
    before = AuditEvent.objects.filter(action="slide.cut").count()
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert "incomplete or out of date" in main_text(page)
    body = rendered_inputs(page.content.decode())
    counts = [body[f"cut-{i}-count"] for i in range(int(body["cut-TOTAL_FORMS"]))]
    # It is unsafe to guess a block for a damaged row. A visible notice may instead preserve
    # its quantity for the technician to reconcile.
    if "4" in counts or "4" in page.context["form"].non_field_errors().as_text():
        return
    second = client.post(address, body)
    assert (
        second.status_code != 302 or AuditEvent.objects.filter(action="slide.cut").count() == before
    ), (
        "The missing quantity was neither kept nor described. The corrected form recorded:",
        list(Slide.objects.values_list("block__number", "number")),
    )


@pytest.mark.parametrize("field_name", ["cut-MIN_NUM_FORMS", "cut-MAX_NUM_FORMS"])
def test_an_advisory_management_field_cannot_cause_a_silent_refusal(
    client, supervisor, case, blocks, he, field_name
):
    address, data = opened(client, supervisor, case)
    assert field_name in data
    data[field_name] = "unavailable"
    page = client.post(address, data)
    if page.status_code == 302:
        assert Slide.objects.filter(block=blocks[0]).count() == 2
        assert Slide.objects.filter(block=blocks[1]).count() == 4
        return
    assert page.status_code == 200 and not Slide.objects.exists()
    body = rendered_inputs(page.content.decode())
    assert [body["cut-0-count"], body["cut-1-count"]] == ["2", "4"]
    assert (
        page.context["form"].errors
        or page.context["counts"].total_error_count()
        or list(page.context["messages"])
    ), "The backend declined the batch and displayed an enabled, error-free form."


@pytest.mark.parametrize("missing", ["block", "first", "count"])
def test_correcting_a_missing_component_keeps_identifiable_ordinary_rows_and_saves_once(
    client, supervisor, case, blocks, he, missing
):
    address, data = opened(client, supervisor, case)
    del data[f"cut-1-{missing}"]
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    recovered = rendered_inputs(page.content.decode())
    assert recovered["cut-0-count"] == "2"
    assert recovered["cut-1-block"] == str(blocks[1].pk)
    recovered["cut-1-count"] = "4"
    assert client.post(address, recovered).status_code == 302
    assert [Slide.objects.filter(block=b).count() for b in blocks] == [2, 4]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("timing", ["during-validation", "after-refusal"])
def test_form_retired_during_post_keeps_only_actionable_information_until_a_new_row_is_chosen(
    client,
    monkeypatch,
    supervisor,
    case,
    parts,
    blocks,
    he,
    pas,
    timing,
):
    address, data = opened(client, supervisor, case)
    data["stain"] = f"{pas.pk}.1"
    data["cut-0-count"] = data["cut-1-count"] = "0"

    def colleague():
        for block in blocks:
            withdraw_block(
                actor=supervisor,
                case_id=case.pk,
                block_id=block.pk,
                expected_revision=block.revision,
                reason="Synthetic empty block.",
            )
        retire(supervisor, pas)

    if timing == "after-refusal":
        after_refusal(monkeypatch, microtomy_views, "cut_slides", colleague)
    else:
        data["cut-1-count"] = ""
        check = forms.CaseCutForm.is_valid

        def commit_during_validation(form):
            monkeypatch.setattr(forms.CaseCutForm, "is_valid", check)
            commit_elsewhere(colleague)
            return check(form)

        monkeypatch.setattr(forms.CaseCutForm, "is_valid", commit_during_validation)

    retired = client.post(address, data)
    assert retired.status_code == 200 and not button(retired, "Record slides")
    assert not retired.context["counts"].forms and not Slide.objects.exists()
    errors = retired.context["form"].non_field_errors().as_text()
    assert "No block" in errors and "PAS" in errors
    assert "Choose" not in errors and "Give how many" not in errors
    assert set(retired.context["form"].errors) == {"__all__"}

    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Another example cassette"],
    )
    renewed = client.post(address, rendered_inputs(retired.content.decode()))
    assert button(renewed, "Record slides") and not Slide.objects.exists()
    fresh = rendered_inputs(renewed.content.decode())
    assert fresh["cut-0-count"] == "0"
    fresh.update({"stain": f"{he.pk}.1", "cut-0-count": "3"})
    assert client.post(address, fresh).status_code == 302
    assert list(Slide.objects.order_by("number").values_list("block__number", "number")) == [
        (3, 1),
        (3, 2),
        (3, 3),
    ]
