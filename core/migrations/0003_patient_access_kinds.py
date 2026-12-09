"""Two more kinds of access record, for patient information (patients): a reveal of a patient's
identifying details, and a patient found by the exact value of an identifier. Reversing it puts
the narrower rule back, which the database refuses while a record of either kind exists."""

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_database_rules"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="accessrecord",
            name="access_record_kind",
        ),
        migrations.AlterField(
            model_name="accessrecord",
            name="kind",
            field=models.CharField(
                choices=[
                    ("record", "Opened the record"),
                    ("history", "Opened the change history"),
                    ("access", "Opened who opened it"),
                    ("file", "Downloaded a file"),
                    ("revealed", "Revealed patient information"),
                    ("found", "Found by an identifier"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="accessrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("kind__in", ["record", "history", "access", "file", "revealed", "found"])
                ),
                name="access_record_kind",
            ),
        ),
    ]
