import django.core.validators
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0020 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM core_lab WHERE send_out_report_limit_days IS NOT NULL)
        OR EXISTS (SELECT FROM core_auditevent WHERE action = 'lab.send_out_report_limit_changed')
    THEN
        RAISE EXCEPTION 'Refusing to unapply core.0020: the send-out report limit or its history is in use.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0019_lab_unopened_report_limit"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="send_out_report_limit_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Enter 1 to 32767 calendar days from the date sent. A send-out that waits for a report counts as late only after this many days. Leave this blank to mark no send-out as late.",
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(32767),
                ],
                verbose_name="Days before a send-out report counts as late",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("send_out_report_limit_days__isnull", True),
                    models.Q(
                        ("send_out_report_limit_days__gte", 1),
                        ("send_out_report_limit_days__lte", 32767),
                    ),
                    _connector="OR",
                ),
                name="lab_send_out_report_limit_range",
                violation_error_message="Choose from 1 to 32767 days, or leave it empty.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
