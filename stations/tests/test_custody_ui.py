"""Station form evidence preserves the outcome rules for optional locations."""

import pytest
from django.urls import reverse

from custody.models import CustodyEvent
from custody.tests.helpers import edit, location
from stations.models import Outcome, Scan
from stations.tests.test_pages import content, reads, token, url

pytestmark = pytest.mark.django_db


def test_station_offers_internal_locations_and_resets_each_scan(client, case, material, supervisor):
    bench = location(supervisor)
    outside = location(supervisor, "OUT", "external")
    retired = edit(supervisor, location(supervisor, "OLD"), is_active=False)
    client.force_login(supervisor)
    assert "location_id" not in client.get(reverse("stations:scan")).context["form"].fields
    assembly = client.get(url(case, "assembly", case))
    assert assembly.context["form"] is None
    path = url(case, "embedding", material.block)
    page = client.get(path)
    assert list(page.context["form"].fields["location_id"].widget.choices) == [
        ("", "No location selected"),
        (bench.pk, str(bench)),
    ]
    assert outside.code.encode() not in page.content and retired.code.encode() not in page.content
    identifier = f"{case.number}-A1"
    matched = client.post(
        path, {"token": token(page), "identifier": identifier, "location_id": bench.pk}
    )
    assert "Verified at" in content(matched) and str(bench) in content(matched)
    assert matched.context["form"]["location_id"].value() in ("", None)
    blank = client.post(
        path, {"token": token(matched), "identifier": identifier, "location_id": ""}
    )
    assert blank.context["result"].outcome == Outcome.MATCHED
    assert "Verified at" not in content(blank)
    assert CustodyEvent.objects.filter(destination__location=bench).count() == 2


@pytest.mark.parametrize("bad", [["1", "1"], "10.0", "unknown", "0", "9223372036854775808"])
def test_bad_location_evidence_creates_no_attempt(client, case, material, supervisor, bad):
    location(supervisor)
    client.force_login(supervisor)
    path = url(case, "embedding", material.block)
    page = client.get(path)
    bad = client.post(
        path, {"token": token(page), "identifier": f"{case.number}-A1", "location_id": bad}
    )
    assert b"This form is out of date" in bad.content
    assert not Scan.objects.exists()
    assert not CustodyEvent.objects.exists()


def test_retired_choice_reaches_service_as_stale_observation(client, case, material, supervisor):
    bench = location(supervisor)
    client.force_login(supervisor)
    path = url(case, "embedding", material.block)
    page = client.get(path)
    edit(supervisor, bench, is_active=False)
    stale = client.post(
        path, {"token": token(page), "identifier": f"{case.number}-A1", "location_id": bench.pk}
    )
    assert b"Work changed." in stale.content
    assert "Verified at" not in content(stale)
    assert Scan.objects.get().outcome == Outcome.STALE
    event = CustodyEvent.objects.get()
    assert event.proposed_location_id == bench.pk and event.destination_id is None


def test_unoffered_place_on_mismatch_shows_only_the_selected_case(
    client, case, another_case, material, supervisor
):
    location(supervisor)
    client.force_login(supervisor)
    path = url(case, "embedding", material.block)
    shown = client.get(path)
    other = location(supervisor, "LATER")
    rejected = client.post(
        path,
        {
            "token": token(shown),
            "identifier": another_case.parts.get().label,
            "location_id": other.pk,
        },
    )
    assert "This form is out of date" in content(rejected)
    assert another_case.number not in content(rejected)
    assert reads(rejected) == [str(case.pk)]
    assert "no-store" in rejected["Cache-Control"]
    assert token(rejected) != token(shown)
    assert rejected.context["form"]["location_id"].value() in ("", None)
    assert rejected.context["form"]["identifier"].value() in ("", None)
    assert not Scan.objects.exists() and not CustodyEvent.objects.exists()
