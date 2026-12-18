"""Clinical text for one registered assistant at a time, on top of its case work, and whether a
connection was approved for it, which joins the approved terms the database keeps fixed
(0002_protect_history, 0004_case_work). Both start off, in the database too, so code that predates
them keeps saving rows that allow no clinical text. Unapplying is refused once a connection was
approved for clinical text."""

from django.db import migrations, models

GUARD = """
LOCK TABLE assistants_connection IN SHARE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM assistants_connection WHERE clinical_text) THEN
        RAISE EXCEPTION 'Cannot remove clinical text after a connection was approved for it';
    END IF;
END $$;
"""
APPROVAL = """
CREATE OR REPLACE FUNCTION keep_assistant_approval() RETURNS trigger AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL OR
        (NEW.id, NEW.user_id, NEW.client_id, NEW.client_name, NEW.registration_id,
         NEW.redirect_uri, NEW.resource, NEW.password_digest, NEW.deactivation_seen,
         NEW.compromised_seen, NEW.tools, NEW.approved_at, NEW.expires_at, NEW.case_work{new})
        IS DISTINCT FROM
        (OLD.id, OLD.user_id, OLD.client_id, OLD.client_name, OLD.registration_id,
         OLD.redirect_uri, OLD.resource, OLD.password_digest, OLD.deactivation_seen,
         OLD.compromised_seen, OLD.tools, OLD.approved_at, OLD.expires_at, OLD.case_work{old}) THEN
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
    dependencies = [("assistants", "0004_case_work")]

    operations = [
        migrations.AddField(
            model_name="client",
            name="clinical_text",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="connection",
            name="clinical_text",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddConstraint(
            model_name="client",
            constraint=models.CheckConstraint(
                condition=models.Q(("clinical_text", False), ("case_work", True), _connector="OR"),
                name="assistant_clinical_text_case_work",
            ),
        ),
        migrations.AddConstraint(
            model_name="connection",
            constraint=models.CheckConstraint(
                condition=models.Q(("clinical_text", False), ("case_work", True), _connector="OR"),
                name="assistant_connection_clinical_text",
            ),
        ),
        migrations.RunSQL(
            APPROVAL.format(new=", NEW.clinical_text", old=", OLD.clinical_text"),
            APPROVAL.format(new="", old=""),
        ),
        # Last, so that unapplying checks first.
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
