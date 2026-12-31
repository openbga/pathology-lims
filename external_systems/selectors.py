"""Reads of the register of external systems, of the image links of a case's slides and of the
identifiers other systems gave the case.

Whether a link opens is decided here on each read: its system is active and the address is still on
the system's host. A page shows any other link as text, with why it does not open.
"""

from dataclasses import dataclass, replace

from django.db.models import Count, Q

from clients.models import IdentifierScheme

from .addresses import same_host
from .models import CaseIdentifier, ExternalSystem, SlideImage
from .permissions import require_keeper


def systems(user):
    require_keeper(user)
    return ExternalSystem.objects.annotate(
        links=Count("images", filter=Q(images__removed_at__isnull=True))
    )


def active_systems():
    return ExternalSystem.objects.filter(is_active=True)


def systems_offered(current=None):
    """The active systems, and the one with id `current` however it stands."""
    return ExternalSystem.objects.filter(Q(is_active=True) | Q(pk=current))


def case_schemes():
    """What a new identifier of a case may use, by name."""
    return IdentifierScheme.objects.filter(
        kind=IdentifierScheme.Kind.CASE, is_active=True
    ).order_by("name", "pk")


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


def case_identifiers(case_pk):
    """Every identifier recorded on the case, oldest first, removed ones too, for a reader the
    page has already let open the case."""
    return list(
        CaseIdentifier.objects.filter(case_id=case_pk).select_related(
            "system", "scheme", "added_by", "removed_by"
        )
    )


def cases_identified_by(text):
    """The keys of the cases that carry `text` as an identifier in force, whatever its system and
    scheme and whether either is retired: the whole identifier, capitals aside. The reader's own
    scope is the caller's to apply (the search of Cases)."""
    return CaseIdentifier.objects.filter(value__iexact=text, removed_at__isnull=True).values("case")


def identifier_history(identifiers):
    """What was added to and removed from `identifiers` (case_identifiers), oldest first. A removed
    identifier stays on its record and is no longer shown: it may be a patient's, typed here by
    mistake."""
    entries = []
    for identifier in identifiers:
        what = f"{identifier.scheme.name} from {identifier.system.name}"
        entries.append(
            {
                "title": f"{what} added",
                "at": identifier.added_at,
                "actor": identifier.added_by,
                "reason": "",
                "detail": identifier.value
                if identifier.removed_at is None
                else "The identifier is not shown after removal.",
            }
        )
        if identifier.removed_at is not None:
            entries.append(
                {
                    "title": f"{what} removed",
                    "at": identifier.removed_at,
                    "actor": identifier.removed_by,
                    "reason": identifier.removal_reason,
                    "detail": "",
                }
            )
    return sorted(entries, key=lambda entry: entry["at"])
