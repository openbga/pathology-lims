"""The database rules of clinical test results (clinical.models).

A result is recorded on an open order, of a specimen that is not rejected, in an open case, and is
the next in the order's sequence. It holds one value for every result field of the version the test
was ordered at when its transaction commits, each of that field's kind: a number with no more
decimal places than the field reports, a choice from its list, or text. Neither a result nor a
value changes or is deleted, and because every field has its value, none is added later. The order
is held, so two results never take the same place and a cancellation is seen. clinical.results
never does otherwise; the database refuses it whatever path makes the change. reset_demo and the
test runner's flush empty the tables with TRUNCATE, which fires no trigger. Unapplying is refused
while a result is recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION clinical_result_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    test_order clinical_clinicalorder;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'A clinical result never changes; a correction is recorded after it.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM clinical_hold_case(o.part_id) FROM clinical_clinicalorder o WHERE o.id = NEW.order_id;
    SELECT * INTO test_order FROM clinical_clinicalorder WHERE id = NEW.order_id FOR UPDATE;
    IF test_order.cancelled_at IS NOT NULL
        OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = test_order.part_id)
        OR EXISTS (
            SELECT FROM cases_part p JOIN cases_case c ON c.id = p.case_id
            WHERE p.id = test_order.part_id AND c.cancelled_at IS NOT NULL
        )
    THEN
        RAISE EXCEPTION 'A cancelled order, a rejected specimen and a cancelled case take no result.'
            USING ERRCODE = 'check_violation';
    ELSIF NEW.recorded_at < test_order.ordered_at OR NEW.sequence <> 1 + (
        SELECT count(*) FROM clinical_clinicalresult r WHERE r.order_id = NEW.order_id
    ) THEN
        RAISE EXCEPTION 'A result is the next of its order, recorded after the order was placed.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_result_is_kept
    BEFORE INSERT OR UPDATE OR DELETE ON clinical_clinicalresult
    FOR EACH ROW EXECUTE FUNCTION clinical_result_is_kept();

CREATE FUNCTION clinical_result_fields(result bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT v.data #> '{test,fields}'
    FROM clinical_clinicalresult r
    JOIN clinical_clinicalorder o ON o.id = r.order_id
    JOIN catalog_clinicaltestversion v ON v.id = o.test_version_id
    WHERE r.id = result
$$;

CREATE FUNCTION clinical_value_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    line jsonb;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'A clinical result never changes; a correction is recorded after it.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT entry INTO line
    FROM jsonb_array_elements(clinical_result_fields(NEW.result_id)) entry
    WHERE (entry ->> 'id')::bigint = NEW.field_id;
    IF line IS NULL OR NOT coalesce(CASE line ->> 'kind'
        WHEN 'numeric' THEN NEW.number <> 'NaN'
            AND NEW.number = round(NEW.number, (line ->> 'decimals')::integer)
        WHEN 'choice' THEN NEW.number IS NULL AND line -> 'choices' ? NEW.text
        WHEN 'text' THEN NEW.number IS NULL
    END, false) THEN
        RAISE EXCEPTION 'A result value is of a field of the test as ordered, and of its kind.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_value_is_kept
    BEFORE INSERT OR UPDATE OR DELETE ON clinical_clinicalresultvalue
    FOR EACH ROW EXECUTE FUNCTION clinical_value_is_kept();

CREATE FUNCTION clinical_result_is_whole() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM clinical_clinicalresultvalue WHERE result_id = NEW.id)
        <> jsonb_array_length(clinical_result_fields(NEW.id)) THEN
        RAISE EXCEPTION 'A clinical result has a value for every field of the test as ordered.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER clinical_result_is_whole
    AFTER INSERT ON clinical_clinicalresult
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION clinical_result_is_whole();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE clinical_clinicalresult IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM clinical_clinicalresult) THEN
        RAISE EXCEPTION 'Refusing to unapply clinical.0004: clinical results are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER clinical_result_is_whole ON clinical_clinicalresult;
DROP FUNCTION clinical_result_is_whole();
DROP TRIGGER clinical_value_is_kept ON clinical_clinicalresultvalue;
DROP FUNCTION clinical_value_is_kept();
DROP FUNCTION clinical_result_fields(bigint);
DROP TRIGGER clinical_result_is_kept ON clinical_clinicalresult;
DROP FUNCTION clinical_result_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("clinical", "0003_clinical_results")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
