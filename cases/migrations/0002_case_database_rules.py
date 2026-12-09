"""The database rules of cases, their parts and the case number counter.

A case keeps its id, its number, its type, the year and sequence its number holds, whether it is a
demonstration record and who accessioned it when; its number is its case type's prefix, two
digits of its year, a hyphen and its sequence; its site belongs to its organization; its clinician has a recorded
affiliation to its organization; its patient, collection day and copied sex and age stay as
accessioned. A number is covered by its series counter. Its collection day is never after
tomorrow by the database's
clock in UTC, and its receipt never more than a day ahead of the database's clock (cases.services
is the exact rule: neither after now in the laboratory's zone). A part keeps its id, its case, its
place and its letter, and its letter is the one its place gives (1 A, 27 AA). Nothing is deleted.
The number counter only grows and keeps its rows.

cases.services refuses these changes earlier, with a message; the database refuses them whatever
path makes the change (a save, queryset.update, raw SQL). It does not decide workflow: that a
chosen organization, clinician or patient is active is the service's rule. Unapplying this
migration while any case, part, counter or their history exists is refused.
reset_demo, and the test runner's flush, empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE cases_case, cases_part, cases_casenumbercounter IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying cases.0002 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM cases_case)
             + (SELECT count(*) FROM cases_part)
             + (SELECT count(*) FROM cases_casenumbercounter);
    events := (SELECT count(*) FROM core_auditevent
                WHERE object_type IN ('cases.case', 'cases.part'))
            + (SELECT count(*) FROM core_accessrecord
                WHERE object_type IN ('cases.case', 'cases.part'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply cases.0002: % cases, parts or number counters and % audit '
            'events or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION cases_require_read_committed() RETURNS void AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Changing case references requires READ COMMITTED.'
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION cases_case_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.submission_id IS DISTINCT FROM OLD.submission_id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.case_type_id IS DISTINCT FROM OLD.case_type_id
        OR NEW.year IS DISTINCT FROM OLD.year
        OR NEW.sequence IS DISTINCT FROM OLD.sequence
        OR NEW.is_demonstration IS DISTINCT FROM OLD.is_demonstration
        OR NEW.patient_id IS DISTINCT FROM OLD.patient_id
        OR NEW.collected_on IS DISTINCT FROM OLD.collected_on
        OR NEW.sex_at_collection_id IS DISTINCT FROM OLD.sex_at_collection_id
        OR NEW.sex_label IS DISTINCT FROM OLD.sex_label
        OR NEW.age_range_upper_years IS DISTINCT FROM OLD.age_range_upper_years
        OR NEW.age_value IS DISTINCT FROM OLD.age_value
        OR NEW.age_unit IS DISTINCT FROM OLD.age_unit
        OR NEW.age_estimated IS DISTINCT FROM OLD.age_estimated
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A case keeps its id, its number and type, whether it is a demonstration '
            'record, its received patient facts and who accessioned it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_is_fixed
    BEFORE UPDATE OF id, submission_id, number, case_type_id, year, sequence, is_demonstration, created_at,
        created_by_id, patient_id, collected_on, sex_at_collection_id, sex_label, age_range_upper_years,
        age_value, age_unit, age_estimated ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_is_fixed();

CREATE FUNCTION cases_case_number_matches() RETURNS trigger AS $$
DECLARE
    prefix text;
BEGIN
    PERFORM cases_require_read_committed();
    -- A case type's prefix never changes once a case uses it (catalog.services, which waits for
    -- the accessioning that holds the type FOR SHARE), so the prefix read here stays true.
    SELECT ct.prefix INTO prefix FROM catalog_casetype ct WHERE ct.id = NEW.case_type_id FOR SHARE;
    IF NEW.number IS DISTINCT FROM
        prefix || lpad((NEW.year % 100)::text, 2, '0') || '-'
            || lpad(NEW.sequence::text, greatest(6, length(NEW.sequence::text)), '0')
    THEN
        RAISE EXCEPTION 'A case number is its case type''s prefix, two digits of its year, a '
            'hyphen and its sequence.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cases_casenumbercounter
        WHERE key = prefix || lpad((NEW.year % 100)::text, 2, '0') AND last >= NEW.sequence) THEN
        RAISE EXCEPTION 'The case number exceeds the sequence issued for its series.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_number_matches
    BEFORE INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_number_matches();

CREATE FUNCTION cases_type_keeps_prefix() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NEW.prefix IS DISTINCT FROM OLD.prefix AND EXISTS (
        SELECT 1 FROM cases_case WHERE case_type_id = OLD.id
    ) THEN
        RAISE EXCEPTION 'A case type used to issue a number keeps its prefix.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_type_keeps_prefix
    BEFORE UPDATE OF prefix ON catalog_casetype
    FOR EACH ROW EXECUTE FUNCTION cases_type_keeps_prefix();

CREATE FUNCTION cases_case_site_of_client() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    -- A site that cases name never moves to another organization (cases_site_keeps_cases), so
    -- the organization read here stays the site's.
    IF NEW.site_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM clients_clientsite s WHERE s.id = NEW.site_id AND s.client_id = NEW.client_id FOR SHARE
    ) THEN
        RAISE EXCEPTION 'A case''s site belongs to its organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_site_of_client
    BEFORE INSERT OR UPDATE OF site_id, client_id ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_site_of_client();

CREATE FUNCTION cases_site_keeps_cases() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NEW.client_id IS DISTINCT FROM OLD.client_id AND EXISTS (
        SELECT 1 FROM cases_case c WHERE c.site_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'A site cases name stays with its organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_site_keeps_cases
    BEFORE UPDATE OF client_id ON clients_clientsite
    FOR EACH ROW EXECUTE FUNCTION cases_site_keeps_cases();

CREATE FUNCTION cases_case_clinician_of_client() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NEW.ordering_clinician_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM clients_clinicianaffiliation
        WHERE clinician_id = NEW.ordering_clinician_id AND client_id = NEW.client_id
    ) THEN
        RAISE EXCEPTION 'The ordering clinician needs an affiliation to the case organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_clinician_of_client
    BEFORE INSERT OR UPDATE OF client_id, ordering_clinician_id ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_clinician_of_client();

CREATE FUNCTION cases_case_copies_patient() RETURNS trigger AS $$
DECLARE
    patient record;
    sex_name text;
    year_end_age integer;
    months integer;
    age_value integer;
    age_unit text := '';
BEGIN
    PERFORM cases_require_read_committed();
    SELECT name INTO sex_name FROM catalog_sexvalue WHERE id = NEW.sex_at_collection_id FOR SHARE;
    SELECT sex_id, birth_date, birth_date_estimated INTO patient
        FROM patients_patient WHERE id = NEW.patient_id FOR SHARE;
    year_end_age := extract(year FROM NEW.collected_on) - extract(year FROM patient.birth_date);
    IF patient.birth_date <= NEW.collected_on THEN
        months := 12 * year_end_age + extract(month FROM NEW.collected_on)
            - extract(month FROM patient.birth_date)
            - (extract(day FROM NEW.collected_on) < extract(day FROM patient.birth_date))::integer;
        IF months >= 24 THEN
            age_value := months / 12;
            age_unit := 'years';
        ELSIF months >= 1 THEN
            age_value := months;
            age_unit := 'months';
        ELSE
            age_value := NEW.collected_on - patient.birth_date;
            age_unit := 'days';
        END IF;
    END IF;
    IF NEW.sex_at_collection_id IS DISTINCT FROM patient.sex_id
        OR NEW.sex_label IS DISTINCT FROM sex_name
        OR NEW.age_range_upper_years IS DISTINCT FROM
            (CASE WHEN year_end_age >= 0 THEN greatest(1, year_end_age) END)
        OR NEW.age_estimated IS DISTINCT FROM
            (NEW.age_range_upper_years IS NOT NULL AND patient.birth_date_estimated)
        OR ((NEW.age_value IS NOT NULL OR NEW.age_unit <> '')
            AND (NEW.age_value IS DISTINCT FROM age_value OR NEW.age_unit IS DISTINCT FROM age_unit)) THEN
        RAISE EXCEPTION 'A case copies its patient''s sex and age on the collection day.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- Fill the private snapshot here. The receipt writer only supplies the public facts.
    NEW.age_value := age_value;
    NEW.age_unit := age_unit;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_copies_patient
    BEFORE INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_copies_patient();

CREATE FUNCTION cases_case_dates() RETURNS trigger AS $$
BEGIN
    -- Conservative by a day: the laboratory's today can be a day ahead of UTC's.
    IF NEW.collected_on > (now() AT TIME ZONE 'UTC')::date + 1 THEN
        RAISE EXCEPTION 'A collection day cannot be in the future.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.received_at > now() + interval '1 day' THEN
        RAISE EXCEPTION 'A receipt cannot be in the future.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_dates
    BEFORE INSERT OR UPDATE OF collected_on, received_at ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_dates();

CREATE FUNCTION cases_part_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.sequence IS DISTINCT FROM OLD.sequence
        OR NEW.designator IS DISTINCT FROM OLD.designator
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A part keeps its id, its case, its letter and who recorded it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_part_is_fixed
    BEFORE UPDATE OF id, case_id, sequence, designator, created_at, created_by_id ON cases_part
    FOR EACH ROW EXECUTE FUNCTION cases_part_is_fixed();

CREATE FUNCTION cases_part_letter() RETURNS trigger AS $$
BEGIN
    IF NEW.designator IS DISTINCT FROM (
        CASE WHEN NEW.sequence <= 26 THEN chr(64 + NEW.sequence)
             ELSE chr(65 + (NEW.sequence - 27) / 26) || chr(65 + (NEW.sequence - 27) % 26)
        END
    ) THEN
        RAISE EXCEPTION 'A part''s letter is the one its place gives: A to Z, then AA.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_part_letter
    BEFORE INSERT ON cases_part
    FOR EACH ROW EXECUTE FUNCTION cases_part_letter();

CREATE FUNCTION cases_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Cases and their parts are never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_is_kept
    BEFORE DELETE ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_record_is_kept();
CREATE TRIGGER cases_part_is_kept
    BEFORE DELETE ON cases_part
    FOR EACH ROW EXECUTE FUNCTION cases_record_is_kept();

CREATE FUNCTION cases_number_counter_only_grows() RETURNS trigger AS $$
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
CREATE TRIGGER cases_number_counter_only_grows
    BEFORE UPDATE OR DELETE ON cases_casenumbercounter
    FOR EACH ROW EXECUTE FUNCTION cases_number_counter_only_grows();
"""

DROP = """
DROP TRIGGER IF EXISTS cases_number_counter_only_grows ON cases_casenumbercounter;
DROP FUNCTION IF EXISTS cases_number_counter_only_grows();
DROP TRIGGER IF EXISTS cases_part_is_kept ON cases_part;
DROP TRIGGER IF EXISTS cases_case_is_kept ON cases_case;
DROP FUNCTION IF EXISTS cases_record_is_kept();
DROP TRIGGER IF EXISTS cases_part_letter ON cases_part;
DROP FUNCTION IF EXISTS cases_part_letter();
DROP TRIGGER IF EXISTS cases_part_is_fixed ON cases_part;
DROP FUNCTION IF EXISTS cases_part_is_fixed();
DROP TRIGGER IF EXISTS cases_case_dates ON cases_case;
DROP FUNCTION IF EXISTS cases_case_dates();
DROP TRIGGER IF EXISTS cases_case_clinician_of_client ON cases_case;
DROP FUNCTION IF EXISTS cases_case_clinician_of_client();
DROP TRIGGER IF EXISTS cases_case_copies_patient ON cases_case;
DROP FUNCTION IF EXISTS cases_case_copies_patient();
DROP TRIGGER IF EXISTS cases_site_keeps_cases ON clients_clientsite;
DROP FUNCTION IF EXISTS cases_site_keeps_cases();
DROP TRIGGER IF EXISTS cases_case_site_of_client ON cases_case;
DROP FUNCTION IF EXISTS cases_case_site_of_client();
DROP TRIGGER IF EXISTS cases_type_keeps_prefix ON catalog_casetype;
DROP FUNCTION IF EXISTS cases_type_keeps_prefix();
DROP TRIGGER IF EXISTS cases_case_number_matches ON cases_case;
DROP FUNCTION IF EXISTS cases_case_number_matches();
DROP TRIGGER IF EXISTS cases_case_is_fixed ON cases_case;
DROP FUNCTION IF EXISTS cases_case_is_fixed();
DROP FUNCTION IF EXISTS cases_require_read_committed();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0001_initial"),
        ("core", "0002_database_rules"),  # core_accessrecord, which the reverse guard reads
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        # Unapplying refuses while cases or their history exist, before any rule is dropped.
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
