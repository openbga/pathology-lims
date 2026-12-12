"""Run and block reads keep the same query budget as the roster grows."""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext

from custody import evidence
from custody.tests.helpers import location, move
from histology.services import add_blocks
from processing import selectors, services
from processing.models import Run
from processing.tests.helpers import embed_args, end_args, scan, start

pytestmark = pytest.mark.django_db


def _reading(call, *args, **kwargs):
    with CaptureQueriesContext(connection) as queries:
        result = call(*args, **kwargs)
    sql = " ".join(query["sql"] for query in queries)
    for field in [
        "container_label",
        "birth_date",
        "family_name",
        "age_value",
        "clinical_history",
        "content_note",
        "patients_patient",
    ]:
        assert field not in sql
    return result, len(queries)


def test_order_by_case_part_and_numeric_block_and_batched_location_evidence(
    case, another_case, material, other_block, supervisor
):
    blocks = add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Example"] * 10,
    )
    bench = location(supervisor)
    move(supervisor, case, material.block, bench)
    move(supervisor, another_case, other_block, bench)
    selected = [other_block, blocks[-1], material.uncut, material.block]
    pk = start(supervisor, *selected)
    page = selectors.workspace(supervisor, run_id=pk)
    items = [row.item for row in page.rows]
    assert [item.identifier for item in items] == [
        f"{case.number}-A1",
        f"{case.number}-A2",
        f"{case.number}-A12",
        f"{another_case.number}-A1",
    ]
    heads, queries = _reading(evidence.individual_heads, items)
    assert queries == 1 and heads == {item.pk: evidence.station_heads([item]) for item in items}
    assert evidence.individual_heads([]) == {}
    assert all(row.token and row.embed_token for row in page.rows)
    assert page.next_id == page.rows[0].expected_id
    assert [
        block.identifier
        for block in selectors.available(supervisor).filter(identifier__icontains="-A1")
    ] == [
        f"{case.number}-A1",
        f"{case.number}-A10",
        f"{case.number}-A11",
        f"{case.number}-A12",
        f"{another_case.number}-A1",
    ]


def test_oversized_roster_loads_counts_attempts_and_history_in_batches(case, material, supervisor):
    location(supervisor)
    prior = start(supervisor, material.block)
    scan(supervisor, prior)
    services.end(**end_args(supervisor, prior))
    one = start(supervisor, material.block)
    scan(supervisor, one)
    small, detail_queries = _reading(selectors.workspace, supervisor, run_id=one)
    _, case_queries = _reading(selectors.case_blocks, supervisor, case.pk)
    assert small.counted == small.repeated == 1
    blocks = add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Synthetic block"] * 40,
    )
    large = start(supervisor, material.block, *blocks)
    for index in [0, 1, 2, 2, 3]:
        scan(supervisor, large, index)
    services.embed(**embed_args(supervisor, case, blocks[-1]))
    page, many = _reading(selectors.workspace, supervisor, run_id=large)
    rows, panel = _reading(selectors.case_blocks, supervisor, case.pk)
    assert detail_queries == many and panel == case_queries
    assert many <= 20 and panel <= 12
    assert (page.expected, page.counted, page.missing, page.repeated) == (41, 4, 37, 1)
    assert len(page.rows[0].other_runs) == 2 and len(page.attempts) == 5
    assert len(rows) == 42 and rows[blocks[-1].pk].embedded_at
    assert len(rows[material.block.pk].other_runs) == 3


def test_paged_runs_use_one_aggregate_and_no_unscoped_facts(material, supervisor, billing):
    assert not selectors.runs(supervisor).exists()
    pk = start(supervisor, material.block)
    scan(supervisor, pk)
    scan(supervisor, pk)
    services.end(**end_args(supervisor, pk))

    def page():
        return list(selectors.runs(supervisor)[:25])

    first, budget = _reading(page)
    assert first[0]["counted"] == 1 and first[0]["ended_at"]
    for _ in range(25):
        start(supervisor, material.uncut)
    full, queries = _reading(page)
    assert budget == queries <= 4 and len(full) == 25
    assert all(row["missing"] == 1 and not row["ended_at"] for row in full)
    assert selectors.runs(supervisor).filter(ended_at__isnull=True).count() == 25
    assert selectors.runs(supervisor).filter(operator__icontains=supervisor.username).count() == 26
    for invalid in [None, True, 2**63, pk + 1000]:
        with pytest.raises(Run.DoesNotExist):
            selectors.workspace(supervisor, run_id=invalid)
    with pytest.raises(PermissionDenied):
        selectors.ledger(billing, pk)


def test_sealing_an_existing_ledger_needs_no_case_details(case, material, supervisor):
    pk = start(supervisor, material.block, material.uncut)
    scan(supervisor, pk)
    fields = end_args(supervisor, pk)
    with CaptureQueriesContext(connection) as queries:
        services.end(**fields)
    sql = " ".join(query["sql"] for query in queries)
    assert "patient_id" not in sql and "case__number" not in sql
    assert "histology_block" not in sql and "cases_part" not in sql
    assert not any(
        'FROM "cases_case"' in query["sql"] and 'OF "cases_case"' in query["sql"]
        for query in queries
    )
