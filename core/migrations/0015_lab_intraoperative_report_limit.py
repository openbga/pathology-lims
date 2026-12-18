"""Add an initially unset reporting target to the laboratory profile."""

import django.core.validators
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0015 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_lab WHERE intraoperative_report_minutes IS NOT NULL)
        OR EXISTS (SELECT FROM core_auditevent WHERE action = 'lab.intraoperative_report_limit_changed')
    THEN
        RAISE EXCEPTION 'Refusing to unapply core.0015 while reporting target history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0014_lab_call_log_placement"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="intraoperative_report_minutes",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text=(
                    "Enter 1 to 32767 whole minutes from consultation receipt to reporting. "
                    "Leave this blank to hide the timing figure."
                ),
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(32767),
                ],
                verbose_name="Minutes for an intraoperative report",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("intraoperative_report_minutes__isnull", True),
                    models.Q(
                        ("intraoperative_report_minutes__gte", 1),
                        ("intraoperative_report_minutes__lte", 32767),
                    ),
                    _connector="OR",
                ),
                name="lab_intraoperative_report_range",
                violation_error_message="Choose from 1 to 32767 whole minutes, or leave it empty.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
