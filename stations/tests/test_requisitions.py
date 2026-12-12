"""A hold permits label checks. Rejection preserves the material only as history."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.models import Case
from core.models import AuditEvent
from core.security_headers import DEFAULT_PERMISSIONS_POLICY
from histology.tests.test_staining_services import cut, reject
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, gross, raised
from requisitions.tests.test_concurrency import in_order
from stations import views
from stations.models import Inventory, Scan
from stations.selectors import workspace
from stations.services import SCANNED, start_inventory, verify
from stations.tests.helpers import scan, scan_args, start, target
from stations.tests.test_pages import content, reads, submit, url

pytestmark = pytest.mark.django_db


def test_checks_continue_through_holds_but_end_on_rejection(
    client, case, material, parts, supervisor, accessioner, reason
):
    client.force_login(supervisor)
    issue = raised(accessioner, case, reason, material.part)
    whole = raised(accessioner, case, reason)
    paths = [
        ("case", "grossing", material.part, "A"),
        ("case", "embedding", material.block, "A1"),
        ("slides", "microtomy", material.block, "A1"),
        ("slides", "microtomy", material.part, "A"),
        ("staining-case", "staining", material.slide, "A1-1"),
        ("staining-case", "staining", material.direct, "A-1"),
    ]

    def bench():
        return {
            route: content(client.get(reverse("histology:" + route, args=[case.pk])))
            for route in ("case", "slides", "staining-case")
        }

    held = bench()
    pending = {}
    for route, station, item, suffix in paths:
        path = url(case, station, item)
        assert f'href="{path}"' in held[route]
        page = client.get(path)
        label = f"{case.number}-{suffix}"
        assert "Match" in content(submit(client, path, page, label))
        pending[path] = (client.get(path), label)
    # A confirmed parent cannot authorize its child after the part is rejected either.
    scope = target(case, "microtomy", material.block)
    confirmed = scan(supervisor, scope, f"{case.number}-A1").confirmed
    child = scan_args(supervisor, scope, f"{case.number}-A1-1", confirmed)
    decided(accessioner, whole)
    decided(accessioner, issue, "reject", reviewed_material=True)
    after = bench()
    for route, station, item, _ in paths:
        path = url(case, station, item)
        assert path not in after[route]
        assert client.get(path).status_code == 404
        refused = submit(client, path, *pending[path])
        assert refused.status_code == 302 and refused.url == reverse("cases:detail", args=[case.pk])
        assert refused["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY and not reads(refused)
    assert verify(**child).outcome == "stale"
    assert Scan.objects.filter(outcome="stale").count() == len(pending) + 1
    assert Scan.objects.filter(outcome="matched").count() == len(pending) + 1
    assert url(case, "grossing", parts[1]) in after["case"]
    assert url(case, "microtomy", parts[1]) in after["slides"]
    assert scan(supervisor, target(case, "grossing", parts[1]), parts[1].label).outcome == "matched"

    # The original labels still lead to the historical items without authorizing checks.
    lookup = reverse("stations:scan")
    for suffix, route, item in (
        ("A", "cases:detail", material.part),
        ("A1", "histology:case", material.block),
        ("A1-1", "histology:slides", material.slide),
        ("A-1", "histology:slides", material.direct),
    ):
        found = submit(client, lookup, client.get(lookup), f"{case.number}-{suffix}")
        anchor = f"{item._meta.model_name}-{item.pk}"
        assert found.url == reverse(route, args=[case.pk], fragment=anchor)
        opened = client.get(found.url)
        assert f'id="{anchor}"' in content(opened) and reads(opened) == [str(case.pk)]


@pytest.mark.parametrize("sibling", [True, False])
def test_part_rejection_replaces_the_inventory_and_stops_its_recuts(
    case, material, parts, supervisor, accessioner, reason, sibling
):
    reject(supervisor, case, material.slide)
    if sibling:
        gross(supervisor, parts[1], ["Remaining block"])
        (live,) = cut(supervisor, case, parts[1].blocks.get())
    scope = target(case, "assembly")
    issue = raised(accessioner, case, reason, material.part)
    original = start(supervisor, case)
    assert scan(supervisor, scope, f"{case.number}-A-1").outcome == "matched"
    before = workspace(supervisor, **scope).assembly
    assert before.scanned == before.uncut == before.recuts == 1
    pending = scan_args(supervisor, scope, f"{case.number}-A-1")
    decided(accessioner, issue, "reject", reviewed_material=True)

    assert verify(**pending).outcome == "stale"
    with pytest.raises(ValidationError, match="inventory changed"):
        start_inventory(actor=supervisor, case_id=case.pk, token=before.start_token)
    after = workspace(supervisor, **scope)
    assert after.assembly.changed and not after.token
    assert after.assembly.scanned == after.assembly.uncut == after.assembly.recuts == 0
    assert (
        Scan.objects.get(inventory_id=original, outcome="matched").scanned_id == material.direct.pk
    )
    if sibling:
        assert [row.item.pk for row in after.assembly.rows] == [live.pk]
        assert start(supervisor, case) != original
        assert scan(supervisor, scope, f"{case.number}-A-1").outcome == "mismatch"
        assert scan(supervisor, scope, f"{case.number}-B1-1").outcome == "matched"
        assert workspace(supervisor, **scope).assembly.missing == 0
    else:
        assert not after.assembly.rows and not after.assembly.start_token
        assert Inventory.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("reject_first", [False, True])
def test_rejection_and_scan_wait_for_each_other(
    case, material, histotechnologist, accessioner, reason, terminal, reject_first
):
    issue = raised(accessioner, case, reason, None if terminal else material.part)
    rejection = partial(
        decide, **deciding(accessioner, issue, "reject", reviewed_material=True, cancel=terminal)
    )
    scope = target(case, "staining", material.direct)
    attempt = partial(verify, **scan_args(histotechnologist, scope, f"{case.number}-A-1"))
    if terminal and reject_first:
        assert in_order(rejection, attempt).code == "closed"
        assert not Scan.objects.exists() and not AuditEvent.objects.filter(action=SCANNED).exists()
    else:
        first, second = (rejection, attempt) if reject_first else (attempt, rejection)
        in_order(first, second, refusal=None)
        expected = "stale" if reject_first else "matched"
        assert Scan.objects.get().outcome == expected
        assert AuditEvent.objects.get(action=SCANNED).after["outcome"] == expected
    with pytest.raises(Case.DoesNotExist):
        workspace(histotechnologist, **scope)


def test_final_rejection_during_redraw_does_not_expose_a_mismatch(
    client, case, parts, material, another_case, supervisor, accessioner, reason, monkeypatch
):
    decided(accessioner, raised(accessioner, case, reason, parts[1]), "reject")
    issue = raised(accessioner, case, reason, material.part)
    client.force_login(supervisor)
    path = url(case, "grossing", material.part)
    page = client.get(path)
    display = views._display

    def close_after_render(*args, **kwargs):
        response = display(*args, **kwargs)
        decided(accessioner, issue, "reject", reviewed_material=True, cancel=True)
        return response

    monkeypatch.setattr(views, "_display", close_after_render)
    response = submit(client, path, page, another_case.number)
    assert response.status_code == 302 and response.url == reverse("cases:detail", args=[case.pk])
    assert response["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    assert not reads(response) and another_case.number.encode() not in response.content
    assert Scan.objects.get().outcome == "mismatch"
    # Including cancelled records in the redraw check must not broaden a new visit.
    unavailable = client.get(path)
    assert unavailable.status_code == 404 and not reads(unavailable)
