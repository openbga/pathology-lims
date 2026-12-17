"""An early end's third cause: the case was moved to another patient or cancelled
(cases.corrections calls emergency.services.end_for_case in that change's transaction).

Unapplying it is refused while an end with that cause exists (GUARD, this migration's last
operation, so it runs first when unapplying): the narrower constraint could not hold it.
"""

from django.db import migrations, models

GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying emergency.0003_end_when_case_left requires READ COMMITTED '
            'isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE emergency_emergencyuseend IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM emergency_emergencyuseend WHERE cause = 'case') THEN
        RAISE EXCEPTION 'emergency.0003_end_when_case_left stays applied: uses were ended because '
            'their case was moved or cancelled. Run "manage.py migrate emergency" if a migration '
            'is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("emergency", "0002_database_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="emergencyuseend",
            name="emergency_use_end_cause",
        ),
        migrations.AlterField(
            model_name="emergencyuseend",
            name="cause",
            field=models.CharField(
                choices=[
                    ("person", "Ended by the person"),
                    ("authority", "Ended: the account could no longer use emergency access"),
                    ("case", "Ended: the case was moved to another patient or cancelled"),
                ],
                default="person",
                max_length=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="emergencyuseend",
            constraint=models.CheckConstraint(
                condition=models.Q(("cause__in", ["person", "authority", "case"])),
                name="emergency_use_end_cause",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, reverse_sql=GUARD),
    ]
