"""D07 (diagnosis review, fix verification): a refused dialog's part checkboxes and their
errors describe the choices the redraw offers. Copied from the reviewer's module. Synthetic data
only."""

import pytest
from django.test.html import parse_html
from django.urls import reverse

from signout import diagnosis_views
from signout.tests.conftest import *  # noqa: F403 - synthetic accounts and cases
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic fixtures
from signout.tests.diagnosis_helpers import draft, post_diagnosis, remove

pytestmark = pytest.mark.django_db
DIALOG = {"X-VR-Form": "1"}


def visit(response):
    assert response.status_code == 200
    return parse_html(response.content.decode())


def nodes(root, tag=None):
    for child in root.children:
        if isinstance(child, str):
            continue
        if tag is None or child.name == tag:
            yield child
        yield from nodes(child, tag)


def words(root):
    return " ".join(
        child if isinstance(child, str) else words(child) for child in root.children
    ).strip()


def find(root, key, value):
    return next(node for node in nodes(root) if dict(node.attributes).get(key) == value)


def url(route, case, saved=None):
    return reverse("signout:" + route, args=[case.pk] + ([saved.pk] if saved is not None else []))


def submitted(parts, revision, **changes):
    return {
        "revision": str(revision),
        "parts": parts,
        "text": "Synthetic finding.",
        "microscopic": "Synthetic features.",
        "comment": "Synthetic interpretation.",
        **changes,
    }


def form_on(page):
    return next(
        node
        for node in nodes(page, "form")
        if "vr-form" in dict(node.attributes).get("class", "").split()
    )


def browser_values(form):
    data = {}
    for node in nodes(form, "input"):
        attrs = dict(node.attributes)
        name = attrs.get("name")
        if not name or "disabled" in attrs:
            continue
        if attrs.get("type") == "checkbox":
            if "checked" in attrs:
                data.setdefault(name, []).append(attrs.get("value", "on"))
        elif name != "csrfmiddlewaretoken":
            data[name] = attrs.get("value", "")
    for node in nodes(form, "textarea"):
        data[dict(node.attributes)["name"]] = words(node)
    return data


@pytest.mark.parametrize("operation", ["claim", "release"])
def test_part_validation_describes_the_choices_returned_with_a_refused_dialog(
    client, pathologist, mine, ids, monkeypatch, operation
):
    client.force_login(pathologist)
    new = url("diagnosis-new", mine)
    opening = visit(client.get(new, headers=DIALOG))
    assert set(
        dict(node.attributes).get("value")
        for node in nodes(form_on(opening), "input")
        if dict(node.attributes).get("name") == "parts"
    ) == set(map(str, ids))
    earlier = draft(pathologist, mine, ids[:1]) if operation == "release" else None
    redraw = diagnosis_views._redraw

    def change_coverage_before_refresh(*args, **kwargs):
        if operation == "claim":
            draft(pathologist, mine, ids[:1])
        else:
            remove(pathologist, earlier)
        return redraw(*args, **kwargs)

    monkeypatch.setattr(diagnosis_views, "_redraw", change_coverage_before_refresh)
    response = post_diagnosis(client, new, submitted(ids, 0, text=""), headers=DIALOG)
    form = form_on(visit(response))
    controls = browser_values(form)
    assert controls["comment"] == "Synthetic interpretation."
    errors = response.context["form"].errors
    assert "text" in errors
    if operation == "claim":
        assert controls["parts"] == [str(ids[1])]
        assert "parts" in errors or any(
            "part a" in str(message).lower() for message in errors.get("__all__", [])
        ), "Part A disappeared from the selected parts without a coverage warning"
    else:
        assert controls["parts"] == list(map(str, ids))
        assert "parts" not in errors, (
            "The form rejects a now-available part it displays as a valid selected choice",
            errors,
        )
