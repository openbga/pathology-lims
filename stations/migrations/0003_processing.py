from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0003_corrections"),
        ("stations", "0002_scanned_item_history"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="scan",
            name="stations_scan_selection",
        ),
        migrations.AlterField(
            model_name="scan",
            name="station",
            field=models.CharField(
                choices=[
                    ("lookup", "Scan"),
                    ("grossing", "Grossing"),
                    ("processing", "Processing"),
                    ("embedding", "Embedding"),
                    ("microtomy", "Microtomy"),
                    ("staining", "Staining"),
                    ("assembly", "Case assembly"),
                ],
                max_length=10,
            ),
        ),
        migrations.AddConstraint(
            model_name="scan",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("confirmed", None),
                        ("inventory", None),
                        ("material", ""),
                        ("outcome__in", ("found", "unknown")),
                        ("source_id", None),
                        ("source_kind", ""),
                        ("station", "lookup"),
                    ),
                    models.Q(
                        ("case__isnull", False),
                        ("material__regex", "^[0-9a-f]{64}$"),
                        ("outcome__in", ("matched", "mismatch", "unknown", "already", "stale")),
                        ("source_id__gt", 0),
                        ("source_id__isnull", False),
                        models.Q(
                            models.Q(
                                ("inventory", None),
                                ("source_kind", "part"),
                                ("station", "grossing"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory", None),
                                ("source_kind", "block"),
                                ("station__in", ("processing", "embedding")),
                            ),
                            models.Q(
                                ("inventory", None),
                                ("source_kind__in", ("part", "block")),
                                ("station", "microtomy"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory", None),
                                ("source_kind", "slide"),
                                ("station", "staining"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory__isnull", False),
                                ("source_id", models.F("case")),
                                ("source_kind", "case"),
                                ("station", "assembly"),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="stations_scan_selection",
            ),
        ),
    ]
