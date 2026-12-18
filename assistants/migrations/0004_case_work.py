"""Case work for one registered assistant at a time: the agreement statement an administrator
records for it (who and when), the setting itself, and whether a connection was approved for case
work, which joins the approved terms the database keeps fixed (0002_protect_history). Every new
field starts empty or off, in the database too, so code that predates it keeps saving rows that
allow no case work. Unapplying is refused once a connection was approved for case work."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

GUARD = """
LOCK TABLE assistants_connection IN SHARE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM assistants_connection WHERE case_work) THEN
        RAISE EXCEPTION 'Cannot remove case work after a connection was approved for it';
    END IF;
END $$;
"""
APPROVAL = """
CREATE OR REPLACE FUNCTION keep_assistant_approval() RETURNS trigger AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL OR
        (NEW.id, NEW.user_id, NEW.client_id, NEW.client_name, NEW.registration_id,
         NEW.redirect_uri, NEW.resource, NEW.password_digest, NEW.deactivation_seen,
         NEW.compromised_seen, NEW.tools, NEW.approved_at, NEW.expires_at{case_work})
        IS DISTINCT FROM
        (OLD.id, OLD.user_id, OLD.client_id, OLD.client_name, OLD.registration_id,
         OLD.redirect_uri, OLD.resource, OLD.password_digest, OLD.deactivation_seen,
         OLD.compromised_seen, OLD.tools, OLD.approved_at, OLD.expires_at{old_case_work}) THEN
        RAISE EXCEPTION 'An approval cannot be changed or revived';
    END IF;
    IF (NEW.ended_at IS NULL AND (NEW.ended_by_id IS NOT NULL OR NEW.end_reason <> ''))
        OR (NEW.ended_at IS NOT NULL AND btrim(NEW.end_reason) = '') THEN
        RAISE EXCEPTION 'An ended connection needs a reason';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("assistants", "0003_lookup_records"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="client",
            name="agreed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="client",
            name="agreed_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="client",
            name="agreement",
            field=models.TextField(blank=True, db_default="", default="", max_length=2000),
        ),
        migrations.AddField(
            model_name="client",
            name="case_work",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="connection",
            name="case_work",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddConstraint(
            model_name="client",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("agreed_at__isnull", True), ("agreed_by__isnull", True), ("agreement", "")
                    ),
                    models.Q(
                        models.Q(("agreement", ""), _negated=True),
                        ("agreed_at__isnull", False),
                        ("agreed_by__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="assistant_agreement_recorded",
            ),
        ),
        migrations.AddConstraint(
            model_name="client",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("case_work", False),
                    models.Q(("is_active", True), models.Q(("agreement", ""), _negated=True)),
                    _connector="OR",
                ),
                name="assistant_case_work_agreement",
            ),
        ),
        migrations.AddConstraint(
            model_name="connection",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("case_work", False), ("registration__isnull", False), _connector="OR"
                ),
                name="assistant_case_work_registered",
            ),
        ),
        migrations.RunSQL(
            APPROVAL.format(case_work=", NEW.case_work", old_case_work=", OLD.case_work"),
            APPROVAL.format(case_work="", old_case_work=""),
        ),
        # Last, so that unapplying checks first.
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
