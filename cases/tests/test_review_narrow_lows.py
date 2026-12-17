# ruff: noqa: F811 - pytest requests the imported page fixtures by name.
"""Two lows of the narrow round (fix-verification-2.md), the review's reproductions adopted, with
the controls each signed-in operator was issued: an expired part form lists the container label
typed, as every other detail it does not apply (CC-27); without scripts, the return from Confirm
it is you opens the move's comparison again (CC-17). Synthetic data only."""

from time import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urljoin

import pytest
from django.core import signing
from django.test.html import parse_html
from django.urls import reverse

from cases import corrections
from cases.models import CaseCorrection
from cases.tests.conftest import PASSWORD
from cases.tests.test_correction_pages import case, other  # noqa: F401
from cases.tests.test_rendered_forms_across_staff_actions import controls, nodes
from core.models import AccessKind, AccessRecord, RevealConfirmationRule

pytestmark = pytest.mark.django_db


def test_expired_part_correction_identifies_each_edit_that_needs_reentry(
    client, case, viewer_accessioner
):
    client.force_login(viewer_accessioner)
    part = case.parts.get()
    path = reverse("cases:correct-part", args=[case.pk, part.pk])
    page = client.get(path)
    edits = controls(page)
    old_revision = part.revision
    old_label = part.container_label
    mine = "Invented replacement label at receipt"
    mine_site = "Invented corrected specimen site"
    edits.update(
        container_label=mine, site_text=mine_site, reason="Synthetic receipt was reviewed."
    )
    # Keep the issued form and the active session. Advance the signer's clock past a shift.
    future = time() + corrections.EVIDENCE_MAX_AGE + 60
    with patch.object(signing, "time", SimpleNamespace(time=lambda: future)):
        refused = client.post(path, edits)
    current = controls(refused)
    assert "opened too long ago" in refused.content.decode()
    part.refresh_from_db()
    assert part.revision == old_revision and not CaseCorrection.objects.filter(part=part).exists()
    assert current["site_text"] == part.site_text and current["container_label"] == old_label
    assert current["reason"] == edits["reason"]
    assert mine_site.encode() in refused.content
    assert mine.encode() in refused.content, "The expired form lost the label typed for review."


@pytest.mark.confirmation
def test_native_move_comparison_returns_from_reveal_to_the_selected_patient(
    client, case, other, supervisor
):
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    login = client.post(
        reverse("account_login"), {"login": supervisor.username, "password": PASSWORD}
    )
    assert login.status_code == 302
    path = reverse("cases:move", args=[case.pk])
    lookup = controls(client.get(path))
    lookup.update(patient_lookup=other.number, find="1")
    result = client.post(path, lookup, follow=True)
    choose = controls(result)
    assert choose.get("patient")
    compared = client.post(path, choose, follow=True)
    assert controls(compared)["step"] == "move" and other.number.encode() in compared.content
    # A native form sends a Referer corresponding to the last server navigation. It does not
    # execute app.js or follow a data attribute which is not a redirect or a clickable link.
    location = compared.wsgi_request.build_absolute_uri()
    dom = parse_html(compared.content.decode())
    scope = next(node for node in nodes(dom) if dict(node.attributes).get("id") == "move-to-name")
    button = next(node for node in nodes(scope) if node.name == "form")
    csrf = next(
        dict(node.attributes)["value"]
        for node in nodes(button)
        if dict(node.attributes).get("name") == "csrfmiddlewaretoken"
    )
    reveal = urljoin(location, dict(button.attributes)["action"])
    prompt = client.post(
        reveal, {"csrfmiddlewaretoken": csrf}, headers={"Referer": location}, follow=True
    )
    answer = controls(prompt)
    assert "confirm_password" in answer
    answer["confirm_password"] = PASSWORD
    returned = client.post(prompt.wsgi_request.path, answer, follow=True)
    assert not AccessRecord.objects.filter(account=supervisor, kind=AccessKind.REVEALED)
    assert controls(returned)["step"] == "move", "The native reveal returned to the blank finder."
    assert other.number.encode() in returned.content
