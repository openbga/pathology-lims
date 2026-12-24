"""Reads of the register of external systems and of the image links of a case's slides.

Whether a link opens is decided here on each read: its system is active and the address is still on
the system's host. A page shows any other link as text, with why it does not open.
"""

from dataclasses import dataclass, replace

from django.db.models import Count, Q

from .addresses import same_host
from .models import ExternalSystem, SlideImage
from .permissions import require_keeper


def systems(user):
    require_keeper(user)
    return ExternalSystem.objects.annotate(
        links=Count("images", filter=Q(images__removed_at__isnull=True))
    )


def active_systems():
    return ExternalSystem.objects.filter(is_active=True)


@dataclass(frozen=True)
class ImageRow:
    pk: int
    system: str
    address: str
    closed: str  # why the link does not open now, "" when it does


def _closed(image):
    if not image.system.is_active:
        return "This external system is retired."
    if not same_host(image.address, image.system.address):
        return "This link is not on the external system's current address."
    return ""


def with_images(slides):
    """`slides` (histology.selectors.SlideRow, already read for this reader) with the image link in
    force of each."""
    if not slides:
        return slides
    found = {
        image.slide_id: ImageRow(image.pk, image.system.name, image.address, _closed(image))
        for image in SlideImage.objects.filter(
            slide_id__in=[slide.pk for slide in slides], removed_at__isnull=True
        ).select_related("system")
    }
    return [replace(slide, image=found.get(slide.pk)) for slide in slides]


def was_removed(slides, image_id):
    """Whether `image_id` is a removed link of one of `slides`."""
    return SlideImage.objects.filter(
        pk=image_id, slide_id__in=[slide.pk for slide in slides], removed_at__isnull=False
    ).exists()


def image_history(slides):
    """Every link added to and removed from `slides`, oldest first. A removed link's address stays
    on its record and is no longer shown: it may be the very reason for the removal."""
    codes = {slide.pk: slide.code for slide in slides}
    entries = []
    for image in SlideImage.objects.filter(slide_id__in=codes).select_related(
        "system", "added_by", "removed_by"
    ):
        code = codes[image.slide_id]
        entries.append(
            {
                "title": f"Image linked to slide {code}",
                "at": image.added_at,
                "actor": image.added_by,
                "reason": "",
                "detail": f"{image.system.name}: {image.address}"
                if image.removed_at is None
                else f"{image.system.name}. The address is not shown after removal.",
            }
        )
        if image.removed_at is not None:
            entries.append(
                {
                    "title": f"Image link removed from slide {code}",
                    "at": image.removed_at,
                    "actor": image.removed_by,
                    "reason": image.removal_reason,
                    "detail": "",
                }
            )
    return sorted(entries, key=lambda entry: entry["at"])
