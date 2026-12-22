"""When a case reached each stage before it was signed or cancelled (cases.stages).

A stage change is kept as recorded: the database refuses any change or deletion, whatever path makes
it. The table starts empty. A case accessioned before it has no history and starts none.
"""

import django.db.models.deletion
from django.db import migrations, models

RULES = """
CREATE TRIGGER cases_stagechange_kept BEFORE UPDATE OR DELETE ON cases_stagechange
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
REVERSE = "DROP TRIGGER cases_stagechange_kept ON cases_stagechange;"


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0006_consultation_parts"),
        ("core", "0002_database_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="StageChange",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("stage", models.CharField(max_length=30)),
                ("reached_at", models.DateTimeField()),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="stage_changes",
                        to="cases.case",
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="next",
                        to="cases.stagechange",
                    ),
                ),
            ],
            options={
                "ordering": ["case", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("previous__isnull", True)),
                        fields=("case",),
                        name="case_stage_history_starts_once",
                    )
                ],
            },
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
