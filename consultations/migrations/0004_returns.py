"""Pair physical consultation returns with their custody, history and audit records."""

from importlib import import_module

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RETURN = r"""
CREATE TRIGGER consultations_keep_return BEFORE UPDATE OR DELETE ON consultations_returnbatch
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER consultations_keep_return_line BEFORE UPDATE OR DELETE ON consultations_returnline
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER consultations_keep_return_step BEFORE UPDATE OR DELETE ON consultations_returnrevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE VIEW consultations_returned AS
    SELECT l.id, l.receipt_id, l.batch_id, l.sent_id,
           r.consultation_id, r.part_id, r.kind, r.block_id, r.slide_id
    FROM consultations_returnline l JOIN consultations_receiptline r ON r.id = l.receipt_id
    WHERE NOT EXISTS (
        SELECT FROM consultations_returnrevision v WHERE v.batch_id = l.batch_id AND v.action = 'voided'
    );

CREATE FUNCTION consultations_receipt_for(subject bigint, material text, item bigint)
RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT id FROM consultations_receiptline
    WHERE consultation_id = subject AND (
        (material = 'part' AND kind = 'tissue' AND part_id = item)
        OR (material = 'block' AND block_id = item)
        OR (material = 'slide' AND slide_id = item)
    );
$$;

-- Cancellation and rejection end the affected recuts and orders. A run
-- still accounts for its counted members until its result or end.
CREATE FUNCTION consultations_releasable(receipt bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM consultations_receiptline r JOIN cases_case c ON c.id = r.consultation_id
        LEFT JOIN requisitions_rejectedpart p ON p.part_id = r.part_id
        WHERE r.id = receipt AND (
            c.cancelled_at IS NOT NULL OR p.part_id IS NOT NULL
            OR EXISTS (SELECT FROM reports_report a JOIN reports_reportversion v ON v.report_id = a.id
                       WHERE a.case_id = c.id)
            OR EXISTS (SELECT FROM histology_block WHERE id = r.block_id AND withdrawn_at IS NOT NULL)
            OR EXISTS (SELECT FROM histology_slide WHERE id = r.slide_id AND rejected_at IS NOT NULL)
        ) AND NOT EXISTS (
            SELECT FROM processing_member m JOIN processing_expected e ON e.id = m.expected_id
            WHERE e.block_id = r.block_id AND NOT EXISTS (SELECT FROM processing_end WHERE run_id = e.run_id)
        ) AND NOT EXISTS (
            SELECT FROM stain_runs_member m JOIN stain_runs_expected e ON e.id = m.expected_id
            WHERE m.slide_id = r.slide_id AND NOT EXISTS (SELECT FROM stain_runs_result WHERE run_id = e.run_id)
        ) AND (c.cancelled_at IS NOT NULL OR p.part_id IS NOT NULL OR (
            NOT EXISTS (
                SELECT FROM histology_slide s
                WHERE (s.id = r.slide_id OR s.block_id = r.block_id) AND s.to_cut_again
                  AND NOT EXISTS (SELECT FROM histology_slide WHERE replaces_id = s.id)
            ) AND NOT EXISTS (
                SELECT FROM further_work_order o LEFT JOIN histology_slide s ON s.id = o.slide_id
                WHERE o.case_id = c.id
                  AND (o.block_id = r.block_id OR o.slide_id = r.slide_id OR s.block_id = r.block_id)
                  AND coalesce((SELECT kind FROM further_work_event WHERE order_id = o.id
                                ORDER BY sequence DESC LIMIT 1), '') NOT IN ('completed','cancelled')
            )
        ))
    );
$$;

-- Take the same authority as accession plus custody of each selected kind.
-- A direct writer may already own a case or an item. Never wait in reverse order.
CREATE FUNCTION consultations_return_writer(person bigint, bench boolean, supervisor boolean)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    roles text[];
BEGIN
    SELECT array_agg(name) INTO roles FROM (
        SELECT g.name FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.is_active AND u.client_id IS NULL
        FOR SHARE OF u, m, g NOWAIT
    ) available;
    IF roles IS NULL OR NOT (
        roles && ARRAY['admin','supervisor'] OR (
            NOT supervisor AND 'client_services' = ANY(roles) AND (
                NOT bench OR roles && ARRAY['pathologist','pathologists_assistant','histotechnologist']
            )
        )
    ) THEN
        RAISE EXCEPTION 'Check the authority of the staff member recording this return.'
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$;

CREATE FUNCTION consultations_return_start() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source consultations_sourcerevision;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO source FROM consultations_sourcerevision WHERE id = NEW.source_id;
    PERFORM FROM clients_client WHERE id = source.client_id FOR SHARE NOWAIT;
    PERFORM FROM clients_clientsite WHERE id = source.site_id FOR SHARE NOWAIT;
    PERFORM FROM custody_location l JOIN custody_locationrevision r ON r.location_id = l.id
        WHERE r.id = NEW.location_revision_id AND l.revision = r.revision
          AND l.kind = 'external' AND l.is_active FOR SHARE OF l NOWAIT;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Choose a current outside location.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case WHERE id = source.consultation_id AND client_id = NEW.confirmed_client_id
        AND site_id IS NOT DISTINCT FROM source.site_id FOR UPDATE NOWAIT;
    IF NOT FOUND OR source.client_id <> NEW.confirmed_client_id OR EXISTS (
        SELECT FROM consultations_sourcerevision WHERE previous_id = NEW.source_id
    ) THEN
        RAISE EXCEPTION 'Confirm the location for this consultation’s referring organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_return_start BEFORE INSERT ON consultations_returnbatch
    FOR EACH ROW EXECUTE FUNCTION consultations_return_start();

CREATE FUNCTION consultations_return_step() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    received timestamptz;
    original consultations_returnrevision;
    prior consultations_returnrevision;
    carrier_changed boolean;
    valid_date boolean;
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM consultations_return_writer(NEW.actor_id, EXISTS (
        SELECT FROM consultations_returnline l JOIN consultations_receiptline r ON r.id = l.receipt_id
        WHERE l.batch_id = NEW.batch_id AND r.kind <> 'tissue'
    ), NEW.action = 'voided');
    SELECT c.id, c.received_at INTO subject, received FROM consultations_returnbatch b
        JOIN consultations_sourcerevision s ON s.id = b.source_id
        JOIN cases_case c ON c.id = s.consultation_id
        WHERE b.id = NEW.batch_id AND c.patient_id = NEW.patient_id FOR UPDATE OF c NOWAIT;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Choose a return on this case.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM consultations_returnbatch WHERE id = NEW.batch_id FOR UPDATE NOWAIT;
    SELECT * INTO original FROM consultations_returnrevision WHERE batch_id = NEW.batch_id AND sequence = 1;
    SELECT * INTO prior FROM consultations_returnrevision WHERE batch_id = NEW.batch_id
        ORDER BY sequence DESC LIMIT 1;
    carrier_changed := (NEW.returned_on, NEW.carrier) IS DISTINCT FROM (prior.returned_on, prior.carrier);
    IF NEW.recorded_at <> statement_timestamp() OR NEW.recorded_at < prior.recorded_at
       OR NEW.sequence <> coalesce(prior.sequence, 0) + 1 OR prior.action = 'voided'
       OR normalize(NEW.carrier, NFKC) !~ '\S' OR NEW.carrier ~ '[[:cntrl:]]'
       OR (NEW.sequence > 1 AND (normalize(NEW.reason, NFKC) !~ '\S'
          OR translate(NEW.reason, E'\t\n', '') ~ '[[:cntrl:]]'
          OR NEW.time_zone <> original.time_zone
          OR (NEW.action = 'corrected') <> carrier_changed
          OR (SELECT count(*) FROM consultations_returned WHERE batch_id = NEW.batch_id)
             <> (SELECT item_count FROM consultations_returnbatch WHERE id = NEW.batch_id)
          OR EXISTS (
              SELECT FROM consultations_returnline l JOIN custody_custodyevent e ON e.previous_id = l.sent_id
              WHERE l.batch_id = NEW.batch_id AND e.action <> 'observed'
          ))) THEN
        RAISE EXCEPTION 'Append an attributed correction to the latest effective return.'
            USING ERRCODE = 'check_violation';
    END IF;
    BEGIN
        valid_date := NEW.returned_on BETWEEN reports_local_time(received, NEW.time_zone)::date
            AND reports_local_time(coalesce(original.recorded_at, NEW.recorded_at), NEW.time_zone)::date
            AND NOT EXISTS (
                SELECT FROM consultations_returnline l JOIN custody_custodyevent e ON e.id = l.sent_id
                JOIN custody_custodyevent p ON p.id = e.previous_id
                WHERE l.batch_id = NEW.batch_id AND reports_local_time(p.handled_at, NEW.time_zone)::date
                    > NEW.returned_on
            );
    EXCEPTION WHEN invalid_parameter_value THEN
        valid_date := false;
    END;
    IF valid_date IS NOT TRUE THEN
        RAISE EXCEPTION 'Check the date against receipt, handling and recording.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'consultations_return_date';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_return_step BEFORE INSERT ON consultations_returnrevision
    FOR EACH ROW EXECUTE FUNCTION consultations_return_step();

CREATE FUNCTION consultations_return_line() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    receipt consultations_receiptline;
    sent custody_custodyevent;
BEGIN
    SELECT r.* INTO receipt FROM consultations_receiptline r
        JOIN consultations_receiptrevision v ON v.line_id = r.id
        WHERE r.id = NEW.receipt_id AND v.id = NEW.receipt_revision_id
          AND NOT EXISTS (SELECT FROM consultations_receiptrevision WHERE previous_id = v.id);
    SELECT e.* INTO sent FROM custody_custodyevent e WHERE e.id = NEW.sent_id AND e.xmin = NEW.xmin;
    IF receipt.id IS NULL OR sent.id IS NULL OR sent.action <> 'sent'
       OR consultations_receipt_for(sent.case_id, sent.kind, sent.item_id) IS DISTINCT FROM receipt.id
       OR NOT consultations_releasable(receipt.id)
       OR EXISTS (SELECT FROM consultations_returned WHERE receipt_id = receipt.id AND id <> NEW.id)
       OR EXISTS (SELECT FROM custody_custodyevent WHERE previous_id = sent.id AND action <> 'observed')
       OR NOT EXISTS (
           SELECT FROM consultations_returnbatch b JOIN consultations_sourcerevision s ON s.id = b.source_id
           JOIN consultations_returnrevision v ON v.batch_id = b.id
           JOIN custody_custodyevent p ON p.id = sent.previous_id
           WHERE b.id = NEW.batch_id AND b.xmin = NEW.xmin AND v.xmin = NEW.xmin AND v.sequence = 1
             AND s.consultation_id = receipt.consultation_id AND b.location_revision_id = sent.destination_id
             AND v.actor_id = sent.actor_id AND v.actor_id = sent.handler_id AND v.actor_id = sent.relinquished_by_id
             AND sent.occurred_at >= v.recorded_at
             AND v.returned_on >= reports_local_time(p.handled_at, v.time_zone)::date
             AND NOT EXISTS (SELECT FROM consultations_sourcerevision WHERE previous_id = s.id)
       ) THEN
        RAISE EXCEPTION 'Each eligible receipt needs its own new handover to the confirmed destination.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM consultations_return_writer(sent.actor_id, receipt.kind <> 'tissue', false);
    RETURN NULL;
END;
$$;
CREATE TRIGGER consultations_return_line AFTER INSERT ON consultations_returnline
    FOR EACH ROW EXECUTE FUNCTION consultations_return_line();

-- Keep the upper bound even if the parent check has already run via SET CONSTRAINTS.
CREATE FUNCTION consultations_return_size() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM (SELECT DISTINCT batch_id FROM added) a JOIN consultations_returnbatch b ON b.id = a.batch_id
        WHERE (SELECT count(*) FROM consultations_returnline WHERE batch_id = b.id) > b.item_count
           OR EXISTS (SELECT FROM consultations_returnrevision WHERE batch_id = b.id AND sequence > 1)
    ) THEN
        RAISE EXCEPTION 'Keep the original return roster.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER consultations_return_size AFTER INSERT ON consultations_returnline
    REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION consultations_return_size();
"""

CUSTODY = """
-- Return true only for a received item's narrowly paired send or its void.
-- Every other handling still goes through the ordinary rejection checks.
CREATE FUNCTION consultations_transfer(e custody_custodyevent) RETURNS boolean LANGUAGE plpgsql AS $$
DECLARE
    receipt bigint;
    sent custody_custodyevent;
BEGIN
    IF NOT EXISTS (SELECT FROM consultations_consultation WHERE case_id = e.case_id) THEN
        RETURN false;
    END IF;
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = e.case_id FOR SHARE NOWAIT;
    IF e.kind = 'part' AND EXISTS (SELECT FROM cases_part WHERE id = e.item_id AND containers IS NULL) THEN
        RAISE EXCEPTION 'A grouping has no physical container.' USING ERRCODE = 'check_violation';
    END IF;
    receipt := consultations_receipt_for(e.case_id, e.kind, e.item_id);
    IF receipt IS NULL THEN
        -- Accession places each new item immediately before creating its receipt.
        IF (e.action <> 'placed' OR e.previous_id IS NOT NULL) AND (
            e.kind = 'part' OR (e.kind = 'block' AND EXISTS (
                SELECT FROM histology_block WHERE id = e.item_id AND received
            )) OR (e.kind = 'slide' AND EXISTS (
                SELECT FROM histology_slide WHERE id = e.item_id AND kind = 'received'
            ))
        ) THEN
            RAISE EXCEPTION 'Record the consultation receipt before handling it.'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN false;
    END IF;
    SELECT * INTO sent FROM custody_custodyevent WHERE id = e.previous_id AND action = 'sent';
    IF e.action = 'sent' OR sent.id IS NOT NULL THEN
        PERFORM FROM custody_location loc JOIN custody_locationrevision r ON r.location_id = loc.id
            WHERE r.id IN (e.source_id, e.destination_id) ORDER BY loc.id FOR SHARE OF loc NOWAIT;
        IF NOT EXISTS (
            SELECT FROM custody_locationrevision r JOIN custody_location c ON c.id = r.location_id
            WHERE r.id = e.source_id AND r.revision = c.revision
              AND (r.kind = 'external') = (sent.id IS NOT NULL)
        ) OR NOT EXISTS (
            SELECT FROM custody_locationrevision r JOIN custody_location c ON c.id = r.location_id
            WHERE r.id = e.destination_id AND r.revision = c.revision AND c.is_active
              AND (r.kind = 'external') = (sent.id IS NULL)
        ) THEN
            RAISE EXCEPTION 'Verify the current custody endpoints for this return.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF sent.id IS NULL THEN
            IF EXISTS (SELECT FROM consultations_returned WHERE receipt_id = receipt)
               OR NOT consultations_releasable(receipt) THEN
                RAISE EXCEPTION 'Return only eligible material still held by the laboratory.'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF e.action <> 'corrected' OR e.handler_specified OR NOT EXISTS (
            SELECT FROM consultations_returnline l JOIN consultations_returnrevision v ON v.batch_id = l.batch_id
            JOIN custody_locationrevision origin ON origin.id = sent.source_id
            JOIN custody_locationrevision restored ON restored.location_id = origin.location_id
            WHERE l.sent_id = sent.id AND l.receipt_id = receipt AND restored.id = e.destination_id
              AND v.action = 'voided' AND v.actor_id = e.actor_id AND v.reason = e.reason
        ) THEN
            RAISE EXCEPTION 'Only a void can correct a consultation return.'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN true;
    END IF;
    IF NOT stain_runs_open_case(e.case_id) OR e.destination_id IS NULL
       OR EXISTS (SELECT FROM consultations_returned WHERE receipt_id = receipt)
       OR EXISTS (SELECT FROM custody_locationrevision WHERE id = e.destination_id AND kind = 'external')
       OR (e.kind = 'block' AND EXISTS (SELECT FROM histology_block WHERE id = e.item_id AND withdrawn_at IS NOT NULL))
       OR (e.kind = 'slide' AND EXISTS (SELECT FROM histology_slide WHERE id = e.item_id AND rejected_at IS NOT NULL))
       OR (e.action = 'corrected' AND EXISTS (
           SELECT FROM custody_custodyevent p JOIN consultations_returnline l ON l.sent_id = p.previous_id
           WHERE p.id = e.previous_id
       )) THEN
        RAISE EXCEPTION 'Use the dedicated return history for this receipt.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN false;
END;
$$;

-- An ordinary manual transfer for other material remains independent.
-- Compare the custody row's own xmin to the matching line or void and audit.
CREATE FUNCTION consultations_transfer_pair() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF consultations_receipt_for(NEW.case_id, NEW.kind, NEW.item_id) IS NULL THEN
        RETURN NULL;
    END IF;
    IF NEW.action = 'sent' THEN
        IF NOT EXISTS (SELECT FROM consultations_returnline l WHERE l.sent_id = NEW.id AND l.xmin = NEW.xmin) THEN
            RAISE EXCEPTION 'Pair this custody send with its consultation return.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF EXISTS (SELECT FROM consultations_returnline WHERE sent_id = NEW.previous_id) THEN
        IF NOT EXISTS (
            SELECT FROM consultations_returnline l JOIN consultations_returnrevision v ON v.batch_id = l.batch_id
            WHERE l.sent_id = NEW.previous_id AND v.xmin = NEW.xmin AND v.action = 'voided'
              AND v.actor_id = NEW.actor_id AND v.reason = NEW.reason
        ) THEN
            RAISE EXCEPTION 'Pair this custody correction with its void.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        RETURN NULL;
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a WHERE a.object_type = 'custody.custodyevent' AND a.object_id = NEW.id::text
          AND a.xmin = NEW.xmin AND a.action = 'custody.recorded' AND a.actor_id = NEW.actor_id
          AND a.reason = NEW.reason AND a.before = '{}'::jsonb AND a.after = jsonb_build_object(
              'case', NEW.case_id, 'kind', NEW.kind, 'item', NEW.item_id, 'action', NEW.action,
              'previous', NEW.previous_id, 'source_revision', NEW.source_id,
              'destination_revision', NEW.destination_id, 'scan', NULL, 'checked_slide', NULL
          )
    ) THEN
        RAISE EXCEPTION 'Record the custody evidence and its audit together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_transfer_pair AFTER INSERT ON custody_custodyevent
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.action IN ('sent','corrected'))
    EXECUTE FUNCTION consultations_transfer_pair();

CREATE FUNCTION consultations_return_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.item_count <> (SELECT count(*) FROM consultations_returnline WHERE batch_id = NEW.id)
       OR NOT EXISTS (SELECT FROM consultations_returnrevision v WHERE v.batch_id = NEW.id
                      AND v.sequence = 1 AND v.xmin = NEW.xmin) THEN
        RAISE EXCEPTION 'Record the complete roster and original return together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_return_complete AFTER INSERT ON consultations_returnbatch
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_return_complete();

CREATE FUNCTION consultations_return_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.action = 'voided' AND EXISTS (
        SELECT FROM consultations_returnline l WHERE l.batch_id = NEW.batch_id AND NOT EXISTS (
            SELECT FROM custody_custodyevent e WHERE e.previous_id = l.sent_id AND e.xmin = NEW.xmin
              AND e.action = 'corrected' AND e.actor_id = NEW.actor_id AND e.reason = NEW.reason
        )
    ) THEN
        RAISE EXCEPTION 'Correct the custody of every item in a voided return.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a JOIN consultations_returnbatch b ON b.id = NEW.batch_id
        JOIN consultations_sourcerevision s ON s.id = b.source_id
        WHERE a.object_type = 'consultations.returnrevision' AND a.object_id = NEW.id::text
          AND a.xmin = NEW.xmin AND a.actor_id = NEW.actor_id
          AND a.action = CASE NEW.action WHEN 'returned' THEN 'consultation.returned'
              WHEN 'corrected' THEN 'consultation.return_corrected' ELSE 'consultation.return_voided' END
          AND a.reason = '' AND a.before = '{}'::jsonb AND a.after = jsonb_build_object(
              'case', s.consultation_id, 'batch', b.id, 'sequence', NEW.sequence, 'source', b.source_id,
              'client', b.confirmed_client_id, 'location_revision', b.location_revision_id, 'items', b.item_count
          )
    ) THEN
        RAISE EXCEPTION 'Record the consultation return and its audit together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER consultations_return_audit AFTER INSERT ON consultations_returnrevision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION consultations_return_audit();

CREATE FUNCTION consultations_no_referral() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF consultations_receipt_for(
        (SELECT case_id FROM referrals_dispatch WHERE id = NEW.dispatch_id), NEW.kind, NEW.item_id
    ) IS NOT NULL THEN
        RAISE EXCEPTION 'An outside receipt cannot be sent out as a referral.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_no_referral BEFORE INSERT ON referrals_dispatchline
    FOR EACH ROW EXECUTE FUNCTION consultations_no_referral();
"""

# Reuse the lock and rejection logic, including every original trigger
# on scans, runs, checks, cuts, withdrawals and order steps.
previous = import_module("consultations.migrations.0003_material_rules").previous
GUARDS = import_module("referrals.migrations.0003_internal_work").CREATE
OLD_MATERIAL = previous(
    import_module("stain_runs.migrations.0004_material_guards").CREATE, "stations_check_material"
)
OLD_INTERNAL = previous(GUARDS, "referrals_require_internal")
OLD_MATCH = previous(GUARDS, "referrals_check_match")
OLD_ORDER = previous(GUARDS, "referrals_check_order")


def extend(sql, anchor, extra):
    if sql.count(anchor) != 1:
        raise RuntimeError("Expected the earlier material guard.")
    return sql.replace(anchor, anchor + extra)


MATERIAL = extend(
    OLD_MATERIAL,
    "ELSIF TG_TABLE_NAME = 'custody_custodyevent' THEN",
    """
        IF consultations_transfer(NEW) THEN
            RETURN NEW;
        END IF;""",
)
INTERNAL = extend(
    OLD_INTERNAL,
    "USING ERRCODE = 'check_violation', CONSTRAINT = rule;\n    END IF;",
    """
    IF EXISTS (
        SELECT FROM consultations_returned WHERE consultation_id = subject
          AND (block_id = ANY(blocks) OR slide_id = ANY(slides))
    ) THEN
        RAISE EXCEPTION 'A returned item is no longer available for local work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = rule;
    END IF;""",
)
MATCH = extend(
    OLD_MATCH,
    "PERFORM referrals_require_internal(NEW.case_id, blocks, slides, TG_NAME);",
    """
    IF TG_TABLE_NAME = 'stations_scan' THEN
        IF EXISTS (SELECT FROM consultations_returned WHERE consultation_id = NEW.case_id
            AND kind = 'tissue' AND (
                (NEW.source_kind = 'part' AND part_id = NEW.source_id) OR
                (NEW.scanned_kind = 'part' AND part_id = NEW.scanned_id)
            )) THEN
            RAISE EXCEPTION 'A returned container cannot be counted.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;""",
)
ORDER = extend(
    OLD_ORDER,
    "request.case_id, ARRAY[request.block_id], ARRAY[request.slide_id, output], TG_NAME\n    );",
    """
    IF EXISTS (
        SELECT FROM histology_slide s JOIN consultations_returned r ON r.block_id = s.block_id
        WHERE s.id = request.slide_id
    ) THEN
        RAISE EXCEPTION 'The source block has been returned to the referring laboratory.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;""",
)

REVERSE = (
    """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE consultations_returnbatch, consultations_returnline, consultations_returnrevision
        IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM consultations_returnbatch)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'consultations.returnrevision') THEN
        RAISE EXCEPTION 'Consultation return history must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
    + OLD_ORDER
    + OLD_MATCH
    + OLD_INTERNAL
    + OLD_MATERIAL
    + """
DROP TRIGGER consultations_no_referral ON referrals_dispatchline;
DROP FUNCTION consultations_no_referral();
DROP TRIGGER consultations_return_audit ON consultations_returnrevision;
DROP FUNCTION consultations_return_audit();
DROP TRIGGER consultations_return_complete ON consultations_returnbatch;
DROP FUNCTION consultations_return_complete();
DROP TRIGGER consultations_transfer_pair ON custody_custodyevent;
DROP FUNCTION consultations_transfer_pair();
DROP FUNCTION consultations_transfer(custody_custodyevent);
DROP TRIGGER consultations_return_size ON consultations_returnline;
DROP FUNCTION consultations_return_size();
DROP TRIGGER consultations_return_line ON consultations_returnline;
DROP FUNCTION consultations_return_line();
DROP TRIGGER consultations_return_step ON consultations_returnrevision;
DROP FUNCTION consultations_return_step();
DROP TRIGGER consultations_return_start ON consultations_returnbatch;
DROP FUNCTION consultations_return_start();
DROP FUNCTION consultations_return_writer(bigint,boolean,boolean);
DROP FUNCTION consultations_releasable(bigint);
DROP FUNCTION consultations_receipt_for(bigint,text,bigint);
DROP VIEW consultations_returned;
DROP TRIGGER consultations_keep_return_step ON consultations_returnrevision;
DROP TRIGGER consultations_keep_return_line ON consultations_returnline;
DROP TRIGGER consultations_keep_return ON consultations_returnbatch;
"""
)


class Migration(migrations.Migration):
    dependencies = [
        ("clients", "0006_report_notices"),
        ("consultations", "0003_material_rules"),
        ("custody", "0001_initial"),
        ("patients", "0003_patient_merges"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReturnBatch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("item_count", models.PositiveIntegerField()),
                (
                    "confirmed_client",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.client",
                    ),
                ),
                (
                    "location_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.locationrevision",
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="consultations.sourcerevision",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReturnLine",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "batch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="consultations.returnbatch",
                    ),
                ),
                (
                    "receipt",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="returns",
                        to="consultations.receiptline",
                    ),
                ),
                (
                    "receipt_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="consultations.receiptrevision",
                    ),
                ),
                (
                    "sent",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.custodyevent",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReturnRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("returned", "Returned"),
                            ("corrected", "Return details corrected"),
                            ("voided", "Return voided"),
                        ],
                        max_length=10,
                    ),
                ),
                (
                    "recorded_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), editable=False
                    ),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                ("returned_on", models.DateField()),
                ("time_zone", models.CharField(max_length=128)),
                ("carrier", models.CharField(max_length=160)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "batch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="consultations.returnbatch",
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="returnbatch",
            constraint=models.CheckConstraint(
                condition=models.Q(("item_count__gt", 0)), name="consultations_return_nonempty"
            ),
        ),
        migrations.AddConstraint(
            model_name="returnline",
            constraint=models.UniqueConstraint(
                fields=("batch", "receipt"), name="consultations_return_item_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="returnrevision",
            constraint=models.UniqueConstraint(
                fields=("batch", "sequence"), name="consultations_return_step_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="returnrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("action", "returned"), ("reason", ""), ("sequence", 1)),
                    models.Q(
                        ("action__in", ("corrected", "voided")),
                        ("sequence__gt", 1),
                        models.Q(("reason", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="consultations_return_step",
            ),
        ),
        migrations.RunSQL(RETURN + CUSTODY + MATERIAL + INTERNAL + MATCH + ORDER, REVERSE),
    ]
