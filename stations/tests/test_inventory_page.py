"""The count is explicit, shared on the case, and tied to one reading of its slides."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from cases.closing import CLOSED_PAGE, CLOSED_POST
from cases.tests import issued
from cases.tests.test_corrections import details_of
from core.models import AuditEvent
from core.security_headers import DEFAULT_PERMISSIONS_POLICY
from histology.checking import record_stained, reject_slide
from reports.tests.conftest import sign
from stations import services
from stations.models import Inventory, Scan
from stations.tests.helpers import start
from stations.tests.test_pages import content, reads, start_data, submit, token, url

pytestmark = pytest.mark.django_db


def test_inventory_counts_once_shows_attribution_and_requires_an_explicit_restart(
    client, case, material, histotechnologist, supervisor
):
    client.force_login(histotechnologist)
    path = url(case, "assembly")
    first = client.get(path)
    html = content(first)
    assert "Start inventory" in html and "Verify identifier" not in html
    assert f"{case.number}-A1-1" in html and f"{case.number}-A-1" in html
    assert f"{case.number}-A1-2" not in html
    assert "1 block without slides" in html
    data = start_data(first)
    for _ in range(2):
        assert client.post(path, data).url == path
    assert Inventory.objects.get().actor == histotechnologist
    page = client.get(path)
    assert "0 of 2 slides scanned" in content(page)
    assert "Inventory started by histo" in content(page)
    before = start_data(page)
    one = submit(client, path, page, f"{case.number}-A-1")
    assert "1 of 2 slides scanned" in content(one) and "1 missing" in content(one)
    assert "<td>histo</td>" in content(one)
    repeated = submit(client, path, one, f"{case.number}-A-1")
    assert "Already scanned" in content(repeated)
    assert "1 of 2 slides scanned" in content(repeated)
    stale = client.post(path, before)
    assert "form is out of date" in content(stale) and "1 missing" in content(stale)
    assert Inventory.objects.count() == 1
    client.force_login(supervisor)
    two = submit(client, path, client.get(path), f"{case.number}-A1-1")
    html = content(two)
    assert "2 of 2 slides scanned" in html and "0 missing" in html
    assert "<td>histo</td>" in html and "<td>super</td>" in html
    assert "Ready for review" not in html and "Case assembled" not in html
    assert "Start new inventory" in html
    assert client.post(path, start_data(two)).url == path
    assert "0 of 2 slides scanned" in content(client.get(path))
    assert Inventory.objects.count() == 2 and Scan.objects.filter(outcome="matched").count() == 2


def test_inventory_actions_and_scans_cannot_submit_one_another(client, case, material, supervisor):
    client.force_login(supervisor)
    path = url(case, "assembly")
    start(supervisor, case)
    page = client.get(path)
    commence = start_data(page)
    scan = {"identifier": f"{case.number}-A-1", "token": token(page)}
    for payload in [
        {**commence, "identifier": ""},
        {**commence, "action": ["start", "start"]},
        {**commence, "token": [commence["token"], commence["token"]]},
        {**commence, "token": scan["token"]},
        {**scan, "token": commence["token"]},
    ]:
        assert "form is out of date" in content(client.post(path, payload))
    assert Inventory.objects.count() == 1 and not Scan.objects.exists()


def test_changes_require_refresh_before_scanning_and_show_the_remaining_work(
    client, case, material, supervisor
):
    client.force_login(supervisor)
    start(supervisor, case)
    path = url(case, "assembly")
    page = submit(client, path, client.get(path), f"{case.number}-A-1")
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=material.slide.pk,
        expected_revision=1,
        reason="Synthetic rejection.",
        to_cut_again=True,
    )
    stale = submit(client, path, page, f"{case.number}-A1-1")
    html = content(stale)
    assert "Work changed" in html and "Inventory changed" in html
    assert "0 of 1 slides scanned" in html and "1 recut pending" in html
    assert "Refresh inventory" in html and "Verify identifier" not in html
    assert f"{case.number}-A1-1" not in html and "data-vr-scan-camera" not in html
    assert "camera=()" in stale["Permissions-Policy"]
    assert client.post(path, start_data(stale)).url == path
    fresh = client.get(path)
    assert "0 of 1 slides scanned" in content(fresh)
    assert "1 of 1 slides scanned" in content(submit(client, path, fresh, f"{case.number}-A-1"))


@pytest.mark.parametrize("repeat", [True, False])
def test_a_new_inventory_after_verification_cannot_show_a_previous_match(
    client, case, material, supervisor, histotechnologist, monkeypatch, repeat
):
    client.force_login(supervisor)
    start(supervisor, case)
    path = url(case, "assembly")
    code = f"{case.number}-A1-1"
    page = client.get(path)
    if repeat:
        page = submit(client, path, page, code)
    verify = services.verify

    def replaced(**kwargs):
        result = verify(**kwargs)
        assert result.outcome == ("already" if repeat else "matched")
        start(histotechnologist, case)
        return result

    monkeypatch.setattr(services, "verify", replaced)
    html = content(submit(client, path, page, code))
    assert "Work changed" in html and "0 of 2 slides scanned" in html
    assert "Inventory started by histo" in html
    assert "Already scanned" not in html and "Match" not in html


def test_a_material_change_after_verification_suppresses_the_old_outcome(
    client, case, material, supervisor, histotechnologist, monkeypatch
):
    client.force_login(supervisor)
    path = url(case, "staining", material.slide)
    verify = services.verify

    def changed(**kwargs):
        result = verify(**kwargs)
        assert result.outcome == "matched"
        record_stained(actor=histotechnologist, case_id=case.pk, slides=[material.slide.pk])
        return result

    monkeypatch.setattr(services, "verify", changed)
    page = submit(client, path, client.get(path), f"{case.number}-A1-1")
    assert "Work changed" in content(page) and "Match" not in content(page)
    assert "Verify identifier" in content(page)


@pytest.mark.parametrize("closed", ["Cancelled", "Signed out"])
@pytest.mark.parametrize("action", ["start", "refresh", "invalid"])
def test_closure_between_inventory_submission_and_response(
    client, slide_case, supervisor, signer, renderer, monkeypatch, closed, action
):
    case, _ = slide_case
    client.force_login(supervisor)
    path = url(case, "assembly")
    if action == "refresh":
        start(supervisor, case)
        issued.correct_case(
            actor=supervisor,
            case_id=case.pk,
            reason="Corrected the reference.",
            **details_of(case, submitter_reference="EXAMPLE-REVISED"),
        )
    page = client.get(path)
    assert page.context["assembly"].changed == (action == "refresh")
    data = start_data(page)
    if action == "invalid":
        data["token"] = "invalid"
    start_inventory = services.start_inventory

    def close_after_attempt(**kwargs):
        try:
            return start_inventory(**kwargs)
        finally:
            if closed == "Cancelled":
                issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
            else:
                sign(signer, case)

    monkeypatch.setattr(services, "start_inventory", close_after_attempt)
    response = client.post(path, data)
    expected = {"start": 1, "refresh": 2, "invalid": 0}[action]
    assert Inventory.objects.filter(case=case).count() == expected
    assert AuditEvent.objects.filter(action=services.STARTED).count() == expected
    assert not Scan.objects.exists() and not reads(response)
    assert response["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    assert response.status_code == 302 and response.url == reverse("cases:detail", args=[case.pk])
    message = CLOSED_PAGE if expected else CLOSED_POST
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        f"{message.format(status=closed)} Case {case.number}."
    ]
    assert client.get(response.url).status_code == 200
    assert client.get(path).status_code == (404 if closed == "Cancelled" else 302)


def test_invalid_inventory_submission_still_hides_a_missing_case(client, supervisor):
    client.force_login(supervisor)
    missing = 2**63 - 1
    path = reverse("stations:check", args=[missing, "assembly", "case", missing])
    response = client.post(path, {"action": "start", "token": "invalid"})
    assert response.status_code == 404 and not reads(response)
    assert not Inventory.objects.exists()
