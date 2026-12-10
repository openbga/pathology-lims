"""An earlier uncapped form can include a count that still needs correction on row 501."""

import re

import pytest
from django.core.exceptions import ValidationError

from histology.forms import BlockCountForm
from histology.models import Block, Slide
from histology.services import add_blocks
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("entry", ["2.5", "-3", "51", "04.0"])
def test_legacy_batch_keeps_or_identifies_a_nonzero_entry_that_needs_review(
    client,
    supervisor,
    case,
    parts,
    blocks,
    he,
    entry,
):
    for first, size in ((3, 200), (203, 200), (403, 99)):
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=first,
            blocks=["Example legacy cassette"] * size,
        )
    last = Block.objects.get(part=parts[0], number=501)
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    opened = client.get(address)
    assert re.search(r"<form[^>]+id=\"cut-case-form\"[^>]+novalidate", opened.content.decode())
    body = rendered_inputs(opened.content.decode())
    for i in range(1, 500):
        body[f"cut-{i}-count"] = "0"
    body.update(
        {
            "cut-TOTAL_FORMS": "501",
            "cut-INITIAL_FORMS": "501",
            "cut-500-block": str(last.pk),
            "cut-500-first": "1",
            "cut-500-count": entry,
        }
    )
    page = client.post(address, body)
    assert page.status_code == 200 and not Slide.objects.exists()
    try:
        requested = BlockCountForm.base_fields["count"].clean(entry)
    except ValidationError:
        requested = None
    data = rendered_inputs(page.content.decode())
    for row in page.context["counts"]:
        if str(row["block"].value()) == str(last.pk):
            assert str(row["count"].value()) == entry
            assert bool(row["count"].errors) == (requested is None)
            return
    explicit = main_text(page)
    entered = re.escape(entry)
    if re.search(rf"\bA501\b.{{0,60}}{entered}|{entered}.{{0,60}}\bA501\b", explicit):
        return
    replay = client.post(address, data)
    assert replay.status_code != 302 or (
        requested is not None and Slide.objects.filter(block=last).count() == requested
    ), (
        "The A501 entry disappeared before the next save.",
        entry,
        list(Slide.objects.values_list("block__number", "number")),
    )
