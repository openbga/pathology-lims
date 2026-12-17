"""Keep a distinct meaning for the signature on a replacement."""

from django.conf import settings
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE core_signoff IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying core.0013 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM core_signoff WHERE meaning = 'amendment_signed') THEN
        RAISE EXCEPTION 'Refusing to unapply core.0013 while amendment signatures exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0012_merge_audit_clock_and_addendum"),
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
                    ("addendum_signed", "Addendum signed"),
                    ("amendment_signed", "Amendment signed"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="signoff",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "meaning__in",
                        [
                            "approved",
                            "reviewed",
                            "acknowledged",
                            "signed_out",
                            "addendum_signed",
                            "amendment_signed",
                        ],
                    )
                ),
                name="sign_off_meaning",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
