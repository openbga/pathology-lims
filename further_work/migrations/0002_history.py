"""Install before enabling new writers. No changes to earlier orders, slides or versions.

All writers, including issuance, serialize on the same case. Checks use fresh statements
under that lock. A slide remains an ordinary histology record with its existing guards.
The separate signed-case ledger can never update one.
"""

from django.db import migrations

CREATE = r"""
CREATE TRIGGER further_order_kept BEFORE UPDATE OR DELETE ON further_work_order
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER further_event_kept BEFORE UPDATE OR DELETE ON further_work_event
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- The service holds the account, its groups and grants. Recheck the kind of staff
-- account and the direct or group grant using the same transaction clock.
CREATE FUNCTION further_work_staff(person bigint, bench boolean, issued boolean)
RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM accounts_user u
        JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.client_id IS NULL AND u.is_active
          AND CASE WHEN bench THEN g.name IN ('histotechnologist', 'supervisor', 'admin')
                   ELSE g.name = 'pathologist' END
    ) AND (bench OR NOT issued OR EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts' AND p.codename = 'sign_out_cases' AND (
            EXISTS (
                SELECT FROM accounts_user_user_permissions a
                WHERE a.user_id = person AND a.permission_id = p.id AND NOT EXISTS (
                    SELECT FROM accounts_capabilityend e
                    WHERE e.user_id = person AND e.permission_id = p.id
                      AND e.ends_at <= transaction_timestamp()
                )
            ) OR EXISTS (
                SELECT FROM auth_group_permissions a JOIN accounts_user_groups m
                    ON a.group_id = m.group_id
                WHERE m.user_id = person AND a.permission_id = p.id
            )
        )
    ));
$$ LANGUAGE sql STABLE;

CREATE FUNCTION further_work_case(subject bigint, part bigint, patient bigint, issued boolean)
RETURNS void AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM cases_case WHERE id = subject AND patient_id = patient
        AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR issued = stain_runs_open_case(subject)
       OR NOT EXISTS (SELECT FROM cases_part WHERE id = part AND case_id = subject)
       OR EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = part) THEN
        RAISE EXCEPTION 'Check the case, part and signing stage of this request.'
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION further_work_open(subject bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM further_work_order o
        WHERE o.case_id = subject AND o.target_id IS NULL
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = o.part_id)
          AND coalesce((SELECT kind FROM further_work_event WHERE order_id = o.id
                        ORDER BY sequence DESC LIMIT 1), '') NOT IN ('cancelled', 'completed')
    );
$$ LANGUAGE sql STABLE;

-- Ready for review or already waiting for further work, as in histology.status.
CREATE FUNCTION further_work_ready(subject bigint) RETURNS boolean AS $$
    WITH active AS (
        SELECT p.id FROM cases_part p
        WHERE p.case_id = subject
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = p.id)
    )
    SELECT further_work_open(subject) OR (
        EXISTS (SELECT FROM active)
        AND NOT EXISTS (SELECT FROM histology_sendback WHERE case_id = subject AND resolved_at IS NULL)
        AND NOT EXISTS (SELECT FROM active a WHERE NOT EXISTS (
            SELECT FROM histology_grossing WHERE part_id = a.id
        ))
        AND NOT EXISTS (SELECT FROM histology_block b JOIN active a ON a.id = b.part_id
                        WHERE b.withdrawn_at IS NULL
                          AND NOT EXISTS (SELECT FROM histology_slide WHERE block_id = b.id))
        AND NOT EXISTS (SELECT FROM histology_slide s JOIN active a ON a.id = s.part_id
                        WHERE (s.rejected_at IS NULL AND s.kind <> 'unstained' AND s.checked_at IS NULL)
                           OR (s.to_cut_again AND NOT EXISTS (
                               SELECT FROM histology_slide WHERE replaces_id = s.id
                           )))
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION further_work_order_valid() RETURNS trigger AS $$
DECLARE
    issued boolean := NEW.target_id IS NOT NULL;
    prior further_work_order;
    target_signed_at timestamptz;
    replaced_cancelled_at timestamptz;
    material bigint := NEW.block_id;
    catalog_kind text := CASE WHEN NEW.kind IN ('level', 'deeper', 'recut')
                              THEN 'routine' ELSE NEW.kind END;
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM catalog_casetype t JOIN cases_case c ON c.case_type_id = t.id
        WHERE c.id = NEW.case_id AND t.kind = 'surgical' FOR SHARE OF t;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Further work requires a surgical case.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.stain_revision_id IS NOT NULL THEN
        PERFORM FROM catalog_stain s JOIN catalog_stainrevision r ON r.stain_id = s.id
            WHERE r.id = NEW.stain_revision_id AND s.is_active FOR SHARE OF s;
        IF NOT FOUND OR NOT EXISTS (
            SELECT FROM catalog_stainrevision r WHERE r.id = NEW.stain_revision_id
              AND r.data_sha256 = NEW.checksum AND r.data #>> '{stain,kind}' = catalog_kind
              AND NOT EXISTS (SELECT FROM catalog_stainrevision newer
                              WHERE newer.stain_id = r.stain_id AND newer.sequence > r.sequence)
        ) THEN
            RAISE EXCEPTION 'Select the current active revision for this request.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    PERFORM further_work_case(NEW.case_id, NEW.part_id, NEW.patient_id, issued);
    SELECT * INTO prior FROM further_work_order WHERE case_id = NEW.case_id
        ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> coalesce(prior.sequence, 0) + 1 THEN
        RAISE EXCEPTION 'Orders follow case sequence.' USING ERRCODE = 'check_violation';
    END IF;
    IF issued THEN
        SELECT v.signed_at INTO target_signed_at
        FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        WHERE v.id = NEW.target_id AND r.case_id = NEW.case_id
          AND NOT EXISTS (SELECT FROM reports_reportversion n WHERE n.replaces_id = v.id);
    END IF;
    IF NOT further_work_staff(NEW.ordered_by_id, false, issued) OR
        (CASE WHEN issued THEN target_signed_at IS NULL
         ELSE NOT further_work_ready(NEW.case_id) OR NOT EXISTS (
            SELECT FROM signout_assignment a WHERE a.id = NEW.assignment_id
              AND a.case_id = NEW.case_id AND a.pathologist_id = NEW.ordered_by_id
              AND NOT EXISTS (SELECT FROM signout_assignment n WHERE n.replaces_id = a.id)
        ) END)
    THEN
        RAISE EXCEPTION 'Check the pathologist, current assignment and target report.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.slide_id IS NOT NULL THEN
        SELECT block_id INTO material FROM histology_slide
        WHERE id = NEW.slide_id AND part_id = NEW.part_id AND rejected_at IS NULL;
        IF NOT FOUND OR (material IS NULL AND NEW.kind NOT IN ('special','ihc','ish')) THEN
            RAISE EXCEPTION 'Use an active source slide appropriate to the request.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF material IS NOT NULL AND NOT EXISTS (
        SELECT FROM histology_block WHERE id = material AND part_id = NEW.part_id AND withdrawn_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Use an active block on the selected part.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT e.recorded_at INTO replaced_cancelled_at
        FROM further_work_order o JOIN further_work_event e ON e.order_id = o.id
        WHERE o.id = NEW.replaces_id AND o.case_id = NEW.case_id AND e.kind = 'cancelled'
          AND (o.target_id IS NOT NULL) = issued;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Only a cancelled request on the same case can be replaced.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.ordered_at <> statement_timestamp()
       OR NEW.ordered_at < greatest(prior.ordered_at, target_signed_at, replaced_cancelled_at) THEN
        RAISE EXCEPTION 'Order time must follow the recorded work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'further_work_time';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER further_order_valid BEFORE INSERT ON further_work_order
FOR EACH ROW EXECUTE FUNCTION further_work_order_valid();

CREATE FUNCTION further_work_signable() RETURNS trigger AS $$
DECLARE
    subject bigint;
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    SELECT case_id INTO subject FROM reports_report WHERE id = NEW.report_id;
    PERFORM FROM cases_case WHERE id = subject FOR UPDATE;
    IF further_work_open(subject) OR EXISTS (
        SELECT FROM further_work_order o LEFT JOIN further_work_event e ON e.order_id = o.id
        WHERE o.case_id = subject AND greatest(o.ordered_at, e.recorded_at) > NEW.signed_at
    ) THEN
        RAISE EXCEPTION 'Resolve outstanding further work before signing out.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER further_work_signable BEFORE INSERT ON reports_reportversion
FOR EACH ROW WHEN (NEW.kind = 'original') EXECUTE FUNCTION further_work_signable();
"""

CREATE += r"""
-- An output event is written in the same statement group as the fresh cut.
-- Compare the two inserted rows' xmin values (including under a savepoint),
-- never xmin against the top-level transaction id. A later review cannot
-- adopt an ordinary slide cut earlier, or borrow its check.
CREATE FUNCTION further_work_slide_step(
    step further_work_event, request further_work_order, prior further_work_event
) RETURNS boolean AS $$
DECLARE
    cut histology_slide;
    source histology_slide;
    material bigint;
    expected text;
BEGIN
    SELECT * INTO cut FROM histology_slide WHERE id = step.slide_id;
    IF NOT FOUND OR step.output_number IS NOT NULL OR cut.part_id <> request.part_id
       OR cut.stain_revision_id IS DISTINCT FROM request.stain_revision_id THEN
        RETURN false;
    END IF;
    IF step.kind = 'output' THEN
        SELECT * INTO source FROM histology_slide WHERE id = request.slide_id;
        material := coalesce(request.block_id, source.block_id);
        expected := CASE
            WHEN material IS NULL THEN source.kind
            WHEN request.kind = 'unstained' THEN 'unstained'
            WHEN prior.id IS NOT NULL THEN 'recut'
            WHEN request.kind IN ('special','ihc','ish') THEN 'initial'
            ELSE request.kind END;
        RETURN (prior.id IS NULL OR prior.kind = 'rejected')
            AND cut.replaces_id IS NOT DISTINCT FROM prior.slide_id
            AND cut.block_id IS NOT DISTINCT FROM material
            AND cut.kind = expected AND cut.cut_by_id = step.actor_id
            AND cut.revision = 1 AND cut.checked_at IS NULL AND cut.stained_at IS NULL
            AND cut.rejected_at IS NULL;
    ELSIF step.kind = 'completed' THEN
        RETURN prior.kind = 'output' AND prior.slide_id = cut.id AND cut.rejected_at IS NULL
            AND CASE WHEN request.kind = 'unstained' THEN cut.cut_by_id = step.actor_id
                     ELSE cut.checked_at IS NOT NULL AND cut.checked_by_id = step.actor_id END;
    ELSIF step.kind = 'rejected' THEN
        RETURN prior.kind IN ('output','completed') AND prior.slide_id = cut.id
            AND cut.rejected_by_id = step.actor_id AND cut.rejected_at IS NOT NULL
            AND cut.rejected_reason = step.reason;
    END IF;
    RETURN false;
END;
$$ LANGUAGE plpgsql;

-- The control result has exactly the shape accepted by stain_runs.evidence.
CREATE FUNCTION further_work_controls(
    step further_work_event, stain jsonb, fluorescent boolean
) RETURNS boolean AS $$
DECLARE
    paired boolean;
    statuses text[];
BEGIN
    IF NOT (stain ->> 'needs_control')::boolean THEN
        RETURN step.outcome = 'not_required'
           AND (step.control_reference, step.reaction, step.positive, step.negative) = ('','','','');
    END IF;
    paired := stain ->> 'kind' = 'ihc' OR fluorescent IS TRUE;
    IF paired THEN
        statuses := ARRAY[step.positive, step.negative];
    ELSE
        statuses := ARRAY[step.reaction];
    END IF;
    RETURN (NOT paired OR step.reaction = '')
       AND (paired OR (step.positive, step.negative) = ('',''))
       AND statuses <@ ARRAY['acceptable', 'unacceptable', 'missing']
       AND (step.control_reference ~ '\S' OR
            (step.control_reference = '' AND 'missing' = ALL(statuses)))
       AND step.outcome = CASE
            WHEN 'unacceptable' = ANY(statuses) THEN 'unacceptable'
            WHEN 'missing' = ANY(statuses) THEN 'missing'
            ELSE 'acceptable' END;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION further_work_followup(
    step further_work_event, request further_work_order, prior further_work_event
) RETURNS boolean AS $$
DECLARE
    stain jsonb;
    started further_work_event;
    matched boolean;
    expected text;
    bound text;
    stained boolean;
    result text;
BEGIN
    IF step.slide_id IS NOT NULL OR step.output_number IS NULL THEN
        RETURN false;
    END IF;
    IF step.kind = 'output' THEN
        RETURN (prior.id IS NULL OR prior.kind = 'invalidated')
            AND step.output_number = coalesce(prior.output_number, 0) + 1;
    END IF;
    IF prior.id IS NULL OR step.output_number IS DISTINCT FROM prior.output_number
       OR prior.kind = 'invalidated' THEN
        RETURN false;
    END IF;
    IF prior.kind = 'completed' THEN
        RETURN step.kind = 'invalidated';
    END IF;
    IF request.kind = 'unstained' THEN
        RETURN prior.kind = 'output' AND step.kind = 'completed' AND step.actor_id = prior.actor_id;
    END IF;
    SELECT data -> 'stain' INTO stain FROM catalog_stainrevision WHERE id = request.stain_revision_id;
    IF prior.kind IN ('started','scanned') THEN
        SELECT * INTO started FROM further_work_event
          WHERE id = CASE WHEN prior.kind = 'started' THEN prior.id ELSE prior.run_id END;
        IF step.run_id IS DISTINCT FROM started.id THEN
            RETURN false;
        END IF;
        SELECT EXISTS (SELECT FROM further_work_event WHERE run_id = started.id AND observation = 'matched')
            INTO matched;
        IF step.kind = 'scanned' THEN
            IF step.observation = 'mismatch' THEN
                RETURN step.match_digest = '';
            END IF;
            SELECT concat(number, '-FWORK-', request.sequence, '-', step.output_number)
                INTO expected FROM cases_case WHERE id = request.case_id;
            bound := concat_ws('|', 'further_work/1', step.actor_id,
                replace(step.submission_id::text, '-', ''), started.id,
                request.stain_revision_id, request.checksum, expected);
            RETURN step.observation = CASE WHEN matched THEN 'already' ELSE 'matched' END
               AND step.match_digest = encode(sha256(convert_to(bound, 'UTF8')), 'hex');
        ELSIF step.kind = 'ended' THEN
            RETURN matched AND further_work_controls(step, stain, started.fluorescent);
        ELSE
            RETURN step.kind = 'abandoned' AND step.outcome = 'abandoned';
        END IF;
    END IF;
    IF step.kind = 'started' THEN
        RETURN ((stain ->> 'needs_control')::boolean OR stain ->> 'kind' IN ('special','ihc','ish'))
           AND (step.fluorescent IS NOT NULL) =
               ((stain ->> 'needs_control')::boolean AND stain ->> 'kind' <> 'ihc');
    END IF;
    SELECT EXISTS (SELECT FROM further_work_event e WHERE e.order_id = request.id
        AND e.output_number = step.output_number AND e.kind = 'stained') INTO stained;
    IF step.kind = 'stained' THEN
        RETURN NOT stained;
    END IF;
    SELECT e.outcome INTO result FROM further_work_event e
        WHERE e.order_id = request.id AND e.output_number = step.output_number AND e.kind = 'ended'
        ORDER BY sequence DESC LIMIT 1;
    RETURN step.kind = 'completed' AND stained
       AND (NOT (stain ->> 'needs_control')::boolean OR result = 'acceptable');
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION further_work_event_valid() RETURNS trigger AS $$
DECLARE
    request further_work_order;
    prior further_work_event;
    issued boolean;
    bench boolean := NEW.kind NOT IN ('cancelled', 'invalidated');
    valid boolean;
BEGIN
    SELECT * INTO request FROM further_work_order WHERE id = NEW.order_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Select a recorded order.' USING ERRCODE = 'check_violation';
    END IF;
    issued := request.target_id IS NOT NULL;
    PERFORM further_work_case(request.case_id, request.part_id, NEW.patient_id, issued);
    PERFORM FROM further_work_order WHERE id = request.id FOR UPDATE;
    SELECT * INTO prior FROM further_work_event WHERE order_id = request.id
        ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> coalesce(prior.sequence, 0) + 1 THEN
        RAISE EXCEPTION 'Events follow order sequence.' USING ERRCODE = 'check_violation';
    END IF;
    IF prior.kind = 'cancelled' OR NOT further_work_staff(NEW.actor_id, bench, issued)
       OR (NOT bench AND NOT issued AND NEW.actor_id IS DISTINCT FROM (
            SELECT pathologist_id FROM signout_assignment WHERE case_id = request.case_id
            ORDER BY sequence DESC LIMIT 1
       )) THEN
        RAISE EXCEPTION 'The order and actor must still be eligible.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < coalesce(prior.recorded_at, request.ordered_at) THEN
        RAISE EXCEPTION 'Event time must follow the recorded work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'further_work_time';
    END IF;
    IF (NEW.kind IN ('cancelled','invalidated','rejected','abandoned')) <> (NEW.reason ~ '\S')
       OR (NEW.reason <> '' AND NEW.reason !~ '\S')
       OR (NEW.kind = 'started' AND NEW.stainer !~ '\S')
       OR (NEW.kind <> 'started' AND (NEW.stainer <> '' OR NEW.fluorescent IS NOT NULL))
       OR (NEW.kind NOT IN ('scanned','abandoned','ended') AND NEW.run_id IS NOT NULL)
       OR (NEW.kind <> 'scanned' AND (NEW.observation <> '' OR NEW.match_digest <> ''))
       OR (NEW.kind NOT IN ('ended','abandoned') AND NEW.outcome <> '')
       OR (NEW.kind <> 'ended' AND
           (NEW.control_reference, NEW.reaction, NEW.positive, NEW.negative) <> ('','','','')) THEN
        RAISE EXCEPTION 'The evidence must agree with the recorded step.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.kind = 'cancelled' THEN
        valid := NEW.slide_id IS NULL AND NEW.output_number IS NULL
            AND coalesce(prior.kind, '') NOT IN ('completed','started','scanned');
    ELSIF NEW.kind <> 'rejected' AND (
        EXISTS (SELECT FROM histology_slide WHERE id = request.slide_id AND rejected_at IS NOT NULL)
        OR EXISTS (SELECT FROM histology_block WHERE id = request.block_id AND withdrawn_at IS NOT NULL)
    ) THEN
        valid := false;
    ELSIF issued THEN
        valid := further_work_followup(NEW, request, prior);
    ELSE
        valid := further_work_slide_step(NEW, request, prior);
    END IF;
    IF valid IS NOT TRUE THEN
        RAISE EXCEPTION 'This step does not follow the recorded output and evidence.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER further_event_valid BEFORE INSERT ON further_work_event
FOR EACH ROW EXECUTE FUNCTION further_work_event_valid();

CREATE FUNCTION further_work_slide_fresh() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM histology_slide s WHERE s.id = NEW.slide_id AND s.xmin = NEW.xmin) THEN
        RAISE EXCEPTION 'An order only takes a new slide recorded with its output.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER further_slide_fresh AFTER INSERT ON further_work_event
FOR EACH ROW WHEN (NEW.kind = 'output' AND NEW.slide_id IS NOT NULL)
EXECUTE FUNCTION further_work_slide_fresh();

-- An unstained output and its completion are one action in either mode.
-- The step guard above verifies the matching actor and slide or output number.
CREATE FUNCTION further_work_unstained_complete() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT FROM further_work_order WHERE id = NEW.order_id AND kind = 'unstained')
       AND NOT EXISTS (SELECT FROM further_work_event
                       WHERE order_id = NEW.order_id AND sequence = NEW.sequence + 1
                         AND kind = 'completed') THEN
        RAISE EXCEPTION 'Complete the unstained output when it is recorded.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER further_unstained_complete AFTER INSERT ON further_work_event
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'output')
EXECUTE FUNCTION further_work_unstained_complete();

-- A direct writer must not leave a rejected slide as valid evidence or cut a
-- substitute against a different revision. Normal station changes and their
-- events commit together. A cancelled order releases its output to histology.
CREATE FUNCTION further_work_slide_agrees() RETURNS trigger AS $$
DECLARE
    subject bigint;
    original bigint;
    step text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        original := NEW.replaces_id;
        step := 'output';
    ELSIF NEW.rejected_at IS NOT NULL THEN
        original := NEW.id;
        step := 'rejected';
    ELSE
        original := NEW.id;
        step := 'completed';
    END IF;
    SELECT e.order_id INTO subject FROM further_work_event e
        WHERE e.slide_id = original AND e.kind = 'output';
    IF subject IS NOT NULL AND NOT EXISTS (
        SELECT FROM further_work_event e WHERE e.order_id = subject
          AND (e.kind = 'cancelled' OR (e.kind = step AND e.slide_id = NEW.id))
    ) AND NOT EXISTS (
        SELECT FROM further_work_order o JOIN histology_slide s ON s.id = o.slide_id
        WHERE o.id = subject AND s.rejected_at IS NOT NULL AND step <> 'rejected'
    ) THEN
        RAISE EXCEPTION 'Keep the order and its slide events together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER further_slide_steps AFTER UPDATE ON histology_slide
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
WHEN ((OLD.checked_at IS NULL AND NEW.checked_at IS NOT NULL)
   OR (OLD.rejected_at IS NULL AND NEW.rejected_at IS NOT NULL))
EXECUTE FUNCTION further_work_slide_agrees();
CREATE CONSTRAINT TRIGGER further_slide_replacement AFTER INSERT ON histology_slide
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.replaces_id IS NOT NULL)
EXECUTE FUNCTION further_work_slide_agrees();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE further_work_order, further_work_event IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM further_work_order) OR EXISTS (SELECT FROM further_work_event) THEN
        RAISE EXCEPTION 'Further work history must be retained.' USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER further_slide_replacement ON histology_slide;
DROP TRIGGER further_slide_steps ON histology_slide;
DROP FUNCTION further_work_slide_agrees();
DROP TRIGGER further_unstained_complete ON further_work_event;
DROP FUNCTION further_work_unstained_complete();
DROP TRIGGER further_slide_fresh ON further_work_event;
DROP FUNCTION further_work_slide_fresh();
DROP TRIGGER further_event_valid ON further_work_event;
DROP FUNCTION further_work_event_valid();
DROP FUNCTION further_work_followup(further_work_event, further_work_order, further_work_event);
DROP FUNCTION further_work_controls(further_work_event, jsonb, boolean);
DROP FUNCTION further_work_slide_step(further_work_event, further_work_order, further_work_event);
DROP TRIGGER further_work_signable ON reports_reportversion;
DROP FUNCTION further_work_signable();
DROP TRIGGER further_order_valid ON further_work_order;
DROP FUNCTION further_work_order_valid();
DROP FUNCTION further_work_ready(bigint);
DROP FUNCTION further_work_open(bigint);
DROP FUNCTION further_work_case(bigint,bigint,bigint,boolean);
DROP FUNCTION further_work_staff(bigint,boolean,boolean);
"""


class Migration(migrations.Migration):
    dependencies = [("further_work", "0001_initial")]
    operations = [migrations.RunSQL(CREATE, DROP)]
