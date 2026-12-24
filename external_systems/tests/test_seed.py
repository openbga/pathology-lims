"""The demonstration's external systems, image link and case identifier, once."""

import pytest
from django.core.management import call_command

from external_systems.models import CaseIdentifier, ExternalSystem, SlideImage
from external_systems.selectors import with_images
from histology.selectors import case_slides
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_has_an_image_and_an_order_number(demo_credentials):  # noqa: F811
    from accounts.models import User

    for _ in range(2):
        call_command("seed_demo", verbosity=0)
        assert ExternalSystem.objects.count() == 2
        image = SlideImage.objects.get()
        identifier = CaseIdentifier.objects.get()
    reader = User.objects.get(username="demo_pathologist")
    slides = with_images(case_slides(reader, image.slide.part.case_id))
    assert [slide.image.closed for slide in slides if slide.image] == [""]
    assert (identifier.case_id, identifier.scheme.name) == (
        image.slide.part.case_id,
        "Order number",
    )
