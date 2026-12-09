"""Identifier schemes for patients (patients): the kind "Patients" beside "Clinicians", and the
database rule that a clinician's identifier is recorded under a clinician scheme (patients.0002 has
the reciprocal rule). Unapplying it puts the narrower rule back, and refuses while a patient scheme
exists."""

from django.db import migrations, models

CLINICIAN_SCHEME_KIND = """
CREATE FUNCTION clients_clinician_identifier_scheme_kind() RETURNS trigger AS $$
BEGIN
    -- A scheme's kind never changes (clients.0004), so the kind read here stays true.
    IF (SELECT kind FROM clients_identifierscheme WHERE id = NEW.scheme_id)
        IS DISTINCT FROM 'clinician' THEN
        RAISE EXCEPTION 'A clinician''s identifier is recorded under a clinician identifier scheme.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_identifier_scheme_kind
    BEFORE INSERT ON clients_clinicianidentifier
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_identifier_scheme_kind();
"""
DROP_CLINICIAN_SCHEME_KIND = """
DROP TRIGGER IF EXISTS clients_clinician_identifier_scheme_kind ON clients_clinicianidentifier;
DROP FUNCTION IF EXISTS clients_clinician_identifier_scheme_kind();
"""

REVERSE_GUARD = """
DO $$
DECLARE
    schemes bigint;
BEGIN
    LOCK TABLE clients_identifierscheme IN ACCESS EXCLUSIVE MODE;
    schemes := (SELECT count(*) FROM clients_identifierscheme WHERE kind = 'patient');
    IF schemes > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply clients.0005: % patient identifier schemes are recorded. Run '
            'manage.py migrate to keep them.', schemes
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("clients", "0004_clinician_database_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="identifierscheme",
            name="identifier_scheme_kind",
        ),
        migrations.AlterField(
            model_name="identifierscheme",
            name="kind",
            field=models.CharField(
                choices=[("clinician", "Clinicians"), ("patient", "Patients")],
                default="clinician",
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="identifierscheme",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["clinician", "patient"])),
                name="identifier_scheme_kind",
                violation_error_message="Choose a kind from the list.",
            ),
        ),
        migrations.RunSQL(CLINICIAN_SCHEME_KIND, DROP_CLINICIAN_SCHEME_KIND),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
