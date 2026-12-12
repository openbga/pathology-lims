from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0003_corrections"),
        ("stations", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddIndex(
            model_name="scan",
            index=models.Index(
                fields=["scanned_case_id", "scanned_kind", "scanned_id"],
                name="stations_scanned_item",
            ),
        ),
    ]
