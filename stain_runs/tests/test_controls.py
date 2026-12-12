"""A run keeps its frozen revision and only the laboratory's explicit status fields."""

import pytest
from django.core.exceptions import ValidationError

from catalog.services import create_stain
from histology.checking import record_checked, record_stained
from histology.microtomy import Cut, cut_slides
from histology.tests.test_review_slides_round2 import edit
from stain_runs import selectors, services
from stain_runs.models import Result, Run
from stain_runs.tests.helpers import close, end_args, scan, start, start_args

pytestmark = pytest.mark.django_db


def _slide(supervisor, case, material, stain, first=1):
    return cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, first, 1)],
        kind="initial",
        stain=stain.pk,
    )[0]


def test_frozen_revision_survives_catalog_changes_and_retirement(
    case, material, supervisor, required_stain
):
    old = _slide(supervisor, case, material, required_stain)
    reviewed = start_args(supervisor, old)
    edit(supervisor, required_stain, needs_control=False, name="Example two")
    current = _slide(supervisor, case, material, required_stain, first=2)
    assert current.stain_revision_id != old.stain_revision_id
    with pytest.raises(ValidationError, match="same stain revision"):
        start_args(supervisor, old, current)
    edit(supervisor, required_stain, is_active=False)
    pk = services.start(**reviewed)
    page = selectors.workspace(supervisor, run_id=pk)
    assert page.stain.needs_control and page.stain.name == "Example one"
    assert page.stain.sequence == 1 and page.stain_revision_id == old.stain_revision_id
    assert page.checksum == old.stain_revision.data_sha256
    scan(supervisor, pk, old)
    close(supervisor, pk, "unacceptable")
    assert not selectors.case_controls(supervisor, case.pk)[current.pk].required
    record_stained(actor=supervisor, case_id=case.pk, slides=[current])
    record_checked(actor=supervisor, case_id=case.pk, slides=[current])
    with pytest.raises(ValidationError, match="not acceptable"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[old])
    pk = start(supervisor, old)
    scan(supervisor, pk, old)
    close(supervisor, pk)
    record_checked(actor=supervisor, case_id=case.pk, slides=[old])


@pytest.mark.parametrize("kind", ["special", "ish", "other", "routine"])
def test_explicit_non_ihc_declaration_and_single_status(case, material, supervisor, kind):
    stain = create_stain(
        actor=supervisor, code="ZZX", name="Example fluorescent", kind=kind, needs_control=True
    )
    slide = _slide(supervisor, case, material, stain)
    args = start_args(supervisor, slide)
    for invalid in [None, 0, 1, "no", "False"]:
        with pytest.raises(ValidationError, match="Yes or No"):
            services.start(**(args | {"fluorescent": invalid}))
    assert not Run.objects.exists()
    pk = services.start(**args)
    assert not selectors.workspace(supervisor, run_id=pk).paired
    scan(supervisor, pk, slide)
    args = end_args(supervisor, pk)
    for invalid in [
        {},
        {"reaction": "yes"},
        {"reaction": "acceptable"},
        {"reaction": "unacceptable"},
        {"reaction": "acceptable", "control_reference": " "},
        {"reaction": "missing", "control_reference": "ZZ", "positive": "acceptable"},
        {"positive": "acceptable", "negative": "acceptable", "control_reference": "ZZ"},
        {"reaction": "acceptable", "control_reference": "z" * 121},
        {"reaction": "acceptable", "control_reference": "z\x00"},
        {"reaction": "acceptable", "control_reference": True},
    ]:
        with pytest.raises(ValidationError):
            services.end(**(args | invalid))
    assert not Result.objects.exists()
    close(supervisor, pk, "missing")
    result = Result.objects.get()
    assert result.outcome == result.reaction == "missing"
    assert not result.control_reference and not result.positive and not result.negative


@pytest.mark.parametrize("kind,fluorescent", [("ihc", None), ("ish", True), ("special", True)])
def test_paired_fields_require_independent_statuses_and_preserve_mixed_results(
    case, material, supervisor, kind, fluorescent
):
    stain = create_stain(
        actor=supervisor, code="ZZX", name="Example paired", kind=kind, needs_control=True
    )
    slide = _slide(supervisor, case, material, stain)
    fields = start_args(supervisor, slide)
    if kind == "ihc":
        for invalid in [False, True]:
            with pytest.raises(ValidationError):
                services.start(**(fields | {"fluorescent": invalid}))
    for positive, negative, outcome in [
        ("acceptable", "unacceptable", "unacceptable"),
        ("missing", "unacceptable", "unacceptable"),
        ("missing", "missing", "missing"),
        ("missing", "acceptable", "missing"),
        ("acceptable", "acceptable", "acceptable"),
    ]:
        pk = services.start(**(start_args(supervisor, slide) | {"fluorescent": fluorescent}))
        assert selectors.workspace(supervisor, run_id=pk).paired
        scan(supervisor, pk, slide)
        reference = "" if positive == negative == "missing" else "ZZ-2"
        args = end_args(
            supervisor, pk, control_reference=reference, positive=positive, negative=negative
        )
        for change in [
            {"reaction": "acceptable"},
            {"positive": ""},
            {"negative": ""},
            {"negative": None},
            {"negative": "not_required"},
        ]:
            with pytest.raises(ValidationError):
                services.end(**(args | change))
        if reference:
            with pytest.raises(ValidationError):
                services.end(**(args | {"control_reference": ""}))
        services.end(**args)
        visit = selectors.case_controls(supervisor, case.pk)[slide.pk].latest
        assert (visit.positive, visit.negative, visit.outcome) == (positive, negative, outcome)
        assert visit.control_reference == reference and not visit.reaction
        if outcome != "acceptable":
            row = selectors.to_repeat(supervisor).get()
            assert row["run_id"] == pk and row["ended_at"] == visit.ended_at
            with pytest.raises(ValidationError):
                record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
    record_checked(actor=supervisor, case_id=case.pk, slides=[slide])


@pytest.mark.parametrize("kind", ["special", "ihc", "ish"])
def test_not_required_has_no_declaration_or_status_and_only_open_membership_blocks(
    case, material, supervisor, kind
):
    stain = create_stain(actor=supervisor, code="ZZX", name="Example plain", kind=kind)
    slide = _slide(supervisor, case, material, stain)
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide])
    fields = start_args(supervisor, slide)
    with pytest.raises(ValidationError):
        services.start(**(fields | {"fluorescent": False}))
    pk = services.start(**fields)
    assert not selectors.case_controls(supervisor, case.pk)[slide.pk].blocked
    scan(supervisor, pk, slide)
    with pytest.raises(ValidationError, match="still open"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
    args = end_args(supervisor, pk)
    for key in ["reaction", "positive", "negative", "control_reference"]:
        with pytest.raises(ValidationError):
            services.end(**(args | {key: "missing"}))
    services.end(**args)
    assert Result.objects.get().outcome == "not_required"
    assert not selectors.to_repeat(supervisor).exists()
    record_checked(actor=supervisor, case_id=case.pk, slides=[slide])
