"""The database rules of clinical test orders (clinical.models).

An order is placed open, on a clinical specimen that is not rejected, of an open case, whose type
the ordered version of the test accepts, at a version of that test that has result fields. It is never deleted and changes only by its
cancellation, written once. A specimen's type does not change to one that a test with an open order
on it was not performed on when ordered. Both changes hold the case, so neither misses the other.
clinical.services and cases.corrections never do otherwise, and hold the case already; the database
refuses it whatever path makes the change. reset_demo and the test runner's
flush empty the table with TRUNCATE, which fires no trigger. Unapplying is refused while an order is
recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION clinical_version_accepts(version bigint, specimen_type bigint) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM catalog_clinicaltestversion v
        WHERE v.id = version AND v.data #> '{test,specimen_types}'
            @> jsonb_build_array(jsonb_build_object('id', specimen_type))
    )
$$;

CREATE FUNCTION clinical_hold_case(part bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = (SELECT p.case_id FROM cases_part p WHERE p.id = part)
        FOR UPDATE;
END;
$$;

CREATE FUNCTION clinical_order_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM clinical_hold_case(NEW.part_id);
        IF NEW.cancelled_at IS NOT NULL THEN
            RAISE EXCEPTION 'A clinical test order is placed open.' USING ERRCODE = 'check_violation';
        ELSIF NOT EXISTS (
            SELECT FROM catalog_clinicaltestversion v
            WHERE v.id = NEW.test_version_id AND v.test_id = NEW.test_id
                AND jsonb_array_length(v.data #> '{test,fields}') > 0
        ) THEN
            RAISE EXCEPTION 'An order names a version of its own test that has result fields.'
                USING ERRCODE = 'check_violation';
        ELSIF NOT EXISTS (
            SELECT FROM cases_clinicalspecimen s
            WHERE s.part_id = NEW.part_id
                AND clinical_version_accepts(NEW.test_version_id, s.specimen_type_id)
        ) THEN
            RAISE EXCEPTION 'A test is ordered on a clinical specimen of a type it accepts.'
                USING ERRCODE = 'check_violation';
        ELSIF EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = NEW.part_id)
            OR EXISTS (
                SELECT FROM cases_part p JOIN cases_case c ON c.id = p.case_id
                WHERE p.id = NEW.part_id AND c.cancelled_at IS NOT NULL
            )
        THEN
            RAISE EXCEPTION 'A rejected specimen and a cancelled case take no test order.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF TG_OP = 'DELETE' OR OLD.cancelled_at IS NOT NULL OR NEW.cancelled_at IS NULL
        OR (to_jsonb(NEW) - 'cancelled_at' - 'cancelled_by_id' - 'cancel_reason')
            IS DISTINCT FROM (to_jsonb(OLD) - 'cancelled_at' - 'cancelled_by_id' - 'cancel_reason')
    THEN
        RAISE EXCEPTION 'A clinical test order never changes; it is cancelled once, with a reason.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_order_is_kept
    BEFORE INSERT OR UPDATE OR DELETE ON clinical_clinicalorder
    FOR EACH ROW EXECUTE FUNCTION clinical_order_is_kept();

CREATE FUNCTION clinical_specimen_type_fits_orders() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM clinical_hold_case(NEW.part_id);
    IF EXISTS (
        SELECT FROM clinical_clinicalorder o
        WHERE o.part_id = NEW.part_id AND o.cancelled_at IS NULL
            AND NOT clinical_version_accepts(o.test_version_id, NEW.specimen_type_id)
    ) THEN
        RAISE EXCEPTION 'An open test order on this specimen is not performed on that type.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_specimen_type_fits_orders
    BEFORE UPDATE OF specimen_type_id ON cases_clinicalspecimen
    FOR EACH ROW WHEN (NEW.specimen_type_id IS DISTINCT FROM OLD.specimen_type_id)
    EXECUTE FUNCTION clinical_specimen_type_fits_orders();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE clinical_clinicalorder IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM clinical_clinicalorder) THEN
        RAISE EXCEPTION 'Refusing to unapply clinical.0002: clinical test orders are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER clinical_specimen_type_fits_orders ON cases_clinicalspecimen;
DROP FUNCTION clinical_specimen_type_fits_orders();
DROP TRIGGER clinical_order_is_kept ON clinical_clinicalorder;
DROP FUNCTION clinical_order_is_kept();
DROP FUNCTION clinical_hold_case(bigint);
DROP FUNCTION clinical_version_accepts(bigint, bigint);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("clinical", "0001_clinical_orders"),
        ("requisitions", "0004_receipt_confirmation"),
    ]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
