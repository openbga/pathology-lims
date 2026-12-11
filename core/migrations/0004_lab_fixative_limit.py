"""The laboratory's longest time in fixative before grossing, in hours (core.lab_profile).

Additive and nullable: every laboratory starts with it not set, and the software ships no default.
The database keeps it empty or from 1 to 720. Unapplying it is refused while the laboratory has
set a limit or any change of it is recorded (REVERSE_GUARD): the value and its history would part.
"""

import django.core.validators
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    set_limits bigint;
    events bigint;
BEGIN
    LOCK TABLE core_lab IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0004 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    set_limits := (SELECT count(*) FROM core_lab WHERE fixative_limit_hours IS NOT NULL);
    events := (SELECT count(*) FROM core_auditevent
               WHERE action = 'lab.fixative_limit_changed');
    IF set_limits + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply core.0004: the laboratory has a longest time in fixative before '
            'grossing set (%) or % changes of it are recorded. Run manage.py migrate to keep them.',
            set_limits, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0003_patient_access_kinds"),
    ]

    operations = [
        migrations.AddField(
            model_name="lab",
            name="fixative_limit_hours",
            field=models.PositiveSmallIntegerField(
                blank=True,
                help_text="Hours, from 1 to 720, from when the tissue was placed in fixative (recorded on the part) to grossing. Leave it empty when your laboratory has not set one: the dashboard figure and the grossing queue filter stay hidden until it is set.",
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(720),
                ],
                verbose_name="Longest time in fixative before grossing",
            ),
        ),
        migrations.AddConstraint(
            model_name="lab",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("fixative_limit_hours__isnull", True),
                    models.Q(("fixative_limit_hours__gte", 1), ("fixative_limit_hours__lte", 720)),
                    _connector="OR",
                ),
                name="lab_fixative_limit_range",
                violation_error_message="Choose from 1 to 720 hours, or leave it empty.",
            ),
        ),
        # Last: unapplying runs it first, before the constraint and the column are dropped.
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
