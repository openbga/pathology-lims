"""Order each revision under the case lock. Keep evidence for first issue.

The review and release checks use the same covering draft, affected work and
effective conversation. A reviewed result retains the immutable call's names.
A referral return, resolved hold or reassignment back still advances history.
"""

from importlib import import_module

from django.db import migrations

PROTECT = import_module("intraoperative.migrations.0001_initial").PROTECT

STATE = """
CREATE FUNCTION intraoperative_recorded_at(subject bigint) RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT greatest(
        (SELECT max(h.recorded_at) FROM intraoperative_receipt h
            JOIN intraoperative_entry e ON e.id = h.entry_id WHERE e.case_id = subject),
        (SELECT max(h.recorded_at) FROM intraoperative_result h
            JOIN intraoperative_entry e ON e.id = h.entry_id WHERE e.case_id = subject),
        (SELECT max(h.recorded_at) FROM intraoperative_correlation h
            JOIN intraoperative_entry e ON e.id = h.entry_id WHERE e.case_id = subject)
    );
$$;

CREATE FUNCTION intraoperative_hold(subject bigint, part bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM requisitions_deficiency i WHERE i.case_id = subject AND i.holding
          AND (part IS NULL OR i.part_id IS NULL OR i.part_id = part)
          AND NOT EXISTS (SELECT FROM requisitions_decision d WHERE d.deficiency_id = i.id)
    );
$$;

-- All of these rows are permanent or have monotonically increasing revisions.
-- No identifying text is needed to prove a changed reading.
CREATE FUNCTION intraoperative_work(subject bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    WITH parts AS (SELECT id, revision FROM cases_part WHERE case_id = subject)
    SELECT jsonb_build_object(
        'parts', (SELECT sum(revision) FROM parts),
        'issues', (SELECT count(*) + count(d.id) FROM requisitions_deficiency i
            LEFT JOIN requisitions_decision d ON d.deficiency_id = i.id WHERE i.case_id = subject),
        'handoffs', (SELECT count(*) + count(resolved_at) FROM histology_sendback WHERE case_id = subject),
        'gross', (SELECT sum(revision) FROM histology_grossing WHERE part_id IN (SELECT id FROM parts)),
        'blocks', (SELECT jsonb_build_array(count(*), sum(revision), count(withdrawn_at))
                   FROM histology_block WHERE part_id IN (SELECT id FROM parts)),
        'slides', (SELECT jsonb_build_array(count(*), sum(revision), count(stained_at), count(checked_at), count(rejected_at))
                   FROM histology_slide WHERE part_id IN (SELECT id FROM parts)),
        'orders', (SELECT count(DISTINCT o.id) + count(v.id)
            FROM further_work_order o LEFT JOIN further_work_event v ON v.order_id = o.id
            WHERE o.case_id = subject AND o.target_id IS NULL),
        'dispatches', (SELECT count(*) FROM referrals_dispatchrevision r
            JOIN referrals_dispatch d ON d.id = r.dispatch_id WHERE d.case_id = subject),
        'returns', (SELECT count(*) FROM referrals_returnattempt r
            JOIN referrals_dispatchline l ON l.id = r.line_id
            WHERE l.part_id IN (SELECT id FROM parts) AND r.outcome = 'matched')
    );
$$;

CREATE FUNCTION intraoperative_draft(part bigint) RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT v.id FROM signout_diagnosispart p
    JOIN signout_diagnosis d ON d.id = p.diagnosis_id
    JOIN signout_diagnosisrevision v ON v.diagnosis_id = d.id AND v.number = d.revision
    WHERE p.part_id = part AND p.released_at IS NULL AND d.removed_at IS NULL AND NOT v.removed;
$$;

-- A recipient's eligibility on the recorded order is already attested by the
-- call log. A new choice additionally checks today's directory and speaker.
CREATE FUNCTION intraoperative_call(receipt bigint, conversation bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM intraoperative_receipt r JOIN intraoperative_entry e ON e.id = r.entry_id
        JOIN cases_case c ON c.id = e.case_id JOIN reports_callentry x ON x.case_id = c.id
        WHERE r.id = receipt AND NOT r.voided AND x.id = conversation
          AND (r.patient_id, r.client_id, r.site_id, r.boundary_id) IS NOT DISTINCT FROM
              (c.patient_id, c.client_id, c.site_id, reports_call_boundary(c.id))
          AND (x.patient_id, x.client_id, x.site_id, x.boundary_id) IS NOT DISTINCT FROM
              (r.patient_id, r.client_id, r.site_id, r.boundary_id)
          AND x.kind IN ('recorded','corrected') AND x.affiliation_id IS NOT NULL
          AND x.clinician_id IS NOT NULL AND (x.recipient_site_id IS NULL OR x.recipient_site_id = c.site_id)
          AND NOT EXISTS (SELECT FROM reports_callentry n WHERE n.supersedes_id = x.id)
          AND c.received_at <= r.received_at AND r.received_at <= x.occurred_at
    );
$$;

-- NULL means that this entry cannot be reviewed for original issue now.
-- A rejected part still carries its earlier report. Review its disposition
-- explicitly in place of a covering diagnosis that it can no longer have.
CREATE FUNCTION intraoperative_evidence(item bigint) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object(
        'case_revision', c.revision, 'part_revision', p.revision,
        'boundary', r.boundary_id, 'receipt', r.id, 'result', t.id, 'call', t.call_id,
        'assignment', a.id, 'draft', intraoperative_draft(p.id), 'rejection', j.decision_id,
        'work', intraoperative_work(c.id)
    ) FROM intraoperative_entry e
    JOIN cases_case c ON c.id = e.case_id JOIN cases_part p ON p.id = e.part_id
    JOIN signout_assignment a ON a.case_id = e.case_id
    JOIN intraoperative_receipt r ON r.entry_id = e.id
    JOIN intraoperative_result t ON t.entry_id = e.id AND t.receipt_id = r.id
    LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
    WHERE e.id = item AND c.cancelled_at IS NULL
      AND NOT EXISTS (SELECT FROM signout_assignment n WHERE n.replaces_id = a.id)
      AND NOT EXISTS (SELECT FROM intraoperative_receipt n WHERE n.supersedes_id = r.id)
      AND NOT EXISTS (SELECT FROM intraoperative_result n WHERE n.supersedes_id = t.id)
      AND intraoperative_call(r.id, t.call_id)
      AND (j.part_id IS NOT NULL OR intraoperative_draft(p.id) IS NOT NULL)
      AND NOT intraoperative_hold(c.id, NULL)
      AND further_work_ready(c.id) AND NOT further_work_open(c.id)
      AND t.material_count = (SELECT count(*) FROM intraoperative_material WHERE result_id = t.id)
      AND NOT EXISTS (
          SELECT FROM intraoperative_material m JOIN referrals_outstanding l
            ON (l.kind = 'block' AND m.block_id = l.item_id)
            OR (l.kind = 'slide' AND m.slide_id = l.item_id)
          WHERE m.result_id = t.id
      );
$$;

CREATE FUNCTION intraoperative_current(item bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM intraoperative_correlation h
        WHERE h.entry_id = item AND h.evidence = intraoperative_evidence(item)
          AND NOT EXISTS (SELECT FROM intraoperative_correlation n WHERE n.supersedes_id = h.id)
    );
$$;

-- The caller holds the case for signature. A missing receipt is never an
-- empty consultation, including the interval inside an unfinished insert.
CREATE FUNCTION intraoperative_ready(subject bigint, signer bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT NOT EXISTS (
        SELECT FROM intraoperative_entry e WHERE e.case_id = subject
          AND NOT EXISTS (SELECT FROM intraoperative_receipt v WHERE v.entry_id = e.id AND v.voided)
          AND NOT EXISTS (
              SELECT FROM intraoperative_correlation h
              WHERE h.entry_id = e.id AND h.recorded_by_id = signer
                AND further_work_staff(signer, false, true)
                AND NOT EXISTS (SELECT FROM intraoperative_correlation n WHERE n.supersedes_id = h.id)
                AND h.evidence = intraoperative_evidence(e.id)
          )
    );
$$;
"""

ROUTE = """
CREATE FUNCTION intraoperative_lock(subject bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM catalog_casetype t JOIN cases_case c ON c.case_type_id = t.id
        WHERE c.id = subject AND t.kind = 'surgical' FOR SHARE OF t;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Use a local surgical case.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case WHERE id = subject FOR UPDATE;
    IF NOT stain_runs_open_case(subject)
       OR EXISTS (SELECT FROM consultations_consultation WHERE case_id = subject)
       OR EXISTS (SELECT FROM cytology_workflow WHERE case_id = subject)
       OR EXISTS (SELECT FROM cytology_gynecologyworkflow WHERE case_id = subject) THEN
        RAISE EXCEPTION 'Use an open local surgical case.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM reports_consultation_lock(subject);
END;
$$;

CREATE FUNCTION intraoperative_type() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF EXISTS (SELECT FROM intraoperative_entry e JOIN cases_case c ON c.id = e.case_id
               WHERE c.case_type_id = OLD.id) THEN
        RAISE EXCEPTION 'Keep the surgical type of an intraoperative consultation.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER intraoperative_type BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN (NEW.kind IS DISTINCT FROM OLD.kind) EXECUTE FUNCTION intraoperative_type();

CREATE FUNCTION intraoperative_start() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM intraoperative_lock(NEW.case_id);
    IF NOT EXISTS (SELECT FROM cases_part WHERE id = NEW.part_id AND case_id = NEW.case_id)
       OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = NEW.part_id)
       OR intraoperative_hold(NEW.case_id, NEW.part_id)
       OR NEW.number <> (SELECT coalesce(max(number), 0) + 1 FROM intraoperative_entry
                         WHERE case_id = NEW.case_id) THEN
        RAISE EXCEPTION 'Number consultations in order on an available part of the case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER intraoperative_start BEFORE INSERT ON intraoperative_entry
    FOR EACH ROW EXECUTE FUNCTION intraoperative_start();

CREATE FUNCTION intraoperative_complete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM intraoperative_receipt WHERE entry_id = NEW.id AND revision = 1) THEN
        RAISE EXCEPTION 'Record the first receipt with its entry.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER intraoperative_complete AFTER INSERT ON intraoperative_entry
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION intraoperative_complete();
"""

REVISIONS = """
-- The application takes account gates in this order before patient, directory
-- and case locks. A direct insert waits for any access change already in flight.
CREATE FUNCTION intraoperative_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item intraoperative_entry;
    subject cases_case;
    assigned signout_assignment;
    previous intraoperative_receipt;
    original intraoperative_receipt;
    reported intraoperative_result;
    reviewed intraoperative_correlation;
    conversation reports_callentry;
    participant bigint;
    directory boolean := false;
    resolving boolean := false;
    pathologist boolean;
    evidence jsonb;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO item FROM intraoperative_entry WHERE id = NEW.entry_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Use a recorded consultation.' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'intraoperative_receipt' THEN
        resolving := NEW.voided;
        IF NOT resolving THEN participant := NEW.received_by_id; END IF;
    ELSIF TG_TABLE_NAME = 'intraoperative_result' THEN
        SELECT * INTO conversation FROM reports_callentry WHERE id = NEW.call_id AND case_id = item.case_id;
        IF NOT FOUND OR conversation.affiliation_id IS NULL THEN
            RAISE EXCEPTION 'Select a clinician conversation on this case.' USING ERRCODE = 'check_violation';
        END IF;
        directory := NOT EXISTS (
            SELECT FROM intraoperative_result r WHERE r.entry_id = item.id
              AND r.id = NEW.supersedes_id AND r.call_id = NEW.call_id
        );
        IF directory THEN participant := conversation.speaker_id; END IF;
    END IF;
    PERFORM pg_advisory_xact_lock_shared(19553, gate)
        FROM (SELECT DISTINCT (v % 2147483647)::integer AS gate
              FROM unnest(ARRAY[NEW.recorded_by_id, participant]) v WHERE v IS NOT NULL
              ORDER BY gate) keys;
    IF directory THEN
        PERFORM FROM clients_clinician WHERE id = conversation.clinician_id FOR SHARE;
        PERFORM FROM clients_clinicianaffiliation WHERE id = conversation.affiliation_id FOR SHARE;
    END IF;
    PERFORM intraoperative_lock(item.case_id);
    SELECT * INTO subject FROM cases_case WHERE id = item.case_id;
    SELECT * INTO assigned FROM signout_assignment WHERE case_id = item.case_id ORDER BY sequence DESC LIMIT 1;
    SELECT * INTO previous FROM intraoperative_receipt WHERE entry_id = item.id ORDER BY revision DESC LIMIT 1;
    SELECT * INTO reported FROM intraoperative_result WHERE entry_id = item.id ORDER BY revision DESC LIMIT 1;

    pathologist := NEW.recorded_by_id IS NOT DISTINCT FROM assigned.pathologist_id
        AND reports_call_staff(NEW.recorded_by_id, NEW.recorded_by_name, ARRAY['pathologist']);
    IF NEW.assignment_id IS DISTINCT FROM assigned.id
       OR NOT (pathologist OR (TG_TABLE_NAME = 'intraoperative_receipt'
            AND (NOT resolving OR reported.id IS NULL)
            AND reports_call_staff(NEW.recorded_by_id, NEW.recorded_by_name,
                ARRAY['admin','supervisor','client_services'])))
       OR previous.voided IS TRUE
       OR (NOT resolving AND intraoperative_hold(item.case_id, item.part_id))
       OR (NOT resolving AND previous.id IS NOT NULL AND (
           previous.patient_id, previous.client_id, previous.site_id, previous.boundary_id
       ) IS DISTINCT FROM (subject.patient_id, subject.client_id, subject.site_id, reports_call_boundary(item.case_id)))
       OR length(NEW.reason) > 2000 OR NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < greatest(subject.received_at, assigned.assigned_at,
            intraoperative_recorded_at(item.case_id), reports_consultation_recorded_at(item.case_id)) THEN
        RAISE EXCEPTION 'Check the staff, assignment, case, history and recording time.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    IF TG_TABLE_NAME = 'intraoperative_receipt' THEN
        SELECT * INTO original FROM intraoperative_receipt WHERE entry_id = item.id AND revision = 1;
        IF NEW.supersedes_id IS DISTINCT FROM previous.id OR NEW.revision <> coalesce(previous.revision, 0) + 1
           OR (NEW.patient_id, NEW.client_id, NEW.site_id, NEW.boundary_id, NEW.case_received_at)
           IS DISTINCT FROM (subject.patient_id, subject.client_id, subject.site_id,
                             reports_call_boundary(item.case_id), subject.received_at) THEN
            RAISE EXCEPTION 'Use the current receipt and case route.' USING ERRCODE = 'check_violation';
        END IF;
        IF resolving THEN
            IF (NEW.kind, NEW.received_at, NEW.received_by_id, NEW.received_by_name)
               IS DISTINCT FROM (previous.kind, previous.received_at, previous.received_by_id, previous.received_by_name) THEN
                RAISE EXCEPTION 'Keep the receiving facts of a voided consultation.' USING ERRCODE = 'check_violation';
            END IF;
        ELSIF EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = item.part_id)
           OR NEW.received_at < original.case_received_at OR NEW.received_at > original.recorded_at
           OR EXISTS (SELECT FROM reports_callentry x WHERE x.id = reported.call_id
                      AND x.occurred_at < NEW.received_at AND NOT EXISTS (
                          SELECT FROM reports_callentry n WHERE n.supersedes_id = x.id))
           OR (NEW.kind, NEW.received_at, NEW.received_by_id)
              IS NOT DISTINCT FROM (previous.kind, previous.received_at, previous.received_by_id)
           OR NOT (CASE WHEN previous.received_by_id = NEW.received_by_id
              THEN NEW.received_by_name = previous.received_by_name
              ELSE reports_call_staff(NEW.received_by_id, NEW.received_by_name,
                   ARRAY['admin','supervisor','pathologist','pathologists_assistant',
                         'histotechnologist','cytotechnologist','client_services','billing']) END) THEN
            RAISE EXCEPTION 'Check the part, receiving staff, time and details to change.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSIF TG_TABLE_NAME = 'intraoperative_result' THEN
        IF NEW.supersedes_id IS DISTINCT FROM reported.id OR NEW.revision <> coalesce(reported.revision, 0) + 1
           OR NEW.receipt_id IS DISTINCT FROM previous.id OR length(NEW.preliminary) > 4000
           OR (previous.kind = 'gross' AND NEW.material_count <> 0)
           OR (previous.kind <> 'gross' AND NOT NEW.deferred AND NEW.material_count = 0)
           OR (reported.id IS NULL AND EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = item.part_id))
           OR NOT intraoperative_call(previous.id, NEW.call_id) OR NEW.recorded_at < conversation.recorded_at
           OR (directory AND (NOT further_work_staff(participant, false, false) OR NOT EXISTS (
               SELECT FROM clients_clinicianaffiliation a JOIN clients_clinician p ON p.id = a.clinician_id
               WHERE a.id = conversation.affiliation_id AND a.is_active AND p.is_active
                 AND p.id = conversation.clinician_id AND a.client_id = subject.client_id
                 AND (a.site_id IS NULL OR a.site_id = subject.site_id)
           ))) THEN
            RAISE EXCEPTION 'Check the current receipt, material and reported communication.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        SELECT * INTO reviewed FROM intraoperative_correlation WHERE entry_id = item.id ORDER BY revision DESC LIMIT 1;
        evidence := intraoperative_evidence(item.id);
        IF NEW.supersedes_id IS DISTINCT FROM reviewed.id OR NEW.revision <> coalesce(reviewed.revision, 0) + 1
           OR NOT further_work_staff(NEW.recorded_by_id, false, true)
           OR NOT reports_call_staff(NEW.recorded_by_id, NEW.recorded_by_name, ARRAY['pathologist'],
                                     NEW.recorded_by_has_name)
           OR evidence IS NULL OR NEW.evidence IS DISTINCT FROM evidence
           OR NEW.receipt_id IS DISTINCT FROM previous.id OR NEW.result_id IS DISTINCT FROM reported.id
           OR NEW.diagnosis_revision_id IS DISTINCT FROM intraoperative_draft(item.part_id)
           OR NEW.recorded_at < (SELECT saved_at FROM signout_diagnosisrevision WHERE id = NEW.diagnosis_revision_id)
           OR (NEW.outcome, NEW.evidence) IS NOT DISTINCT FROM (reviewed.outcome, reviewed.evidence) THEN
            RAISE EXCEPTION 'Review the current report and covering diagnosis or recorded rejection.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
"""

MATERIAL = """
-- Each selected item belongs to the original result's transaction. The
-- complete roster is checked below, before the transaction can commit.
CREATE FUNCTION intraoperative_link() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    reported intraoperative_result;
    item intraoperative_entry;
    route text;
    retained boolean;
BEGIN
    SELECT * INTO reported FROM intraoperative_result WHERE id = NEW.result_id;
    IF NOT FOUND OR reported.material_count <= (
        SELECT count(*) FROM intraoperative_material WHERE result_id = NEW.result_id
    ) THEN
        RAISE EXCEPTION 'The selected material belongs to a new result.' USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO item FROM intraoperative_entry WHERE id = reported.entry_id;
    SELECT kind INTO route FROM intraoperative_receipt WHERE id = reported.receipt_id;
    retained := EXISTS (
        SELECT FROM intraoperative_material m WHERE m.result_id = reported.supersedes_id
          AND (m.block_id, m.slide_id) IS NOT DISTINCT FROM (NEW.block_id, NEW.slide_id)
    );
    IF EXISTS (SELECT FROM intraoperative_result n WHERE n.supersedes_id = reported.id)
       OR EXISTS (SELECT FROM intraoperative_receipt n WHERE n.supersedes_id = reported.receipt_id)
       OR (NOT retained AND EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = item.part_id))
       OR NOT (EXISTS (
           SELECT FROM histology_block b WHERE b.id = NEW.block_id AND b.part_id = item.part_id
             AND route = 'frozen' AND NOT b.received AND (retained OR b.withdrawn_at IS NULL)
       ) OR EXISTS (
           SELECT FROM histology_slide s WHERE s.id = NEW.slide_id AND s.part_id = item.part_id
             AND s.kind <> 'received' AND (retained OR s.rejected_at IS NULL)
             AND ((route = 'touch' AND s.kind = 'touch' AND s.block_id IS NULL)
               OR (route = 'frozen' AND s.block_id IS NOT NULL))
       )) THEN
        RAISE EXCEPTION 'Use eligible local material from this part.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM referrals_require_internal(item.case_id, ARRAY[NEW.block_id], ARRAY[NEW.slide_id], TG_NAME);
    RETURN NEW;
END;
$$;
CREATE TRIGGER intraoperative_link BEFORE INSERT ON intraoperative_material
    FOR EACH ROW EXECUTE FUNCTION intraoperative_link();

CREATE FUNCTION intraoperative_roster() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    previous intraoperative_result;
    same boolean;
BEGIN
    IF NEW.material_count <> (SELECT count(*) FROM intraoperative_material WHERE result_id = NEW.id)
       OR EXISTS (
            SELECT FROM intraoperative_material m WHERE m.result_id = NEW.id AND m.xmin <> NEW.xmin
       ) OR EXISTS (
            -- A frozen section names every selected block explicitly, each with at least one slide.
            SELECT FROM intraoperative_material b WHERE b.result_id = NEW.id AND b.block_id IS NOT NULL
              AND NOT EXISTS (SELECT FROM intraoperative_material m JOIN histology_slide s ON s.id = m.slide_id
                              WHERE m.result_id = NEW.id AND s.block_id = b.block_id)
       ) OR EXISTS (
            SELECT FROM intraoperative_material m JOIN histology_slide s ON s.id = m.slide_id
            WHERE m.result_id = NEW.id AND s.block_id IS NOT NULL AND NOT EXISTS (
                 SELECT FROM intraoperative_material b WHERE b.result_id = NEW.id AND b.block_id = s.block_id)
       ) THEN
        RAISE EXCEPTION 'Record the full block and slide selection with its result.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.supersedes_id IS NOT NULL THEN
        SELECT * INTO previous FROM intraoperative_result WHERE id = NEW.supersedes_id;
        same := previous.material_count = NEW.material_count AND NOT EXISTS (
            SELECT block_id, slide_id FROM intraoperative_material WHERE result_id = previous.id
            EXCEPT SELECT block_id, slide_id FROM intraoperative_material WHERE result_id = NEW.id
        );
        IF NOT same AND EXISTS (
            SELECT FROM intraoperative_entry e JOIN requisitions_rejectedpart j ON j.part_id = e.part_id
            JOIN requisitions_decision d ON d.id = j.decision_id
            WHERE e.id = NEW.entry_id AND d.decided_at <= NEW.recorded_at
        ) THEN
            RAISE EXCEPTION 'Keep the reported material on a rejected part.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF same AND (previous.preliminary, previous.call_id, previous.deferred, previous.receipt_id)
            IS NOT DISTINCT FROM (NEW.preliminary, NEW.call_id, NEW.deferred, NEW.receipt_id) THEN
            RAISE EXCEPTION 'Change a reported fact before correcting this result.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER intraoperative_roster AFTER INSERT ON intraoperative_result
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION intraoperative_roster();
"""

AUDIT = """
-- Only the deliberately recorded narrative and reason travel to the audit
-- event. Never copy names, call wording, patient keys or the review evidence.
CREATE FUNCTION intraoperative_audit() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    operation text;
    facts jsonb := jsonb_build_object('entry', NEW.entry_id, 'revision', NEW.revision,
                                      'supersedes', NEW.supersedes_id);
BEGIN
    IF TG_TABLE_NAME = 'intraoperative_receipt' THEN
        operation := CASE WHEN NEW.voided THEN 'voided' WHEN NEW.revision = 1 THEN 'received'
                          ELSE 'corrected' END;
        facts := facts || jsonb_build_object('kind', NEW.kind, 'received_by', NEW.received_by_id,
            'received_at', to_char(NEW.received_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'));
    ELSIF TG_TABLE_NAME = 'intraoperative_result' THEN
        operation := CASE WHEN NEW.revision = 1 THEN 'reported' ELSE 'report_corrected' END;
        facts := facts || jsonb_build_object('receipt', NEW.receipt_id, 'call', NEW.call_id,
            'preliminary', NEW.preliminary, 'deferred', NEW.deferred,
            'blocks', ARRAY(SELECT block_id FROM intraoperative_material
                            WHERE result_id = NEW.id AND block_id IS NOT NULL ORDER BY block_id),
            'slides', ARRAY(SELECT slide_id FROM intraoperative_material
                            WHERE result_id = NEW.id AND slide_id IS NOT NULL ORDER BY slide_id));
    ELSE
        operation := CASE WHEN NEW.revision = 1 THEN 'correlated' ELSE 'correlation_corrected' END;
        facts := facts || jsonb_build_object('receipt', NEW.receipt_id, 'result', NEW.result_id,
                    'diagnosis_revision', NEW.diagnosis_revision_id, 'outcome', NEW.outcome);
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a WHERE a.object_type = replace(TG_TABLE_NAME, '_', '.')
          AND a.object_id = NEW.id::text AND a.actor_id = NEW.recorded_by_id AND a.xmin = NEW.xmin
          AND a.action = 'intraoperative.' || operation AND a.reason = NEW.reason
          AND a.before = '{}'::jsonb AND a.after = facts
    ) THEN
        RAISE EXCEPTION 'Record the consultation revision and its audit together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
"""

REVISIONS_TABLES = ("receipt", "result", "correlation")
TABLES = ("entry", *REVISIONS_TABLES, "material")

TRIGGERS = "".join(
    f"""
CREATE TRIGGER intraoperative_keep BEFORE UPDATE OR DELETE ON intraoperative_{table}
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
    for table in TABLES
) + "".join(
    f"""
CREATE TRIGGER intraoperative_revision BEFORE INSERT ON intraoperative_{table}
    FOR EACH ROW EXECUTE FUNCTION intraoperative_revision();
CREATE CONSTRAINT TRIGGER intraoperative_audit AFTER INSERT ON intraoperative_{table}
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION intraoperative_audit();
"""
    for table in REVISIONS_TABLES
)

DROP = (
    PROTECT
    + "".join(f"DROP TRIGGER intraoperative_keep ON intraoperative_{table};\n" for table in TABLES)
    + "".join(
        f"""
DROP TRIGGER intraoperative_audit ON intraoperative_{table};
DROP TRIGGER intraoperative_revision ON intraoperative_{table};
"""
        for table in REVISIONS_TABLES
    )
    + """
DROP FUNCTION intraoperative_audit();
DROP TRIGGER intraoperative_roster ON intraoperative_result;
DROP FUNCTION intraoperative_roster();
DROP TRIGGER intraoperative_link ON intraoperative_material;
DROP FUNCTION intraoperative_link();
DROP FUNCTION intraoperative_revision();
DROP TRIGGER intraoperative_complete ON intraoperative_entry;
DROP FUNCTION intraoperative_complete();
DROP TRIGGER intraoperative_start ON intraoperative_entry;
DROP FUNCTION intraoperative_start();
DROP TRIGGER intraoperative_type ON catalog_casetype;
DROP FUNCTION intraoperative_type();
DROP FUNCTION intraoperative_lock(bigint);
DROP FUNCTION intraoperative_ready(bigint, bigint);
DROP FUNCTION intraoperative_current(bigint);
DROP FUNCTION intraoperative_evidence(bigint);
DROP FUNCTION intraoperative_call(bigint, bigint);
DROP FUNCTION intraoperative_draft(bigint);
DROP FUNCTION intraoperative_work(bigint);
DROP FUNCTION intraoperative_hold(bigint, bigint);
DROP FUNCTION intraoperative_recorded_at(bigint);
"""
)


class Migration(migrations.Migration):
    dependencies = [("intraoperative", "0001_initial")]
    operations = [migrations.RunSQL(STATE + ROUTE + REVISIONS + MATERIAL + AUDIT + TRIGGERS, DROP)]
