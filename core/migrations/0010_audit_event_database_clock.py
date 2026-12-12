from django.db import migrations, models
from django.db.models.functions import Now


class Migration(migrations.Migration):
    dependencies = [("core", "0009_lab_case_delay")]

    # Old processes supply occurred_at explicitly. PostgreSQL leaves those values intact.
    operations = [
        migrations.AlterField(
            model_name="auditevent",
            name="occurred_at",
            field=models.DateTimeField(blank=True, db_default=Now(), default=Now, editable=False),
        ),
    ]
