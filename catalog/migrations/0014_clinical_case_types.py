"""Let a case type be clinical pathology. Unapplying fails while a case type has that kind: the
earlier check refuses it."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0013_reference_intervals"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="casetype",
            name="casetype_kind",
        ),
        migrations.AlterField(
            model_name="casetype",
            name="kind",
            field=models.CharField(
                choices=[
                    ("surgical", "Surgical pathology"),
                    ("gyn_cytology", "Gynecologic cytology"),
                    ("nongyn_cytology", "Non-gynecologic cytology"),
                    ("consultation", "Consultation"),
                    ("clinical", "Clinical pathology"),
                ],
                help_text="The kind of work its cases are; it decides the steps a case follows.",
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="casetype",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        [
                            "surgical",
                            "gyn_cytology",
                            "nongyn_cytology",
                            "consultation",
                            "clinical",
                        ],
                    )
                ),
                name="casetype_kind",
                violation_error_message="Choose a kind from the list.",
            ),
        ),
    ]
