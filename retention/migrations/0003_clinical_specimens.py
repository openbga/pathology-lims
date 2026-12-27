"""Clinical specimens become a kind of item a retention rule covers.

No existing rule changes. Reversing it fails on the narrower constraint once a rule covers clinical
specimens: a rule is retired, never deleted (migration 0002), so the schema stays from then on.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("retention", "0002_database_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="retentionrule",
            name="retentionrule_item_type",
        ),
        migrations.AlterField(
            model_name="retentionrule",
            name="item_type",
            field=models.CharField(
                choices=[
                    ("report", "Reports"),
                    ("requisition", "Requisitions"),
                    ("histology_slide", "Histopathology slides"),
                    ("cytology_slide", "Cytology slides"),
                    ("block", "Blocks"),
                    ("residual_tissue", "Residual tissue"),
                    ("clinical_specimen", "Clinical specimens"),
                ],
                help_text="The kind of item the rule covers. It never changes once saved.",
                max_length=20,
                verbose_name="Item type",
            ),
        ),
        migrations.AlterField(
            model_name="retentionrule",
            name="starts_from",
            field=models.CharField(
                choices=[
                    ("collection", "Collection"),
                    ("receipt", "Receipt in the laboratory"),
                    ("report", "Report signed"),
                ],
                help_text="Collection: the collection date on the requisition. Receipt: the day the specimens reached the laboratory. Report signed: the day the report version was signed; for material and the requisition, the day the case's first report was signed. A clinical case has no signed report yet: count clinical specimens from collection or receipt.",
                max_length=10,
                verbose_name="Counted from",
            ),
        ),
        migrations.AddConstraint(
            model_name="retentionrule",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "item_type__in",
                        [
                            "report",
                            "requisition",
                            "histology_slide",
                            "cytology_slide",
                            "block",
                            "residual_tissue",
                            "clinical_specimen",
                        ],
                    )
                ),
                name="retentionrule_item_type",
                violation_error_message="Choose an item type from the list.",
            ),
        ),
    ]
