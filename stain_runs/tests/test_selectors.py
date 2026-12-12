"""A page of slides has one effective row per slide and a constant query budget."""

import pytest
from django.db import connection
from django.db.models import Count, Min, Q
from django.test.utils import CaptureQueriesContext

from cases.tests import issued
from cases.tests.test_corrections import details_of
from catalog.selectors import ahead_of_default
from catalog.services import create_priority
from custody.tests.helpers import location
from histology.microtomy import Cut, cut_slides
from histology.selectors import case_slides
from stain_runs import selectors
from stain_runs.models import Run
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db


def _reading(read, *args, **kwargs):
    with CaptureQueriesContext(connection) as queries:
        result = read(*args, **kwargs)
    sql = " ".join(query["sql"] for query in queries)
    for field in (
        "container_label",
        "clinical_history",
        "birth_date",
        "family_name",
        "patients_patient",
        "age_value",
        "content_note",
        "site_text",
        "rejected_reason",
        "submitter_reference",
    ):
        assert field not in sql
    return result, len(queries)


def test_only_active_candidates_with_their_original_revision(
    roster, case, another_case, material, supervisor
):
    slide, direct, other = roster
    rows, _ = _reading(lambda: list(selectors.available(supervisor)))
    assert {row.identifier for row in rows} == {
        f"{case.number}-A-2",
        f"{case.number}-A1-3",
        f"{another_case.number}-A1-1",
    }
    assert [row.pk for row in rows] == [direct.pk, slide.pk, other.pk]
    assert all(row.stain_revision_id == slide.stain_revision_id for row in rows)
    pk = start(supervisor, slide, direct, other)
    scan(supervisor, pk, direct)
    assert set(selectors.available(supervisor).values_list("pk", flat=True)) == {slide.pk, other.pk}
    issued.cancel_case(actor=supervisor, case_id=another_case.pk, reason="Duplicate.")
    assert selectors.available(supervisor).get().pk == slide.pk
    assert not selectors.case_controls(supervisor, another_case.pk)[other.pk].can_start
    assert not selectors.case_controls(supervisor, case.pk)[material.slide.pk].can_start
    for invalid in (True, None, 2**63, pk + 1):
        with pytest.raises(Run.DoesNotExist):
            selectors.workspace(supervisor, run_id=invalid)


def test_dashboard_projection_is_one_aggregate_and_each_failure_starts_a_new_wait(
    roster,
    case,
    another_case,
    supervisor,
):
    slide, direct, other = roster
    earlier = create_priority(actor=supervisor, code="URGENT", name="Urgent", position=1)
    issued.correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="Example priority.",
        **details_of(case, priority=earlier.pk),
    )
    pk = start(supervisor, *roster)
    for row in roster:
        scan(supervisor, pk, row)
    close(supervisor, pk, "unacceptable")
    one = selectors.workspace(supervisor, run_id=pk)
    again = start(supervisor, slide)
    scan(supervisor, again, slide)
    assert selectors.to_repeat(supervisor).count() == 2
    close(supervisor, again, "missing")
    newer = selectors.workspace(supervisor, run_id=again)
    waiting = selectors.to_repeat(supervisor)
    rows = list(waiting)
    assert len(rows) == 3
    assert {row["pk"] for row in rows[:2]} == {direct.pk, other.pk}
    assert rows[-1]["run_id"] == again and rows[-1]["ended_at"] == newer.ended_at
    assert rows[-1]["identifier"] == f"{case.number}-A1-3"
    assert all(row["stain_code"] == "ZZ1" and row["revision"] == 1 for row in rows)
    assert rows[0]["ended_at"] == one.ended_at
    values, queries = _reading(
        waiting.aggregate,
        count=Count("pk"),
        oldest=Min("ended_at"),
        ahead=Count("pk", filter=ahead_of_default("part__case__priority")),
        demonstration=Count("pk", filter=Q(is_demonstration=True)),
    )
    assert queries == 1 and values == dict(count=3, oldest=one.ended_at, ahead=2, demonstration=0)
    issued.cancel_case(actor=supervisor, case_id=another_case.pk, reason="Duplicate.")
    assert {row["pk"] for row in selectors.to_repeat(supervisor)} == {slide.pk, direct.pk}


def test_workspace_history_and_case_reads_scale_past_a_page(
    supervisor, roster, required_stain, case, material
):
    location(supervisor)
    single = start(supervisor, roster[0])
    scan(supervisor, single, roster[0])
    page, small = _reading(selectors.workspace, supervisor, run_id=single)
    _, few = _reading(selectors.case_controls, supervisor, case.pk)
    assert page.counted == 1 and page.locations
    close(supervisor, single, "missing")
    slides = cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 40)],
        kind="initial",
        stain=required_stain.pk,
    )
    pk = start(supervisor, roster[0], *slides)
    for slide in [roster[0], slides[0], slides[2], slides[-1], slides[-1]]:
        scan(supervisor, pk, slide)
    full, many = _reading(selectors.workspace, supervisor, run_id=pk)
    controls, large = _reading(selectors.case_controls, supervisor, case.pk)
    assert small == many <= 20 and few == large <= 12
    assert len(full.rows) == 41 and full.counted == 4 and len(full.attempts) == 5
    assert len(controls[roster[0].pk].history) == 2
    assert {row.item.identifier for row in full.rows if row.repeats} == {f"{case.number}-A2-40"}
    assert all(row.token and len(row.token) <= 512 for row in full.rows)
    assert len(case_slides(supervisor, case.pk)) == 45


def test_list_page_retains_counted_and_missing_counts_without_per_row_queries(roster, supervisor):
    slide, direct, _ = roster
    pk = start(supervisor, slide, direct)
    scan(supervisor, pk, slide)
    scan(supervisor, pk, slide)
    close(supervisor, pk, "missing")

    def page():
        return list(selectors.runs(supervisor)[:25])

    rows, small = _reading(page)
    assert rows[0]["counted"] == rows[0]["missing"] == 1
    assert rows[0]["stain_code"] == "ZZ1" and rows[0]["stain_name"] == "Example one"
    assert rows[0]["outcome"] == "missing"
    for _ in range(25):
        start(supervisor, direct)
    full, large = _reading(page)
    assert len(full) == 25 and small == large <= 4
    assert all(row["outcome"] == "" and row["missing"] == 1 for row in full)
    assert selectors.runs(supervisor).filter(ended_at__isnull=True).count() == 25
    assert selectors.runs(supervisor).filter(stain_code__icontains="ZZ").count() == 26
