"""Patient identity for one registered assistant at a time, on top of its case work, and whether a
connection was approved for it, which joins the approved terms the database keeps fixed
(0002_protect_history, 0004_case_work, 0005_clinical_text). Both start off, in the database too, so
code that predates them keeps saving rows that allow no patient identity. Unapplying is refused
once a connection was approved for patient identity."""

from django.db import migrations, models

GUARD = """
LOCK TABLE assistants_connection IN SHARE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM assistants_connection WHERE patient_identity) THEN
        RAISE EXCEPTION 'Cannot remove patient identity after a connection was approved for it';
    END IF;
END $$;
"""
APPROVAL = """
CREATE OR REPLACE FUNCTION keep_assistant_approval() RETURNS trigger AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL OR
        (NEW.id, NEW.user_id, NEW.client_id, NEW.client_name, NEW.registration_id,
         NEW.redirect_uri, NEW.resource, NEW.password_digest, NEW.deactivation_seen,
         NEW.compromised_seen, NEW.tools, NEW.approved_at, NEW.expires_at, NEW.case_work,
         NEW.clinical_text{new})
        IS DISTINCT FROM
        (OLD.id, OLD.user_id, OLD.client_id, OLD.client_name, OLD.registration_id,
         OLD.redirect_uri, OLD.resource, OLD.password_digest, OLD.deactivation_seen,
         OLD.compromised_seen, OLD.tools, OLD.approved_at, OLD.expires_at, OLD.case_work,
         OLD.clinical_text{old}) THEN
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
    dependencies = [("assistants", "0005_clinical_text")]

    operations = [
        migrations.AddField(
            model_name="client",
            name="patient_identity",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="connection",
            name="patient_identity",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddConstraint(
            model_name="client",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("patient_identity", False), ("case_work", True), _connector="OR"
                ),
                name="assistant_patient_identity_case_work",
            ),
        ),
        migrations.AddConstraint(
            model_name="connection",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("patient_identity", False), ("case_work", True), _connector="OR"
                ),
                name="assistant_connection_patient_identity",
            ),
        ),
        migrations.RunSQL(
            APPROVAL.format(new=", NEW.patient_identity", old=", OLD.patient_identity"),
            APPROVAL.format(new="", old=""),
        ),
        # Last, so that unapplying checks first.
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
