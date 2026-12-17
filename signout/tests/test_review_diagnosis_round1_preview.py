"""Independent checks of part attribution in the authorized report preview."""

import pytest
from django.test.html import parse_html
from django.urls import reverse

from histology.services import correct_grossing
from histology.tests.helpers import accession_case
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic case and staff fixtures
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic fixtures
from signout.tests.diagnosis_helpers import draft

pytestmark = pytest.mark.django_db


def descendants(node, tag):
    for child in node.children:
        if not isinstance(child, str):
            if child.name == tag:
                yield child
            yield from descendants(child, tag)


def diagnosis_panel(client, case):
    url = reverse("signout:preview", args=[case.pk])
    response = client.get(url)
    assert response.status_code == 200
    return next(
        panel
        for panel in descendants(parse_html(response.content.decode()), "section")
        if dict(panel.attributes).get("aria-labelledby") == "diagnosis-heading"
    )


def test_grouped_preview_distinguishes_which_part_a_line_of_gross_description_belongs_to(
    client, assistant, pathologist, mine, ids
):
    draft(pathologist, mine, ids, "One finding across the two parts.")
    client.force_login(pathologist)

    def preview_after_correction(revision, descriptions):
        for part_id, description in zip(ids, descriptions, strict=True):
            correct_grossing(
                actor=assistant,
                case_id=mine.pk,
                part_id=part_id,
                expected_revision=revision,
                reason="Correct specimen attribution in the synthetic example.",
                description=description,
                submission="none",
                tissue_kept=True,
                inking="",
                decalcification="",
            )
        return str(diagnosis_panel(client, mine))

    first = preview_after_correction(1, ["First line.\nMiddle line.", "Final line."])
    second = preview_after_correction(2, ["First line.", "Middle line.\nFinal line."])
    assert all(
        line in first and line in second for line in ("First line.", "Middle line.", "Final line.")
    )
    assert first != second, (
        "Moving the middle line from part A to part B leaves their entire rendered diagnosis "
        "panel identical, including the gross descriptions."
    )


def test_group_order_and_uncovered_letters_across_the_z_to_aa_boundary(
    client, accessioner, accession_args, supervisor, pathologist, punch, formalin
):
    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {"site_text": f"Example site {index + 1}", "procedure": punch, "fixative": formalin}
                for index in range(28)
            ]
        ),
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    part_ids = list(case.parts.order_by("sequence").values_list("pk", flat=True))
    # Group the two ends of the alphabet and the intervening parts independently.
    draft(pathologist, case, [part_ids[i] for i in (27, 0, 25)], "First, grouped interpretation.")
    draft(pathologist, case, part_ids[1:25], "Second, grouped interpretation.")
    client.force_login(supervisor)
    rendered = diagnosis_panel(client, case)
    headings = [str(node) for node in descendants(rendered, "h3")]
    assert len(headings) == 3
    assert "A, Z, AB:" in headings[0]
    assert "Example site 1" in headings[0] and "Example site 28" in headings[0]
    assert "B, C," in headings[1] and "Y:" in headings[1]
    assert "AA:" in headings[2]
    body = str(rendered)
    assert body.count("First, grouped interpretation.") == 1
    assert body.count("Second, grouped interpretation.") == 1
    assert "Sign-out will need a diagnosis for part AA." in body
