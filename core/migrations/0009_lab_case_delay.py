import django.core.validators
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0009 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_lab WHERE case_delay_days IS NOT NULL)
        OR EXISTS (SELECT FROM core_auditevent WHERE action = 'lab.case_delay_changed')
    THEN
        RAISE EXCEPTION 'Refusing to unapply core.0009: the case delay limit or its history is in use.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0008_lab_oral_authorization_limit"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="case_delay_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Enter 1 to 32767 calendar days from receipt. A case counts as delayed only after this many days. Leave this blank to hide delay figures.",
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(32767),
                ],
                verbose_name="Days before a case counts as delayed",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("case_delay_days__isnull", True),
                    models.Q(
                        ("case_delay_days__gte", 1),
                        ("case_delay_days__lte", 32767),
                    ),
                    _connector="OR",
                ),
                name="lab_case_delay_range",
                violation_error_message="Choose from 1 to 32767 days, or leave it empty.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
