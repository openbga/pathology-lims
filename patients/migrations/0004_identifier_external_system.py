"""The external system a patient's identifier comes from (external_systems.ExternalSystem).

Optional, and part of what the identifier is: a patient holds one active identifier of a scheme,
system, issuer and value, an identifier with no system among them. No identifier has one before this
migration, so the wider constraint accepts every row the earlier one did. The system never changes
once recorded, like the scheme, issuer and value (migration 0002). Unapplying is refused while an
identifier names a system (GUARD, the last operation, so it runs first when unapplying).
"""

import django.db.models.deletion
from django.db import migrations, models

RULES = """
CREATE FUNCTION patients_identifier_system_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.system_id IS DISTINCT FROM OLD.system_id THEN
        RAISE EXCEPTION 'An identifier keeps the external system it was recorded with.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_identifier_system_is_fixed
    BEFORE UPDATE OF system_id ON patients_patientidentifier
    FOR EACH ROW EXECUTE FUNCTION patients_identifier_system_is_fixed();
"""

RULES_REVERSE = """
DROP TRIGGER IF EXISTS patients_identifier_system_is_fixed ON patients_patientidentifier;
DROP FUNCTION IF EXISTS patients_identifier_system_is_fixed();
"""

GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION
            'Unapplying patients.0004_identifier_external_system requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE patients_patientidentifier IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM patients_patientidentifier WHERE system_id IS NOT NULL) THEN
        RAISE EXCEPTION 'patients.0004_identifier_external_system stays applied: patient '
            'identifiers name their external system. Run "manage.py migrate patients" if a '
            'migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("external_systems", "0001_initial"),
        ("patients", "0003_patient_merges"),
    ]

    operations = [
        migrations.AddField(
            model_name="patientidentifier",
            name="system",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="patient_identifiers",
                to="external_systems.externalsystem",
                verbose_name="external system",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="patientidentifier", name="patient_identifier_active"
        ),
        migrations.AddConstraint(
            model_name="patientidentifier",
            constraint=models.UniqueConstraint(
                condition=models.Q(("is_active", True)),
                fields=("patient", "scheme", "system", "issuer_key", "value_key"),
                name="patient_identifier_active",
                nulls_distinct=False,
                violation_error_message="This patient already has this identifier from this "
                "issuer.",
            ),
        ),
        migrations.RunSQL(RULES, RULES_REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
