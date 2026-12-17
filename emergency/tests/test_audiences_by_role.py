"""HTTP method and capability matrix for staff performing ordinary operations."""

import pytest
from django.urls import reverse

from accounts.roles import ROLES
from attachments.inspection import inspect_bytes
from cases.services import accession_case
from core.models import AccessRecord
from emergency.tests.test_pages import file_url, reveal_urls


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("capabilities", ["none", "emergency", "patient", "both"])
def test_staff_routes_and_markings(
    role,
    capabilities,
    client,
    make_user,
    grant_emergency,
    accessioner,
    accession_args,
    make_use,
    lab_settings,
    reviewer,
):
    viewer = capabilities in ("patient", "both")
    emergency = capabilities in ("emergency", "both")
    actor = make_user("sample-operator", role, grant=viewer)
    if emergency:
        grant_emergency(actor)
    case = accession_case(
        actor=accessioner, files=[inspect_bytes("practice.txt", b"Exercise")], **accession_args()
    )
    sample = make_use(reviewer, case, over=True)
    client.force_login(actor)

    for url in (
        reverse("security-settings"),
        reverse("emergency:list"),
        reverse("emergency:settings"),
        reverse("emergency:use", args=[sample.pk]),
    ):
        for verb in ("get", "post"):
            answer = getattr(client, verb)(url)
            assert answer.status_code == (200 if role == "admin" else 403), (verb, url)
    start = reverse("emergency:start", args=[case.pk])
    for verb in ("get", "post"):
        answer = getattr(client, verb)(start)
        assert answer.status_code == (200 if emergency else 403)
    end = reverse("emergency:end", args=[sample.pk])
    assert client.get(end).status_code == 405
    assert client.post(end).status_code == 403
    assert client.get(reverse("cases:detail", args=[case.pk])).status_code == 200
    file = file_url(case)
    for _, _, url in reveal_urls(case):
        assert client.get(url).status_code == 405
        assert client.post(url).status_code == (200 if viewer else 403)
    assert client.post(file).status_code == 405
    assert client.get(file).status_code == (200 if viewer else 404)
    assert not AccessRecord.objects.filter(account=actor, emergency_use_id__isnull=False).exists()
