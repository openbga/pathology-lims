"""The laboratory's reference lists: what cases, parts and patients point at.

Each record keeps a short code that never changes once saved, so the records that name it keep
meaning the same thing and a later code map can point an external terminology at it. A record is
retired (is_active false) instead of deleted: it stays on the records that use it and is not
offered for new ones.
"""

from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

CODE_PATTERN = r"^[A-Z0-9][A-Z0-9_-]*$"
CODE_MAX = 20
code_format = RegexValidator(
    CODE_PATTERN,
    "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
)
CODE_HELP = (
    "The laboratory's short code. Letters are saved as capitals. It never changes once saved."
)


class SexValue(models.Model):
    """A value of the patient sex list. Exactly one row may mean "unknown" (means_unknown): the
    value given when the sex is not known or not stated, so a patient always names a row."""

    code = models.CharField(
        max_length=CODE_MAX,
        unique=True,
        validators=[code_format],
        help_text=f"{CODE_HELP} For example F, M or U.",
        error_messages={"unique": "Another sex value already uses this code."},
    )
    name = models.CharField(max_length=60, help_text="The name staff see, for example Female.")
    position = models.PositiveSmallIntegerField(
        "Order", default=0, help_text="Where the value appears in lists; lower comes first."
    )
    means_unknown = models.BooleanField(
        "Means unknown",
        default=False,
        help_text="The value used when the patient's sex is not known or not stated. Only one "
        "value is marked.",
    )
    is_active = models.BooleanField("Active", default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["position", "name", "pk"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                condition=Q(is_active=True),
                name="sexvalue_active_name",
                violation_error_message="Another active sex value already has this name.",
            ),
            models.UniqueConstraint(
                fields=["means_unknown"],
                condition=Q(means_unknown=True),
                name="sexvalue_one_unknown",
                violation_error_message="Another sex value already means unknown.",
            ),
            models.CheckConstraint(
                condition=Q(code__regex=CODE_PATTERN),
                name="sexvalue_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in "
                "the code.",
            ),
        ]

    def __str__(self):
        return self.name
