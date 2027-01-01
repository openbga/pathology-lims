import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("reports", "0030_clinical_result_flags")]

    operations = [
        migrations.CreateModel(
            name="ReportFollowUp",
            fields=[
                (
                    "version",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="follow_up",
                        serialize=False,
                        to="reports.reportversion",
                    ),
                ),
                ("could_open", models.BooleanField(editable=False)),
                ("waits_from", models.DateTimeField(editable=False, null=True)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("could_open", False), ("waits_from__isnull", False), _connector="OR"
                        ),
                        name="report_follow_up_waits",
                    )
                ],
            },
        ),
    ]
