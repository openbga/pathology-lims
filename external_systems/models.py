"""The laboratory's other systems, and the links from slides to their images in one of them.

An ExternalSystem is a name and an https address an administrator keeps. It is retired, never
deleted. A SlideImage is the address of one slide's image in such a system, as staff copied it: the
application stores the address only and never fetches it. A slide has at most one link in force. A
link never changes: a wrong one is removed with a reason, kept, and the right one added
(migration 0002). Whether a link opens is worked out on each read from its system as it then is
(external_systems.selectors). Everything is written by external_systems.services, which audits it.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from .addresses import ADDRESS_MAX

NAME_MAX = 120
REASON_MAX = 1000
NAME_TAKEN = "Another active external system already has this name."
ONE_LINK = "This slide already has an image link. Remove it before adding another."


class ExternalSystem(models.Model):
    name = models.CharField(max_length=NAME_MAX)
    address = models.CharField("Web address", max_length=ADDRESS_MAX)
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["name", "pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="external_system_active_name",
                violation_error_message=NAME_TAKEN,
            ),
            models.CheckConstraint(
                condition=Q(address__startswith="https://"), name="external_system_https"
            ),
        ]

    def __str__(self):
        return self.name


class SlideImage(models.Model):
    slide = models.ForeignKey("histology.Slide", on_delete=models.PROTECT, related_name="images")
    system = models.ForeignKey(ExternalSystem, on_delete=models.PROTECT, related_name="images")
    address = models.CharField(max_length=ADDRESS_MAX)
    added_at = models.DateTimeField(default=timezone.now)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    removed_at = models.DateTimeField(null=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    removal_reason = models.TextField(max_length=REASON_MAX, blank=True)

    class Meta:
        ordering = ["pk"]
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=["slide"],
                condition=Q(removed_at__isnull=True),
                name="slide_image_one_in_force",
                violation_error_message=ONE_LINK,
            ),
            models.CheckConstraint(
                condition=Q(address__startswith="https://"), name="slide_image_https"
            ),
            models.CheckConstraint(
                condition=Q(removed_at__isnull=True, removed_by__isnull=True, removal_reason="")
                | Q(
                    removed_at__isnull=False,
                    removed_by__isnull=False,
                    removal_reason__regex=r"\S",
                    removed_at__gte=F("added_at"),
                ),
                name="slide_image_removed_whole",
            ),
        ]

    def __str__(self):
        return f"Image link {self.pk}"
