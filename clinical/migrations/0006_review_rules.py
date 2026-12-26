"""The database rules of clinical result reviews (clinical.models).

A review is of the latest result of an open order, of a specimen that is not rejected, in an open
case, by someone other than the person who recorded that result. It never changes and is never
deleted. The case and the order are held, as a result's own rules hold them (migration 0004), so a
correction, a cancellation and a rejection are seen. clinical.reviews never does otherwise; the
database refuses it whatever path makes the change. reset_demo and the test runner's flush empty
the table with TRUNCATE, which fires no trigger. Unapplying is refused while a review is recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION clinical_review_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    reviewed clinical_clinicalresult;
    test_order clinical_clinicalorder;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'The review of a clinical result never changes.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO reviewed FROM clinical_clinicalresult WHERE id = NEW.result_id;
    PERFORM clinical_hold_case(o.part_id)
    FROM clinical_clinicalorder o WHERE o.id = reviewed.order_id;
    SELECT * INTO test_order FROM clinical_clinicalorder WHERE id = reviewed.order_id FOR UPDATE;
    IF test_order.cancelled_at IS NOT NULL
        OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = test_order.part_id)
        OR EXISTS (
            SELECT FROM cases_part p JOIN cases_case c ON c.id = p.case_id
            WHERE p.id = test_order.part_id AND c.cancelled_at IS NOT NULL
        )
    THEN
        RAISE EXCEPTION 'A cancelled order, a rejected specimen and a cancelled case take no review.'
            USING ERRCODE = 'check_violation';
    ELSIF EXISTS (
        SELECT FROM clinical_clinicalresult r
        WHERE r.order_id = reviewed.order_id AND r.sequence > reviewed.sequence
    ) OR NEW.reviewed_at < reviewed.recorded_at THEN
        RAISE EXCEPTION 'A review is of the latest result of its order, after it was recorded.'
            USING ERRCODE = 'check_violation';
    ELSIF NEW.reviewed_by_id = reviewed.recorded_by_id THEN
        RAISE EXCEPTION 'Someone other than the person who recorded a result reviews it.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clinical_review_is_kept
    BEFORE INSERT OR UPDATE OR DELETE ON clinical_clinicalresultreview
    FOR EACH ROW EXECUTE FUNCTION clinical_review_is_kept();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE clinical_clinicalresultreview IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM clinical_clinicalresultreview) THEN
        RAISE EXCEPTION 'Refusing to unapply clinical.0006: reviews of clinical results are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER clinical_review_is_kept ON clinical_clinicalresultreview;
DROP FUNCTION clinical_review_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("clinical", "0005_clinical_result_reviews")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
