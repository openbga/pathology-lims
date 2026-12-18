"""Mark an access record with the assistant connection a read was made through (core.access.
record_assistant_read): a staff read only, never one an emergency access use gave."""

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0014_lab_call_log_placement"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="accessrecord",
            name="assistant_connection_id",
            field=models.BigIntegerField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="accessrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("assistant_connection_id__isnull", True),
                    models.Q(("capacity", "laboratory"), ("emergency_use_id__isnull", True)),
                    _connector="OR",
                ),
                name="access_record_assistant_staff",
            ),
        ),
    ]
