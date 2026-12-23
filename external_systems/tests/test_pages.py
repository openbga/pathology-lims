"""The pages: who reads and changes, what a link looks like, when it does not open, and what a
refused form keeps."""

import re

import pytest
from django.urls import reverse

from core.models import AccessRecord
from external_systems import services
from external_systems.models import ExternalSystem, SlideImage

from .conftest import BASE, IMAGE

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"external_systems:{name}", args=args)


def body(client, address):
    response = client.get(address)
    assert response.status_code == 200, address
    return " ".join(response.content.decode().split())


def link_to(page, address):
    """The opening tag of the link to `address` on `page`, or None."""
    found = re.search(rf'<a href="{re.escape(address)}"[^>]*>', page)
    return found and found.group()


def test_an_administrator_keeps_the_register(client, administrator):
    client.force_login(administrator)
    assert "No external systems yet" in body(client, url("list"))
    client.post(url("create"), {"name": "Slide images", "address": BASE})
    system = ExternalSystem.objects.get()
    page = body(client, url("list"))
    assert "Slide images added." in page and BASE in page
    data = {"expected_revision": 1, "name": "Slide images", "address": BASE, "reason": "Closed"}
    assert client.post(url("edit", system.pk), data).status_code == 302
    assert "Retired" in body(client, f"{url('list')}?active=no")
    refused = client.post(url("edit", system.pk), {**data, "name": "Typed name"})
    assert services.CHANGED in refused.context["form"].non_field_errors()
    assert refused.context["form"]["name"].value() == "Typed name"
    assert client.get(url("edit", 999)).status_code == 404


@pytest.mark.parametrize("role", ["supervisor", "histotechnologist", "pathologist", "billing"])
def test_only_administrators_open_the_register(client, make_user, system, role):
    client.force_login(make_user("other", role))
    for address in (url("list"), url("create"), url("edit", system.pk)):
        assert client.get(address).status_code == 403
        assert client.post(address, {}).status_code in (403, 405)


def test_a_histotechnologist_links_and_removes_an_image(
    client, histotechnologist, case, slides, system
):
    client.force_login(histotechnologist)
    form = client.get(url("image-add", case.pk, slides[0].pk))
    assert form.context["form"].initial == {"system": system.pk}
    add = {"system": system.pk, "address": "https://other.example.org/?id=1"}
    refused = client.post(url("image-add", case.pk, slides[0].pk), add)
    assert "own host" in str(refused.context["form"].errors["address"])
    assert refused.context["form"]["address"].value() == add["address"]
    saved = client.post(url("image-add", case.pk, slides[0].pk), {**add, "address": IMAGE})
    assert saved["Location"] == url("images", case.pk)
    page = body(client, saved["Location"])
    assert 'target="_blank" rel="noopener noreferrer"' in link_to(page, IMAGE)
    # A slide that has a link offers no second one.
    again = client.get(url("image-add", case.pk, slides[0].pk))
    assert again["Location"] == url("images", case.pk)
    image = SlideImage.objects.get()
    client.post(url("image-remove", case.pk, image.pk), {"reason": "Showed another slide"})
    page = body(client, url("images", case.pk))
    assert link_to(page, IMAGE) is None
    assert "Image link removed from slide A1-1" in page and "Showed another slide" in page
    assert client.get(url("image-remove", case.pk, image.pk)).status_code == 404


def test_staff_open_images_and_the_reading_is_recorded(client, pathologist, case, add):
    image = add()
    client.force_login(pathologist)
    before = AccessRecord.objects.count()
    page = body(client, url("images", case.pk))
    assert link_to(page, IMAGE)
    assert "Remove link" not in page and "Link image" not in page
    assert AccessRecord.objects.count() == before + 1
    for address in (
        url("image-add", case.pk, image.slide_id),
        url("image-remove", case.pk, image.pk),
    ):
        assert client.get(address).status_code == 403
        assert client.post(address, {}).status_code == 403
    assert f'href="{url("images", case.pk)}"' in body(
        client, reverse("cases:detail", args=[case.pk])
    )


def test_a_portal_account_and_another_case_open_nothing(
    client, make_user, clinic, histotechnologist, case, another_case, add
):
    image = add()
    client.force_login(make_user("portal", client=clinic))
    assert client.get(url("images", case.pk)).status_code == 403
    client.force_login(histotechnologist)
    for name, pk in (("image-add", image.slide_id), ("image-remove", image.pk)):
        assert client.get(url(name, another_case.pk, pk)).status_code == 404
    assert client.get(url("images", 999)).status_code == 404


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"is_active": False}, "This external system is retired."),
        ({"address": "https://new.example.org/"}, "not on the external system&#x27;s current"),
    ],
)
def test_a_link_stops_opening_with_its_system(client, pathologist, case, add, change, changes, why):
    add()
    change(**changes)
    client.force_login(pathologist)
    for address in (url("images", case.pk), reverse("signout:case", args=[case.pk])):
        page = body(client, address)
        assert link_to(page, IMAGE) is None and why in page


def test_the_pathologist_opens_images_beside_the_slides(client, pathologist, case, add):
    add()
    client.force_login(pathologist)
    page = body(client, reverse("signout:case", args=[case.pk]))
    assert 'rel="noopener noreferrer"' in link_to(page, IMAGE)
    assert page.count("Image in Slide images") == 1  # A1-2 has none


def test_without_an_active_system_the_page_says_what_is_missing(
    client, histotechnologist, case, slides
):
    client.force_login(histotechnologist)
    page = body(client, url("images", case.pk))
    assert "An administrator needs to add" in page and "Link image" not in page


def test_the_pages_queries_do_not_grow_with_the_links(
    client, pathologist, case, slides, add, django_assert_max_num_queries
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    add()
    client.force_login(pathologist)
    client.get(url("images", case.pk))
    with CaptureQueriesContext(
        connection,
    ) as one:
        client.get(url("images", case.pk))
    add(slide_id=slides[1].pk, address=f"{IMAGE}7")
    with django_assert_max_num_queries(len(one)):
        client.get(url("images", case.pk))
