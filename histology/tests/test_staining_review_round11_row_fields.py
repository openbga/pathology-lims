"""Row-name grammar and first-cut behavior for the string parser introduced in round 10."""

from itertools import product
from urllib.parse import urlencode

import pytest

from histology.microtomy_views import _canonical, _row_field
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round6_batch_rows import opened
from histology.tests.test_staining_review_round9_row_identity import assert_recorded

blocks = bench.blocks


def test_row_fields_keep_the_entire_index_and_require_both_separators():
    names = ("block", "first", "count")
    tokens = ("0", "-", "first", "cut-", "\n", "\r", "ß", "１", ".")
    indexes = {""}
    for length in (1, 2, 3):
        indexes.update("".join(parts) for parts in product(tokens, repeat=length))
    for index in indexes:
        for name in names:
            assert _row_field(f"cut-{index}-{name}") == (index, name)
    for key in (
        "cut-count",
        "cut-block",
        "cut-first",
        "cut--",
        "cut-TOTAL_FORMS",
        "uncut-1-block",
        "CUT-1-first",
        "cut-0-Count",
        "cut-0-count\n",
        "cut-0-block-",
        "cut-0-counts",
        "cut-0-first-extra",
        "count",
    ):
        assert _row_field(key) is None


def test_only_decimal_labels_the_form_writes_are_canonical_indexes():
    labels = {str(i) for i in range(10_000)}
    assert all(_canonical(label) for label in labels)
    specimens = (
        "",
        "00",
        "001",
        "0999",
        "0000",
        "10000",
        "-0",
        "+3",
        " 3",
        "3\n",
        "1.0",
        "3_2",
        "０",
        "٢",
        "²",
        "𝟙",
        "2٣",
        "3-4",
    )
    for raw in specimens:
        assert _canonical(raw) == (raw in labels)


@pytest.mark.django_db
@pytest.mark.parametrize("index", ["0", "1", "0-first", "TOTAL_FORMS", "１", "1\r\n-count"])
def test_urlencoded_rows_preserve_block_identity_counts_and_audit_on_replay(
    client, case, blocks, he, histotechnologist, index
):
    address, issued = opened(client, histotechnologist, case)
    # Send the rows in a different insertion order. In the canonical "1" case, swap both
    # indexes without changing which block each count names.
    data = {key: value for key, value in issued.items() if not key.startswith(("cut-0-", "cut-1-"))}
    for source, label in ((1, "0" if index == "1" else "1"), (0, index)):
        for field in ("count", "first", "block"):
            data[f"cut-{label}-{field}"] = issued[f"cut-{source}-{field}"]

    def send(values):
        return client.post(
            address, data=urlencode(values), content_type="application/x-www-form-urlencoded"
        )

    page = send(data)
    if index in ("0", "1"):
        assert page.status_code == 302
        assert_recorded(histotechnologist, blocks, (2, 4))
        return

    assert page.status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    messages = list(page.context["form"].non_field_errors())
    assert any("A1 (2)" in notice for notice in messages)
    assert not any("Not named by the form" in notice for notice in messages)
    retry = rendered_inputs(page.content.decode())
    assert [retry[f"cut-{i}-count"] for i in range(2)] == ["0", "4"]
    retry["cut-0-count"] = "3"
    assert send(retry).status_code == 302
    assert_recorded(histotechnologist, blocks, (3, 4))
