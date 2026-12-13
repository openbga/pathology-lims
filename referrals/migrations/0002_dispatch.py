import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER referrals_dispatch_kept BEFORE UPDATE OR DELETE ON referrals_dispatch
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_revision_kept BEFORE UPDATE OR DELETE ON referrals_dispatchrevision
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_line_kept BEFORE UPDATE OR DELETE ON referrals_dispatchline
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_attempt_kept BEFORE UPDATE OR DELETE ON referrals_returnattempt
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Existing manual transfers are independent. Reporting cancellation leaves every item out.
CREATE VIEW referrals_outstanding AS
    SELECT l.* FROM referrals_dispatchline l
    WHERE NOT EXISTS (SELECT FROM referrals_returnattempt a
                      WHERE a.line_id = l.id AND a.outcome = 'matched')
      AND NOT EXISTS (SELECT FROM referrals_dispatchrevision r
                      WHERE r.dispatch_id = l.dispatch_id AND r.action = 'voided');

-- Replaced by the migration that introduces original reports. Both sides take the case
-- and request locks. Even withdrawn evidence must prevent cancellation and void.
CREATE FUNCTION referrals_has_source(bigint) RETURNS boolean AS $$
    SELECT false;
$$ LANGUAGE sql STABLE;

CREATE FUNCTION referrals_dispatch_start() RETURNS trigger AS $$
DECLARE
    lab referrals_laboratory;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT l.* INTO lab FROM referrals_laboratory l
        JOIN referrals_laboratoryrevision r ON r.laboratory_id = l.id
        WHERE r.id = NEW.laboratory_revision_id FOR SHARE OF l;
    PERFORM FROM custody_location WHERE id = lab.location_id FOR SHARE;
    IF NOT EXISTS (
        SELECT FROM referrals_laboratoryrevision r
        JOIN custody_locationrevision p ON p.id = r.location_revision_id
        JOIN custody_location c ON c.id = p.location_id
        WHERE r.id = NEW.laboratory_revision_id AND r.revision = lab.revision
          AND r.is_active AND lab.is_active AND p.id = lab.location_revision_id
          AND c.id = lab.location_id AND c.revision = p.revision
          AND c.is_active AND c.kind = 'external'
    ) THEN
        RAISE EXCEPTION 'Review the active referral laboratory and location.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case WHERE id = NEW.case_id AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR NEW.sequence <> (
        SELECT coalesce(max(sequence), 0) + 1 FROM referrals_dispatch WHERE case_id = NEW.case_id
    ) THEN
        RAISE EXCEPTION 'Record send-outs in sequence on an active case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_dispatch_start BEFORE INSERT ON referrals_dispatch
FOR EACH ROW EXECUTE FUNCTION referrals_dispatch_start();

-- The case lock serializes patient moves, signing, other work and the reporting decision.
-- An issue after the reviewed version changes the context. Signing is never required.
CREATE FUNCTION referrals_change(request bigint, person bigint, patient bigint, target bigint)
RETURNS void AS $$
DECLARE
    subject bigint;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT case_id INTO subject FROM referrals_dispatch WHERE id = request;
    PERFORM FROM cases_case WHERE id = subject AND patient_id = patient AND cancelled_at IS NULL
        FOR UPDATE;
    IF NOT FOUND OR target IS DISTINCT FROM (
        SELECT v.id FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        WHERE r.case_id = subject ORDER BY v.sequence DESC LIMIT 1
    ) OR NOT EXISTS (
        SELECT FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.client_id IS NULL AND u.is_active
          AND g.name IN ('admin','supervisor','pathologist','pathologists_assistant','histotechnologist')
    ) THEN
        RAISE EXCEPTION 'Check the case, current signature and staff authority.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM referrals_dispatch WHERE id = request FOR UPDATE;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION referrals_revision_step() RETURNS trigger AS $$
DECLARE
    prior referrals_dispatchrevision;
    same_details boolean;
    received timestamptz;
    valid_day boolean;
BEGIN
    PERFORM referrals_change(NEW.dispatch_id, NEW.actor_id, NEW.patient_id, NEW.target_id);
    SELECT * INTO prior FROM referrals_dispatchrevision WHERE dispatch_id = NEW.dispatch_id
        ORDER BY sequence DESC LIMIT 1;
    -- A line break has one representation, including for a direct correction.
    NEW.test := replace(replace(NEW.test, E'\r\n', E'\n'), E'\r', E'\n');
    NEW.reason := replace(replace(NEW.reason, E'\r\n', E'\n'), E'\r', E'\n');
    same_details := (prior.test, prior.sent_on, prior.carrier, prior.tracking_number)
        = (NEW.test, NEW.sent_on, NEW.carrier, NEW.tracking_number);
    IF NEW.recorded_at <> statement_timestamp() OR NEW.sequence <> coalesce(prior.sequence, 0) + 1
       OR prior.action IN ('cancelled', 'voided')
       OR (NEW.action = 'corrected' AND same_details)
       OR (NEW.action IN ('cancelled', 'voided') AND
           (NOT same_details OR NEW.time_zone <> prior.time_zone OR referrals_has_source(NEW.dispatch_id)))
    THEN
        RAISE EXCEPTION 'Append a change to the current send-out before any final decision.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.action IN ('sent', 'corrected') THEN
        SELECT c.received_at INTO received FROM cases_case c
            JOIN referrals_dispatch d ON d.case_id = c.id WHERE d.id = NEW.dispatch_id;
        BEGIN
            valid_day := NEW.sent_on BETWEEN reports_local_time(received, NEW.time_zone)::date
                AND reports_local_time(statement_timestamp(), NEW.time_zone)::date;
        EXCEPTION WHEN invalid_parameter_value THEN
            -- Neither the named zone nor an exact link target was available.
            valid_day := false;
        END;
        IF valid_day IS NOT TRUE THEN
            RAISE EXCEPTION 'Check the date sent against receipt and today.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'referrals_sent_date';
        END IF;
    END IF;
    IF NEW.action = 'voided' AND (
        SELECT count(*) FROM referrals_outstanding WHERE dispatch_id = NEW.dispatch_id
    ) <> (SELECT item_count FROM referrals_dispatch WHERE id = NEW.dispatch_id) THEN
        RAISE EXCEPTION 'Only a send-out with all of its items still out can be voided.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_revision_step BEFORE INSERT ON referrals_dispatchrevision
FOR EACH ROW EXECUTE FUNCTION referrals_revision_step();

CREATE FUNCTION referrals_dispatch_complete() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM referrals_dispatchrevision r
                   WHERE r.dispatch_id = NEW.id AND r.sequence = 1 AND r.xmin = NEW.xmin)
       OR NEW.item_count <> (SELECT count(*) FROM referrals_dispatchline WHERE dispatch_id = NEW.id)
    THEN
        RAISE EXCEPTION 'Record the entire roster and its first revision together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_dispatch_complete AFTER INSERT ON referrals_dispatch
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_dispatch_complete();

-- Mirror the active order and open membership predicates on this exact item. An uncounted
-- roster choice alone is not a membership. A direct slide has a part and no block.
CREATE FUNCTION referrals_available(subject bigint, part bigint, item_kind text, item bigint)
RETURNS boolean AS $$
    SELECT EXISTS (SELECT FROM cases_part WHERE id = part AND case_id = subject)
       AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = part)
       AND CASE WHEN item_kind = 'block' THEN
           EXISTS (SELECT FROM histology_block WHERE id = item AND part_id = part
                   AND withdrawn_at IS NULL)
           AND NOT EXISTS (
               SELECT FROM processing_expected e JOIN processing_member m ON m.expected_id = e.id
               WHERE e.block_id = item AND NOT EXISTS (SELECT FROM processing_end WHERE run_id = e.run_id)
           )
       ELSE
           EXISTS (SELECT FROM histology_slide s WHERE s.id = item AND s.part_id = part
                   AND s.rejected_at IS NULL AND (s.block_id IS NULL OR EXISTS (
                       SELECT FROM histology_block WHERE id = s.block_id
                         AND part_id = part AND withdrawn_at IS NULL
                   )))
           AND NOT EXISTS (
               SELECT FROM stain_runs_member m JOIN stain_runs_expected e ON m.expected_id = e.id
               WHERE m.slide_id = item AND NOT EXISTS (SELECT FROM stain_runs_result WHERE run_id = e.run_id)
           )
       END
       AND NOT EXISTS (
           SELECT FROM further_work_order o WHERE o.case_id = subject
             AND CASE WHEN item_kind = 'block' THEN o.block_id = item ELSE
                 o.slide_id = item OR EXISTS (SELECT FROM further_work_event e
                                             WHERE e.order_id = o.id AND e.slide_id = item)
             END
             AND coalesce((SELECT e.kind FROM further_work_event e WHERE e.order_id = o.id
                           ORDER BY e.sequence DESC LIMIT 1), '') NOT IN ('cancelled','completed')
       );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION referrals_line_agrees() RETURNS trigger AS $$
DECLARE
    request referrals_dispatch;
    sent custody_custodyevent;
BEGIN
    SELECT * INTO request FROM referrals_dispatch d WHERE d.id = NEW.dispatch_id AND d.xmin = NEW.xmin;
    SELECT * INTO sent FROM custody_custodyevent e WHERE e.id = NEW.sent_id AND e.xmin = NEW.xmin;
    -- Direct writers may already hold the case. Never wait in reverse order for a place.
    IF sent.source_id IS NOT NULL THEN
        PERFORM FROM custody_location c JOIN custody_locationrevision r ON r.location_id = c.id
            WHERE r.id = sent.source_id AND c.revision = r.revision AND c.kind <> 'external'
            FOR SHARE OF c NOWAIT;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'The previous location must be internal or unknown.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF request.id IS NULL OR sent.id IS NULL OR sent.action <> 'sent'
       OR (sent.case_id, sent.kind, sent.item_id) IS DISTINCT FROM (request.case_id, NEW.kind, NEW.item_id)
       OR NOT EXISTS (
           SELECT FROM referrals_dispatchrevision r
           JOIN referrals_laboratoryrevision lab ON lab.id = request.laboratory_revision_id
           WHERE r.dispatch_id = request.id AND r.sequence = 1
             AND lab.location_revision_id = sent.destination_id AND r.actor_id = sent.actor_id
             AND r.actor_id = sent.relinquished_by_id AND r.actor_id = sent.handler_id
       )
       OR NOT referrals_available(request.case_id, NEW.part_id, NEW.kind, NEW.item_id)
       OR EXISTS (SELECT FROM referrals_outstanding WHERE kind = NEW.kind
                  AND item_id = NEW.item_id AND id <> NEW.id)
       OR EXISTS (SELECT FROM custody_custodyevent WHERE previous_id = sent.id AND action <> 'observed')
    THEN
        RAISE EXCEPTION 'Use an available item and its own new handover to this laboratory.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_line_agrees AFTER INSERT ON referrals_dispatchline
FOR EACH ROW EXECUTE FUNCTION referrals_line_agrees();

-- The parent check may already have fired via SET CONSTRAINTS. Enforce its upper
-- bound on every insert, once per affected request. Each line above requires the
-- parent's own xmin, so the case and request are still held by this writer.
CREATE FUNCTION referrals_roster_limit() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT FROM (SELECT DISTINCT dispatch_id FROM added) batch
        JOIN referrals_dispatch d ON d.id = batch.dispatch_id
        WHERE d.item_count < (SELECT count(*) FROM referrals_dispatchline WHERE dispatch_id = d.id)
           OR EXISTS (SELECT FROM referrals_dispatchrevision WHERE dispatch_id = d.id AND sequence > 1)
           OR EXISTS (SELECT FROM referrals_dispatchline l
                      JOIN referrals_returnattempt a ON a.line_id = l.id WHERE l.dispatch_id = d.id)
           OR referrals_has_source(d.id)
    ) THEN
        RAISE EXCEPTION 'Keep the original roster complete before recording any later changes.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_roster_limit AFTER INSERT ON referrals_dispatchline
REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION referrals_roster_limit();

-- A handling successor must use the current source revision. A void restores the current
-- revision of the prior internal place, or Unknown if no longer available. The custody
-- constraints preserve the original handler and handling time.
CREATE FUNCTION referrals_successor() RETURNS trigger AS $$
DECLARE
    sent custody_custodyevent;
    restore bigint;
BEGIN
    SELECT e.* INTO sent FROM referrals_dispatchline l JOIN custody_custodyevent e ON e.id = l.sent_id
        WHERE l.sent_id = NEW.previous_id;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;
    PERFORM cases_require_read_committed();
    PERFORM FROM custody_location c JOIN custody_locationrevision r ON r.location_id = c.id
        WHERE r.id IN (sent.destination_id, NEW.destination_id)
           OR (NEW.action = 'corrected' AND r.id = sent.source_id)
        ORDER BY c.id FOR SHARE OF c NOWAIT;
    PERFORM FROM cases_case WHERE id = sent.case_id FOR UPDATE NOWAIT;
    IF NEW.action = 'corrected' THEN
        SELECT p.id INTO restore FROM custody_locationrevision origin
            JOIN custody_location c ON c.id = origin.location_id
            JOIN custody_locationrevision p ON p.location_id = c.id AND p.revision = c.revision
            WHERE origin.id = sent.source_id AND c.is_active;
    END IF;
    IF NEW.action NOT IN ('returned','corrected')
       OR (NEW.action = 'corrected' AND (NEW.handler_specified OR NEW.destination_id IS DISTINCT FROM restore))
       OR NOT EXISTS (SELECT FROM custody_locationrevision p JOIN custody_location c ON c.id = p.location_id
                      WHERE p.id = NEW.source_id AND p.revision = c.revision AND p.kind = 'external')
    THEN
        RAISE EXCEPTION 'Record the return or void the mistaken send-out.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_successor BEFORE INSERT ON custody_custodyevent
FOR EACH ROW WHEN (NEW.previous_id IS NOT NULL AND NEW.action <> 'observed')
EXECUTE FUNCTION referrals_successor();

CREATE FUNCTION referrals_return_agrees() RETURNS trigger AS $$
DECLARE
    entry referrals_dispatchline;
    transfer custody_custodyevent;
    expected text;
    bound text;
BEGIN
    SELECT * INTO entry FROM referrals_dispatchline WHERE id = NEW.line_id;
    PERFORM referrals_change(entry.dispatch_id, NEW.actor_id, NEW.patient_id, NEW.target_id);
    IF NEW.recorded_at <> statement_timestamp()
       OR EXISTS (SELECT FROM referrals_dispatchrevision WHERE dispatch_id = entry.dispatch_id
                  AND action = 'voided')
       OR EXISTS (SELECT FROM referrals_returnattempt a WHERE a.line_id = NEW.line_id
                  AND a.id <> NEW.id AND (a.id > NEW.id OR a.outcome = 'matched'))
       OR EXISTS (SELECT FROM custody_custodyevent e WHERE e.previous_id = entry.sent_id
                  AND e.action <> 'observed' AND e.id IS DISTINCT FROM NEW.returned_id)
    THEN
        RAISE EXCEPTION 'Record an attempt only for an outstanding item.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.outcome = 'matched' THEN
        SELECT * INTO transfer FROM custody_custodyevent e
            WHERE e.id = NEW.returned_id AND e.xmin = NEW.xmin;
        SELECT concat(c.number, '-', p.designator, b.number,
                      CASE WHEN s.id IS NOT NULL THEN '-' || s.number END)
            INTO expected FROM cases_part p JOIN cases_case c ON c.id = p.case_id
            LEFT JOIN histology_slide s ON entry.kind = 'slide' AND s.id = entry.item_id
            LEFT JOIN histology_block b ON b.id = CASE WHEN entry.kind = 'block'
                                                       THEN entry.item_id ELSE s.block_id END
            WHERE p.id = entry.part_id;
        bound := concat_ws('|', 'return/1', NEW.actor_id, replace(NEW.submission_id::text, '-', ''),
                           NEW.line_id, transfer.destination_id, expected);
        IF transfer.id IS NULL OR transfer.previous_id IS DISTINCT FROM entry.sent_id
           OR transfer.action <> 'returned' OR transfer.actor_id <> NEW.actor_id
           OR transfer.received_by_id IS DISTINCT FROM NEW.actor_id
           OR transfer.submission_id IS DISTINCT FROM NEW.submission_id
           OR NEW.review_digest <> encode(sha256(convert_to(bound, 'UTF8')), 'hex')
        THEN
            RAISE EXCEPTION 'A match needs this item’s own new return and exact identifier.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_return_agrees AFTER INSERT ON referrals_returnattempt
FOR EACH ROW EXECUTE FUNCTION referrals_return_agrees();

-- Check the send from the line, not the handover. A manual transfer can be
-- checked before a line links it. Unlinked transfers keep their existing rules.
CREATE FUNCTION referrals_handling_paired() RETURNS trigger AS $$
DECLARE
    entry referrals_dispatchline;
    handling bigint;
BEGIN
    IF TG_TABLE_NAME = 'referrals_dispatchline' THEN
        handling := NEW.sent_id;
    ELSE
        SELECT * INTO entry FROM referrals_dispatchline WHERE sent_id = NEW.previous_id;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
        IF (NEW.action = 'returned' AND NOT EXISTS (
                SELECT FROM referrals_returnattempt WHERE line_id = entry.id AND returned_id = NEW.id
            )) OR (NEW.action = 'corrected' AND NOT EXISTS (
                SELECT FROM referrals_dispatchrevision r WHERE r.dispatch_id = entry.dispatch_id
                  AND r.xmin = NEW.xmin AND r.action = 'voided'
                  AND r.actor_id = NEW.actor_id AND r.reason = NEW.reason
            ))
        THEN
            RAISE EXCEPTION 'A linked handover requires a matching return or void in this transaction.'
                USING ERRCODE = 'check_violation';
        END IF;
        handling := NEW.id;
    END IF;
    IF NOT EXISTS (
        SELECT FROM custody_custodyevent e JOIN core_auditevent a
            ON a.object_type = 'custody.custodyevent' AND a.object_id = e.id::text
        WHERE e.id = handling AND e.xmin = NEW.xmin AND a.xmin = NEW.xmin
          AND a.action = 'custody.recorded' AND a.actor_id = e.actor_id
    ) THEN
        RAISE EXCEPTION 'Keep the linked handover and its attributed custody audit together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_sent_paired AFTER INSERT ON referrals_dispatchline
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_handling_paired();
CREATE CONSTRAINT TRIGGER referrals_successor_paired AFTER INSERT ON custody_custodyevent
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN (NEW.previous_id IS NOT NULL AND NEW.action IN ('returned', 'corrected'))
EXECUTE FUNCTION referrals_handling_paired();

CREATE FUNCTION referrals_evidence_complete() RETURNS trigger AS $$
DECLARE
    step text;
BEGIN
    IF TG_TABLE_NAME = 'referrals_dispatchrevision' THEN
        step := NEW.action;
        IF step = 'voided' AND EXISTS (
            SELECT FROM referrals_dispatchline l WHERE l.dispatch_id = NEW.dispatch_id AND NOT EXISTS (
                SELECT FROM custody_custodyevent e WHERE e.previous_id = l.sent_id
                  AND e.xmin = NEW.xmin AND e.action = 'corrected'
            )
        ) THEN
            RAISE EXCEPTION 'Correct every affected handling entry when voiding a send-out.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        step := NEW.outcome;
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a WHERE a.object_type = replace(TG_TABLE_NAME,'referrals_', 'referrals.')
          AND a.object_id = NEW.id::text AND a.actor_id = NEW.actor_id
          AND a.action = 'referrals.' || step AND a.xmin = NEW.xmin
    ) THEN
        RAISE EXCEPTION 'Keep the attributed change and audit event together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_revision_complete AFTER INSERT ON referrals_dispatchrevision
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_evidence_complete();
CREATE CONSTRAINT TRIGGER referrals_attempt_complete AFTER INSERT ON referrals_returnattempt
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_evidence_complete();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE custody_custodyevent, referrals_dispatch, referrals_dispatchline,
        referrals_dispatchrevision, referrals_returnattempt IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM referrals_dispatch) OR EXISTS (SELECT FROM referrals_dispatchline)
       OR EXISTS (SELECT FROM referrals_dispatchrevision) OR EXISTS (SELECT FROM referrals_returnattempt)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type IN ('referrals.dispatchrevision',
                                                                   'referrals.returnattempt'))
    THEN
        RAISE EXCEPTION 'Send-outs and returns must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER referrals_attempt_complete ON referrals_returnattempt;
DROP TRIGGER referrals_revision_complete ON referrals_dispatchrevision;
DROP FUNCTION referrals_evidence_complete();
DROP TRIGGER referrals_successor_paired ON custody_custodyevent;
DROP TRIGGER referrals_sent_paired ON referrals_dispatchline;
DROP FUNCTION referrals_handling_paired();
DROP TRIGGER referrals_return_agrees ON referrals_returnattempt;
DROP FUNCTION referrals_return_agrees();
DROP TRIGGER referrals_successor ON custody_custodyevent;
DROP FUNCTION referrals_successor();
DROP TRIGGER referrals_roster_limit ON referrals_dispatchline;
DROP FUNCTION referrals_roster_limit();
DROP TRIGGER referrals_line_agrees ON referrals_dispatchline;
DROP FUNCTION referrals_line_agrees();
DROP FUNCTION referrals_available(bigint,bigint,text,bigint);
DROP TRIGGER referrals_dispatch_complete ON referrals_dispatch;
DROP FUNCTION referrals_dispatch_complete();
DROP TRIGGER referrals_revision_step ON referrals_dispatchrevision;
DROP FUNCTION referrals_revision_step();
DROP FUNCTION referrals_change(bigint,bigint,bigint,bigint);
DROP TRIGGER referrals_dispatch_start ON referrals_dispatch;
DROP FUNCTION referrals_dispatch_start();
DROP FUNCTION referrals_has_source(bigint);
DROP VIEW referrals_outstanding;
DROP TRIGGER referrals_attempt_kept ON referrals_returnattempt;
DROP TRIGGER referrals_line_kept ON referrals_dispatchline;
DROP TRIGGER referrals_revision_kept ON referrals_dispatchrevision;
DROP TRIGGER referrals_dispatch_kept ON referrals_dispatch;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("custody", "0001_initial"),
        ("patients", "0003_patient_merges"),
        ("referrals", "0001_initial"),
        ("reports", "0016_join_marker_results_and_named_collection_times"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Dispatch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("item_count", models.PositiveIntegerField()),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "laboratory_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="referrals.laboratoryrevision",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="DispatchLine",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("case", "Case"),
                            ("part", "Part"),
                            ("block", "Block"),
                            ("slide", "Slide"),
                        ],
                        max_length=5,
                    ),
                ),
                ("item_id", models.PositiveBigIntegerField()),
                (
                    "dispatch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="referrals.dispatch",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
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
            name="DispatchRevision",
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
                            ("sent", "Sent"),
                            ("corrected", "Details corrected"),
                            ("cancelled", "Report request cancelled"),
                            ("voided", "Send-out voided"),
                        ],
                        max_length=10,
                    ),
                ),
                ("test", models.CharField(max_length=1000)),
                ("sent_on", models.DateField()),
                ("time_zone", models.CharField(max_length=128)),
                ("carrier", models.CharField(max_length=160)),
                ("tracking_number", models.CharField(max_length=160)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "dispatch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="referrals.dispatch",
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
                (
                    "target",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReturnAttempt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "outcome",
                    models.CharField(
                        choices=[("matched", "Returned"), ("mismatch", "Did not match")],
                        max_length=10,
                    ),
                ),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                ("review_digest", models.CharField(max_length=64)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="attempts",
                        to="referrals.dispatchline",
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
                (
                    "returned",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.custodyevent",
                    ),
                ),
                (
                    "target",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="dispatch",
            constraint=models.UniqueConstraint(
                fields=("case", "sequence"), name="referrals_dispatch_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="dispatch",
            constraint=models.CheckConstraint(
                condition=models.Q(("item_count__gt", 0), ("sequence__gt", 0)),
                name="referrals_dispatch_roster",
            ),
        ),
        migrations.AddIndex(
            model_name="dispatchline",
            index=models.Index(fields=["kind", "item_id"], name="referrals_item_history"),
        ),
        migrations.AddConstraint(
            model_name="dispatchline",
            constraint=models.UniqueConstraint(
                fields=("dispatch", "kind", "item_id"), name="referrals_dispatch_item_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="dispatchline",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ("block", "slide"))), name="referrals_dispatch_kind"
            ),
        ),
        migrations.AddConstraint(
            model_name="dispatchrevision",
            constraint=models.UniqueConstraint(
                fields=("dispatch", "sequence"), name="referrals_dispatch_revision_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="dispatchrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("carrier__regex", "\\S"),
                    ("test__regex", "\\S"),
                    ("tracking_number__regex", "\\S"),
                    models.Q(
                        models.Q(("action", "sent"), ("reason", ""), ("sequence", 1)),
                        models.Q(
                            ("action__in", ("corrected", "cancelled", "voided")),
                            ("reason__regex", "\\S"),
                            ("sequence__gt", 1),
                        ),
                        _connector="OR",
                    ),
                ),
                name="referrals_dispatch_details",
            ),
        ),
        migrations.AddConstraint(
            model_name="returnattempt",
            constraint=models.UniqueConstraint(
                condition=models.Q(("outcome", "matched")),
                fields=("line",),
                name="referrals_one_return",
            ),
        ),
        migrations.AddConstraint(
            model_name="returnattempt",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("review_digest__regex", "^[0-9a-f]{64}$"),
                    models.Q(
                        models.Q(("outcome", "mismatch"), ("returned", None)),
                        models.Q(("outcome", "matched"), ("returned__isnull", False)),
                        _connector="OR",
                    ),
                ),
                name="referrals_return_evidence",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
