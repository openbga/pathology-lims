"""The review page's actions for a pathologist who also assigns cases."""

import pytest
from django.test.html import parse_html
from django.urls import reverse

from signout.services import assign_case
from signout.tests.diagnosis_helpers import draft

pytestmark = pytest.mark.django_db


def elements(node):
    for child in node.children:
        if not isinstance(child, str):
            yield child
            yield from elements(child)


@pytest.mark.parametrize("own", [False, True])
def test_review_header_keeps_extra_secondary_actions_in_more(
    client, make_user, supervisor, pathologist, ready_case, own
):
    actor = make_user("covering-supervisor", "supervisor", "pathologist")
    assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=actor if own else pathologist,
        seen=None,
    )
    client.force_login(actor)
    response = client.get(reverse("signout:case", args=[ready_case.pk]))
    assert response.status_code == 200
    header = next(
        node
        for node in elements(parse_html(response.content.decode()))
        if "vr-page-actions" in dict(node.attributes).get("class", "").split()
    )
    secondaries = [
        node
        for node in header.children
        if not isinstance(node, str)
        and "btn-outline-secondary" in dict(node.attributes).get("class", "").split()
    ]
    assert len(secondaries) <= 3, [str(node) for node in secondaries]


def test_a_destructive_action_names_the_draft_for_each_part(
    client, supervisor, pathologist, ready_case
):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist, seen=None)
    parts = list(ready_case.parts.order_by("sequence"))
    for part in parts:
        draft(pathologist, ready_case, [part.pk], f"Synthetic finding for part {part.designator}.")
    client.force_login(pathologist)
    response = client.get(reverse("signout:case", args=[ready_case.pk]))
    assert response.status_code == 200
    page = parse_html(response.content.decode())
    # Each Remove opens a confirmation (which has its own Remove button) instead of posting. Since
    # round 2 (D17) the opener is a link to the confirmation page, which the dialog opens over.
    buttons = [
        node for node in elements(page) if node.name in ("button", "a") and "Remove" in str(node)
    ]
    openers = [node for node in buttons if dict(node.attributes).get("data-bs-toggle") == "modal"]
    assert len(openers) == 2
    labels = [dict(node.attributes).get("aria-label") or str(node) for node in openers]
    assert len(set(labels)) == 2 and all("part" in label.lower() for label in labels), labels
    for opener, part in zip(openers, parts, strict=True):
        target = dict(opener.attributes)["data-bs-target"].removeprefix("#")
        dialog = next(node for node in elements(page) if dict(node.attributes).get("id") == target)
        (confirm,) = [
            node
            for node in elements(dialog)
            if node.name == "button" and dict(node.attributes).get("type") == "submit"
        ]
        assert f"Remove the diagnosis of part {part.designator}" in str(confirm), str(confirm)
