from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("reports", "0004_release_agreement")]

    operations = [
        migrations.AddIndex(
            model_name="reportversion",
            index=models.Index(fields=["signed_at"], name="report_version_signed_at"),
        ),
    ]
