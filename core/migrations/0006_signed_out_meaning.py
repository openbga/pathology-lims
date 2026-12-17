"""The sign-off meaning Signed out (core.models.SignOffMeaning), which a case's sign-out records
(reports.services). Unapplying it while any sign-off has that meaning is refused."""

from django.conf import settings
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    signed bigint;
BEGIN
    LOCK TABLE core_signoff IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0006 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    signed := (SELECT count(*) FROM core_signoff WHERE meaning = 'signed_out');
    IF signed > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply core.0006: % sign-offs mean Signed out. Run manage.py migrate to '
            'keep them.', signed
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0005_access_record_emergency_use"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="signoff",
            name="sign_off_meaning",
        ),
        migrations.AlterField(
            model_name="signoff",
            name="meaning",
            field=models.CharField(
                choices=[
                    ("approved", "Approved"),
                    ("reviewed", "Reviewed"),
                    ("acknowledged", "Acknowledged"),
                    ("signed_out", "Signed out"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="signoff",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("meaning__in", ["approved", "reviewed", "acknowledged", "signed_out"])
                ),
                name="sign_off_meaning",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
