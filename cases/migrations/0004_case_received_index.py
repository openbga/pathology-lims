from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0003_corrections"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="case",
            index=models.Index(fields=["received_at"], name="case_received_idx"),
        ),
    ]
