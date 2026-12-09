"""The database rules of patients, their identifiers and the patient number counter.

A patient keeps its id, its number, whether it is a demonstration record and who recorded it when,
and is deactivated, never deleted. Its
date of birth is never after tomorrow by the database's clock in UTC (patients.services is the
exact rule: not after today in the laboratory's zone). An identifier keeps its id, stays with its
patient and keeps its scheme, issuer and value as written: a wrong one is deactivated and the right
one added; its matching keys, written from the issuer and value when it is saved, never change; its
scheme is a patient scheme. A correction's record of the details it replaced is never changed or
deleted. The number counter only grows and keeps its rows.
patients.services refuses these changes earlier, with a message; the database refuses them
whatever path makes the change (a save, queryset.update, raw SQL). Unapplying it while any of
these records or their history exist is refused.
reset_demo, and the test runner's flush, empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE patients_patient, patients_patientidentifier, patients_patientnumbercounter,
        patients_patientcorrection IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying patients.0002 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM patients_patient)
             + (SELECT count(*) FROM patients_patientidentifier)
             + (SELECT count(*) FROM patients_patientnumbercounter)
             + (SELECT count(*) FROM patients_patientcorrection);
    events := (SELECT count(*) FROM core_auditevent
                WHERE object_type IN ('patients.patient', 'patients.patientidentifier',
                                      'patients.patientcorrection'))
            + (SELECT count(*) FROM core_accessrecord
                WHERE object_type IN ('patients.patient', 'patients.patientidentifier',
                                      'patients.patientcorrection'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply patients.0002: % patients, identifiers, corrections or number '
            'counters and % audit events or access records of them are recorded. Run '
            'manage.py migrate to keep them.', records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION patients_patient_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.is_demonstration IS DISTINCT FROM OLD.is_demonstration
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A patient keeps its id, its number, whether it is a demonstration record '
            'and who recorded it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_patient_is_fixed
    BEFORE UPDATE OF id, number, is_demonstration, created_at, created_by_id ON patients_patient
    FOR EACH ROW EXECUTE FUNCTION patients_patient_is_fixed();

CREATE FUNCTION patients_patient_birth_date() RETURNS trigger AS $$
BEGIN
    -- Conservative by a day: the laboratory's today can be a day ahead of UTC's.
    IF NEW.birth_date > (now() AT TIME ZONE 'UTC')::date + 1 THEN
        RAISE EXCEPTION 'A date of birth cannot be in the future.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_patient_birth_date
    BEFORE INSERT OR UPDATE OF birth_date ON patients_patient
    FOR EACH ROW EXECUTE FUNCTION patients_patient_birth_date();

CREATE FUNCTION patients_identifier_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.patient_id IS DISTINCT FROM OLD.patient_id
        OR NEW.scheme_id IS DISTINCT FROM OLD.scheme_id
        OR NEW.issuer IS DISTINCT FROM OLD.issuer
        OR NEW.value IS DISTINCT FROM OLD.value
        OR NEW.value_key IS DISTINCT FROM OLD.value_key
        OR NEW.issuer_key IS DISTINCT FROM OLD.issuer_key
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'An identifier keeps its id, patient, scheme, issuer and value as written '
            'and their matching keys.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_identifier_is_fixed
    BEFORE UPDATE OF id, patient_id, scheme_id, issuer, value, value_key, issuer_key, created_at,
        created_by_id ON patients_patientidentifier
    FOR EACH ROW EXECUTE FUNCTION patients_identifier_is_fixed();

CREATE FUNCTION patients_identifier_scheme_kind() RETURNS trigger AS $$
BEGIN
    -- A scheme's kind never changes (clients.0004), so the kind read here stays true.
    IF (SELECT kind FROM clients_identifierscheme WHERE id = NEW.scheme_id)
        IS DISTINCT FROM 'patient' THEN
        RAISE EXCEPTION 'A patient''s identifier is recorded under a patient identifier scheme.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_identifier_scheme_kind
    BEFORE INSERT ON patients_patientidentifier
    FOR EACH ROW EXECUTE FUNCTION patients_identifier_scheme_kind();

CREATE FUNCTION patients_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Patients and their identifiers are deactivated, never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_patient_is_kept
    BEFORE DELETE ON patients_patient
    FOR EACH ROW EXECUTE FUNCTION patients_record_is_kept();
CREATE TRIGGER patients_identifier_is_kept
    BEFORE DELETE ON patients_patientidentifier
    FOR EACH ROW EXECUTE FUNCTION patients_record_is_kept();

CREATE FUNCTION patients_correction_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'The details a correction replaced are kept as they were recorded.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_correction_is_kept
    BEFORE UPDATE OR DELETE ON patients_patientcorrection
    FOR EACH ROW EXECUTE FUNCTION patients_correction_is_kept();

CREATE FUNCTION patients_number_counter_only_grows() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A number counter is never deleted.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.key IS DISTINCT FROM OLD.key OR NEW.last < OLD.last THEN
        RAISE EXCEPTION 'A number counter only grows.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER patients_number_counter_only_grows
    BEFORE UPDATE OR DELETE ON patients_patientnumbercounter
    FOR EACH ROW EXECUTE FUNCTION patients_number_counter_only_grows();
"""
DROP = """
DROP TRIGGER IF EXISTS patients_number_counter_only_grows ON patients_patientnumbercounter;
DROP FUNCTION IF EXISTS patients_number_counter_only_grows();
DROP TRIGGER IF EXISTS patients_correction_is_kept ON patients_patientcorrection;
DROP FUNCTION IF EXISTS patients_correction_is_kept();
DROP TRIGGER IF EXISTS patients_identifier_is_kept ON patients_patientidentifier;
DROP TRIGGER IF EXISTS patients_patient_is_kept ON patients_patient;
DROP FUNCTION IF EXISTS patients_record_is_kept();
DROP TRIGGER IF EXISTS patients_identifier_scheme_kind ON patients_patientidentifier;
DROP FUNCTION IF EXISTS patients_identifier_scheme_kind();
DROP TRIGGER IF EXISTS patients_identifier_is_fixed ON patients_patientidentifier;
DROP FUNCTION IF EXISTS patients_identifier_is_fixed();
DROP TRIGGER IF EXISTS patients_patient_birth_date ON patients_patient;
DROP FUNCTION IF EXISTS patients_patient_birth_date();
DROP TRIGGER IF EXISTS patients_patient_is_fixed ON patients_patient;
DROP FUNCTION IF EXISTS patients_patient_is_fixed();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("patients", "0001_initial"),
        ("clients", "0005_patient_identifier_schemes"),
        ("core", "0003_patient_access_kinds"),  # core_accessrecord, which the reverse guard reads
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        # Unapplying refuses while patients or their history exist, before any rule is dropped.
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
