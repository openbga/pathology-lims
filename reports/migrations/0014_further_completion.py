"""Bind a completed order to the addendum that first reports its results.

The existing release rules still check the exact document, signature, target
and chronology. Nothing changes earlier versions or the signed JSON format.
"""

import django.db.models.deletion
from django.db import migrations, models

CREATE = r"""
-- Triggers of the same kind run in name order. reports_reportversion_follows_history
-- has required READ COMMITTED and locked the report's case. Lock the order next.
CREATE FUNCTION reports_reportversion_further() RETURNS trigger AS $$
DECLARE
    work record;
    reviewed bigint;
    prefix text;
    results text := NEW.content::jsonb #>> '{addition,results}';
BEGIN
    SELECT o.id, o.target_id, c.number || '-FWORK-' || o.sequence AS number,
           e.output_number, e.recorded_at INTO work
    FROM reports_report r
    JOIN cases_case c ON c.id = r.case_id
    JOIN further_work_order o ON o.case_id = c.id
    JOIN further_work_event e ON e.order_id = o.id
    WHERE r.id = NEW.report_id AND e.id = NEW.further_completion_id
      AND c.cancelled_at IS NULL AND o.target_id IS NOT NULL
      AND e.kind = 'completed' AND e.output_number IS NOT NULL
      AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = o.part_id)
    FOR UPDATE OF o;
    IF NOT FOUND OR NEW.kind <> 'addendum' OR NEW.signed_at < work.recorded_at
       OR NEW.further_completion_id IS DISTINCT FROM (
           SELECT id FROM further_work_event WHERE order_id = work.id
           ORDER BY sequence DESC LIMIT 1
       ) THEN
        RAISE EXCEPTION 'Report the current completion on an addendum to the same case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    WITH RECURSIVE chain(id) AS (
        SELECT work.target_id
        UNION ALL
        SELECT v.id FROM reports_reportversion v JOIN chain ON v.replaces_id = chain.id
        WHERE v.report_id = NEW.report_id
    )
    SELECT id INTO reviewed FROM chain
    WHERE NOT EXISTS (SELECT FROM reports_reportversion WHERE replaces_id = chain.id);
    IF reviewed IS NULL OR NEW.supplements_id IS DISTINCT FROM reviewed THEN
        RAISE EXCEPTION 'Review the current version of the report named on the order.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    prefix := 'Further work ' || work.number || ', output ' || work.number
              || '-' || work.output_number || chr(10);
    IF left(results, length(prefix)) IS DISTINCT FROM prefix
       OR normalize(substr(results, length(prefix) + 1), NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Include the order and output identifiers followed by results.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_reportversion_further BEFORE INSERT ON reports_reportversion
    FOR EACH ROW WHEN (NEW.further_completion_id IS NOT NULL)
    EXECUTE FUNCTION reports_reportversion_further();

-- further_event_valid has locked the case and order, in that order. Read the
-- newly committed issue after any wait, including when withdrawing a completion.
CREATE FUNCTION reports_further_issued() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT FROM further_work_event e
        JOIN reports_reportversion v ON v.further_completion_id = e.id
        WHERE e.order_id = NEW.order_id
    ) THEN
        RAISE EXCEPTION 'An issued further-work order is final.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_further_issued BEFORE INSERT ON further_work_event
    FOR EACH ROW EXECUTE FUNCTION reports_further_issued();
"""

DROP = """
DROP TRIGGER reports_further_issued ON further_work_event;
DROP FUNCTION reports_further_issued();
DROP TRIGGER reports_reportversion_further ON reports_reportversion;
DROP FUNCTION reports_reportversion_further();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportversion WHERE further_completion_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0014 with linked further-work results.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("further_work", "0002_history"),
        ("reports", "0013_report_call_log"),
    ]
    operations = [
        migrations.AddField(
            model_name="reportversion",
            name="further_completion",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="issued_version",
                to="further_work.event",
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
