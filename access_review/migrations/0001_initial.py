import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models

HISTORY = """
CREATE TRIGGER review_visit_immutable BEFORE UPDATE OR DELETE ON access_review_workspacevisit
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER review_finding_immutable BEFORE UPDATE OR DELETE ON access_review_finding
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

# Refuse to remove recorded history. A database restored before these tables existed needs
# neither a rollback nor any conversion of its original records.
REVERSE = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying access_review requires READ COMMITTED isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE access_review_workspacevisit, access_review_finding IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM access_review_workspacevisit)
       OR EXISTS (SELECT FROM access_review_finding) THEN
        RAISE EXCEPTION 'Access review history must be retained.' USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
DROP TRIGGER review_visit_immutable ON access_review_workspacevisit;
DROP TRIGGER review_finding_immutable ON access_review_finding;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("core", "0007_patient_at_read"),
        ("accounts", "0006_review_access_records"),
        ("emergency", "0005_patient_at_start"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkspaceVisit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("account_id", models.BigIntegerField()),
                (
                    "occurred_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("request_ref", models.CharField(blank=True, max_length=32)),
                ("page", models.CharField(max_length=32)),
                ("scope", models.JSONField()),
                ("rows", models.PositiveSmallIntegerField()),
            ],
            options={
                "default_permissions": (),
                "indexes": [
                    models.Index(fields=["account_id", "-occurred_at"], name="review_visits")
                ],
            },
        ),
        migrations.CreateModel(
            name="Finding",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("submission", models.UUIDField(unique=True)),
                ("rows", models.PositiveSmallIntegerField()),
                (
                    "signature",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.signoff",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("rows__range", (1, 100))),
                        name="review_bounded_selection",
                    )
                ],
            },
        ),
        migrations.RunSQL(HISTORY, REVERSE),
    ]
