import django.core.validators
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0019 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_lab WHERE unopened_report_limit_days IS NOT NULL)
        OR EXISTS (SELECT FROM core_auditevent WHERE action = 'lab.unopened_report_limit_changed')
    THEN
        RAISE EXCEPTION 'Refusing to unapply core.0019: the unopened report limit or its history is in use.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0018_access_record_client"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="unopened_report_limit_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Enter 1 to 32767 calendar days from signing. A report the ordering practice has not opened counts as late only after this many days. Leave this blank to mark no report as late.",
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(32767),
                ],
                verbose_name="Days before an unopened report counts as late",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("unopened_report_limit_days__isnull", True),
                    models.Q(
                        ("unopened_report_limit_days__gte", 1),
                        ("unopened_report_limit_days__lte", 32767),
                    ),
                    _connector="OR",
                ),
                name="lab_unopened_report_limit_range",
                violation_error_message="Choose from 1 to 32767 days, or leave it empty.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
