"""The laboratory's longest time in fixative before grossing, in hours (core.lab_profile).

Additive and nullable: every laboratory starts with it not set, and the software ships no default.
The database keeps it empty or from 1 to 720."""

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_patient_access_kinds"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="fixative_limit_hours",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Hours, from 1 to 720, from when the tissue was placed in fixative (recorded on the part) to grossing. Leave it empty when your laboratory has not set one: the dashboard figure and the grossing queue filter stay hidden until it is set.",
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(720),
                ],
                verbose_name="Longest time in fixative before grossing",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("fixative_limit_hours__isnull", True),
                    models.Q(("fixative_limit_hours__gte", 1), ("fixative_limit_hours__lte", 720)),
                    _connector="OR",
                ),
                name="lab_fixative_limit_range",
                violation_error_message="Choose from 1 to 720 hours, or leave it empty.",
            ),
        ),
    ]
