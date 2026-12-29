"""The database rules of returned clinical results (clinical.models).

A return is of the latest result of an open order, of a specimen that is not rejected, in a case
that is not cancelled, while nobody has reviewed that result, by someone who neither recorded nor
confirmed it. It is written waiting and changes once, when someone else confirms the result while
it is still the latest. It is never deleted. A review is refused while a return waits, and by
someone who confirmed the result: migration 0006's rule with those two cases. The case and the
order are held as a result's own rules hold them (migration 0004), so each sees what the other
committed. clinical.reviews and clinical.results never do otherwise; the database refuses it
whatever path makes the change. The table's constraints (migration 0009) keep one waiting return
of a result, both reasons, and the confirmation to someone other than the person who returned it.
reset_demo and the test runner's flush empty the table with TRUNCATE, which fires no trigger.
Unapplying is refused while a return is recorded.
"""

from importlib import import_module

from django.db import migrations

NAME = "FUNCTION clinical_review_is_kept()"
EARLIER = import_module("clinical.migrations.0006_review_rules").CREATE
BODY = EARLIER.split(f"CREATE {NAME}")[1].split("CREATE TRIGGER")[0]
OWN = "    ELSIF NEW.reviewed_by_id = reviewed.recorded_by_id THEN\n"
RETURNED = """    ELSIF EXISTS (
        SELECT FROM clinical_clinicalresultreturn t
        WHERE t.result_id = NEW.result_id AND t.confirmed_at IS NULL
    ) THEN
        RAISE EXCEPTION 'A returned result takes no review until it is corrected or confirmed.'
            USING ERRCODE = 'check_violation';
    ELSIF EXISTS (
        SELECT FROM clinical_clinicalresultreturn t
        WHERE t.result_id = NEW.result_id
            AND (t.confirmed_by_id = NEW.reviewed_by_id OR t.confirmed_at > NEW.reviewed_at)
    ) THEN
        RAISE EXCEPTION 'Someone other than the person who confirmed a result reviews it, later.'
            USING ERRCODE = 'check_violation';
"""

CREATE = (
    f"CREATE OR REPLACE {NAME}"
    + BODY.replace(OWN, RETURNED + OWN)
    + """
CREATE FUNCTION clinical_return_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    returned clinical_clinicalresult;
    test_order clinical_clinicalorder;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'The return of a clinical result is never deleted.'
            USING ERRCODE = 'check_violation';
    ELSIF TG_OP = 'UPDATE' AND (
        OLD.confirmed_at IS NOT NULL OR NEW.confirmed_at IS NULL
        OR (to_jsonb(NEW) - 'confirmed_at' - 'confirmed_by_id' - 'confirm_reason')
            IS DISTINCT FROM
            (to_jsonb(OLD) - 'confirmed_at' - 'confirmed_by_id' - 'confirm_reason')
    ) THEN
        RAISE EXCEPTION 'The return of a clinical result never changes; it is confirmed once.'
            USING ERRCODE = 'check_violation';
    ELSIF TG_OP = 'INSERT' AND NEW.confirmed_at IS NOT NULL THEN
        RAISE EXCEPTION 'A clinical result is returned before anyone confirms it.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO returned FROM clinical_clinicalresult WHERE id = NEW.result_id;
    PERFORM clinical_hold_case(o.part_id)
    FROM clinical_clinicalorder o WHERE o.id = returned.order_id;
    SELECT * INTO test_order FROM clinical_clinicalorder WHERE id = returned.order_id FOR UPDATE;
    IF test_order.cancelled_at IS NOT NULL
        OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = test_order.part_id)
        OR EXISTS (
            SELECT FROM cases_part p JOIN cases_case c ON c.id = p.case_id
            WHERE p.id = test_order.part_id AND c.cancelled_at IS NOT NULL
        )
    THEN
        RAISE EXCEPTION 'A cancelled order, a rejected specimen and a cancelled case take no return.'
            USING ERRCODE = 'check_violation';
    ELSIF EXISTS (
        SELECT FROM clinical_clinicalresult r
        WHERE r.order_id = returned.order_id AND r.sequence > returned.sequence
    ) THEN
        RAISE EXCEPTION 'Only the latest result of an order is returned or confirmed.'
            USING ERRCODE = 'check_violation';
    ELSIF TG_OP = 'UPDATE' THEN
        RETURN NEW;
    ELSIF EXISTS (
        SELECT FROM clinical_clinicalresultreview w WHERE w.result_id = NEW.result_id
    ) THEN
        RAISE EXCEPTION 'A reviewed result is corrected, not returned.'
            USING ERRCODE = 'check_violation';
    ELSIF NEW.returned_by_id = returned.recorded_by_id OR EXISTS (
        SELECT FROM clinical_clinicalresultreturn t
        WHERE t.result_id = NEW.result_id AND t.confirmed_by_id = NEW.returned_by_id
    ) THEN
        RAISE EXCEPTION 'Someone who neither recorded nor confirmed a result returns it.'
            USING ERRCODE = 'check_violation';
    ELSIF NEW.returned_at < returned.recorded_at OR EXISTS (
        SELECT FROM clinical_clinicalresultreturn t
        WHERE t.result_id = NEW.result_id AND t.confirmed_at > NEW.returned_at
    ) THEN
        RAISE EXCEPTION 'A result is returned after it was recorded and last confirmed.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_return_is_kept
    BEFORE INSERT OR UPDATE OR DELETE ON clinical_clinicalresultreturn
    FOR EACH ROW EXECUTE FUNCTION clinical_return_is_kept();
"""
)
REVERSE = f"""
DO $$
BEGIN
    LOCK TABLE clinical_clinicalresultreturn IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM clinical_clinicalresultreturn) THEN
        RAISE EXCEPTION 'Refusing to unapply clinical.0010: returns of clinical results are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER clinical_return_is_kept ON clinical_clinicalresultreturn;
DROP FUNCTION clinical_return_is_kept();
CREATE OR REPLACE {NAME}{BODY}"""


class Migration(migrations.Migration):
    dependencies = [("clinical", "0009_returned_results")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
