"""Check damaged first-cut row names using a real browser's native form encoders."""

import re
from urllib.parse import urlencode

import pytest

from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round6_batch_rows import opened
from histology.tests.test_staining_review_round9_row_identity import assert_recorded

blocks = bench.blocks
URLENCODED = "application/x-www-form-urlencoded"
MULTIPART = "multipart/form-data"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "index",
    ["", "draft-row", "draft\trow", "draft\u2028row", "draft+%row", "draft\nrow", "draft\r\nrow"],
)
def test_other_noncanonical_index_text_preserves_the_quantity_in_a_urlencoded_post(
    client, histotechnologist, case, blocks, he, index
):
    address, data = opened(client, histotechnologist, case)
    for suffix in ("block", "first", "count"):
        data[f"cut-{index}-{suffix}"] = data.pop(f"cut-0-{suffix}")
    page = client.post(address, data=urlencode(data), content_type=URLENCODED)
    assert page.status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    assert page.wsgi_request.POST[f"cut-{index}-count"] == "2"
    errors = list(page.context["form"].non_field_errors())
    assert any("A1" in message and re.search(r"\b2\b", message) for message in errors)
    retry = rendered_inputs(page.content.decode())
    assert (retry["cut-0-count"], retry["cut-1-count"]) == ("0", "4")
    assert client.post(address, data=urlencode(retry), content_type=URLENCODED).status_code == 302
    assert_recorded(histotechnologist, blocks, (0, 4))
