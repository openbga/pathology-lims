"""Control eligibility and history on a case or a selected group of slides."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from histology.microtomy import cut_again
from histology.models import Slide
from histology.tests.test_staining_services import check, reject
from stain_runs.selectors import case_controls, controls_for_slides
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db


def test_case_controls_read_the_slide_table_once(case, material, roster, supervisor):
    block_slide, direct, _ = roster
    with CaptureQueriesContext(connection) as queries:
        controls = case_controls(supervisor, case.pk)

    # A correlated lookup of the same slide can scan the source again per row
    # while still satisfying the page's query budget.
    table = connection.ops.quote_name(Slide._meta.db_table)
    sql = " ".join(query["sql"] for query in queries)
    assert sql.count(f"FROM {table}") + sql.count(f"JOIN {table}") == 1
    assert set(controls) == {material.slide.pk, material.direct.pk, block_slide.pk, direct.pk}
    for slide in (block_slide, direct):
        assert controls[slide.pk].blocked and controls[slide.pk].can_start
    for slide in (material.slide, material.direct):
        assert not controls[slide.pk].blocked and not controls[slide.pk].can_start


def test_inactive_slides_keep_history_and_a_replacement_needs_its_own_control(
    case, roster, required_stain, supervisor
):
    block_slide, direct, _ = roster
    run = start(supervisor, block_slide, direct)
    scan(supervisor, run, block_slide)
    scan(supervisor, run, direct)
    close(supervisor, run)
    check(supervisor, case, block_slide)
    reject(supervisor, case, direct)
    replacement = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=direct.pk, first=3, stain=required_stain.pk
    )

    selected = [block_slide.pk, direct.pk, replacement.pk]
    controls = controls_for_slides(supervisor, Slide.objects.filter(pk__in=selected))
    assert set(controls) == set(selected)
    for slide in (block_slide, direct):
        prior = controls[slide.pk]
        assert prior.latest.run_id == run
        assert not prior.blocked and not prior.can_start
    current = controls[replacement.pk]
    assert current.blocked and current.can_start and not current.history
