"""Keep first-negative selection, independent reviews and their decisions before release."""

from importlib import import_module

import django.contrib.postgres.fields
import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

PRIMARY = import_module("cytology.migrations.0006_primary")
WORKLOAD = import_module("cytology.migrations.0007_workload")

# Reuse the guards and time-zone rules in 0007. Extend only who may record a
# day, who may be assessed and the records contributing to the rolling count.
OLD_SLIDES = WORKLOAD.PROJECTION.split("CREATE FUNCTION cytology_workload_state")[0].replace(
    "CREATE VIEW", "CREATE OR REPLACE VIEW"
)
SLIDES = (
    OLD_SLIDES.rstrip().removesuffix(";")
    + """
    UNION ALL
    SELECT 'rescreen', r.id, s.slide_id, r.recorded_by_id, r.recorded_at, r.case_id
    FROM cytology_rescreenresult r
    JOIN cytology_gynecologyscreenslide s ON s.screening_id = r.primary_id
    WHERE r.action = 'rescreen';
"""
)
OLD_WORKLOAD = WORKLOAD.RECORDS[
    WORKLOAD.RECORDS.index("CREATE FUNCTION cytology_workload_valid") : WORKLOAD.RECORDS.index(
        "CREATE FUNCTION cytology_workload_audited"
    )
].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
NEW_WORKLOAD = OLD_WORKLOAD.replace(
    "IF NOT catalog_gynecology_member(person, ARRAY['cytotechnologist','admin']) THEN",
    """IF NOT catalog_gynecology_member(person, ARRAY['cytotechnologist','admin'])
           AND NOT cytology_review_grant(person, 'rescreen_gynecologic_cytology') THEN""",
)
OLD_QUEUE = PRIMARY.PROJECTION[
    PRIMARY.PROJECTION.index("CREATE FUNCTION cytology_primary_queue") :
].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
QUEUE = OLD_QUEUE.replace(
    "cytology_primary_state(subject)", "cytology_rescreen_state(subject)"
).replace("recorded_by_id = author", "primary_author_id = author")

# Fresh grants for either action. Hold the same identity and groups as the
# account gates. Direct grant ends are checked after any row lock waits.
GRANT = (
    WORKLOAD.RECORDS[
        WORKLOAD.RECORDS.index(
            "CREATE FUNCTION cytology_workload_supervisor"
        ) : WORKLOAD.RECORDS.index("CREATE FUNCTION cytology_workload_valid")
    ]
    .replace(
        "cytology_workload_supervisor(person bigint)",
        "cytology_review_grant(person bigint, capability text)",
    )
    .replace("p.codename = 'supervise_cytology'", "p.codename = capability")
    .replace("transaction_timestamp()", "clock_timestamp()")
)

COMMON = r"""
CREATE FUNCTION cytology_hold_selection() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM pg_advisory_xact_lock(19627, 0);
END;
$$;

-- Sort after cytology_hold_screening (workload) and before primary validation.
CREATE FUNCTION cytology_lock_selection() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock_shared(19553, mod(NEW.recorded_by_id, 2147483647)::integer);
    PERFORM cytology_hold_selection();
    IF TG_TABLE_NAME = 'cytology_gynecologyscreen' THEN
        IF NEW.previous_id IS NOT NULL AND NEW.recorded_at < (
            SELECT recorded_at FROM cytology_rescreen_state(NEW.case_id)
        ) THEN
            RAISE EXCEPTION 'Record a primary revision after any rescreening work.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_primary_time';
        END IF;
    ELSIF NEW.recorded_at IS DISTINCT FROM statement_timestamp() THEN
        RAISE EXCEPTION 'Use the database recording time.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_time';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION cytology_first_negative(subject bigint) RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT s.id FROM cytology_gynecologyscreen s
    JOIN catalog_gynecologychoicerevision i ON i.id = s.interpretation_id
    WHERE s.case_id = subject AND i.is_negative ORDER BY s.number LIMIT 1;
$$;

CREATE FUNCTION cytology_pending_group()
RETURNS TABLE (group_id bigint, policy_id bigint, members bigint[], deadline timestamptz)
LANGUAGE sql STABLE AS $$
    SELECT e.group_id, e.policy_id, array_agg(e.id ORDER BY e.id),
           min(e.recorded_at) + interval '1 hour'
    FROM cytology_rescreenenrollment e
    WHERE NOT EXISTS (SELECT FROM cytology_rescreendraw d WHERE d.group_id = e.group_id)
    GROUP BY e.group_id, e.policy_id;
$$;

CREATE FUNCTION cytology_rescreen_audited() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    label text := replace(TG_TABLE_NAME, 'cytology_', 'cytology.');
    payload jsonb;
BEGIN
    CASE TG_TABLE_NAME
        WHEN 'cytology_rescreenpolicy' THEN
            payload := jsonb_build_object('sequence', NEW.sequence, 'previous', NEW.previous_id);
        WHEN 'cytology_rescreenenrollment' THEN
            payload := jsonb_build_object('case', NEW.case_id, 'primary', NEW.primary_id);
        WHEN 'cytology_rescreendraw' THEN
            payload := jsonb_build_object('group', NEW.group_id);
        WHEN 'cytology_rescreenmark' THEN
            payload := jsonb_build_object('case', NEW.case_id, 'number', 1, 'previous', NULL);
        ELSE
            payload := jsonb_build_object(
                'case', NEW.case_id, 'number', NEW.number, 'previous', NEW.previous_id
            );
    END CASE;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a WHERE a.id = NEW.audit_event_id AND a.xmin = NEW.xmin
        AND a.object_type = label AND a.object_id = NEW.id::text AND a.action = label
        AND a.actor_id = NEW.recorded_by_id AND a.before = '{}'::jsonb AND a.reason = ''
        AND a.after::text = payload::text
        AND a.occurred_at BETWEEN transaction_timestamp() AND NEW.recorded_at
    ) OR NOT EXISTS (
        SELECT FROM accounts_user u WHERE u.id = NEW.recorded_by_id AND NEW.recorder =
            coalesce(nullif(btrim(u.first_name || ' ' || u.last_name), ''), u.username)
    ) THEN
        RAISE EXCEPTION 'Keep the exact rescreening change with its fresh attributed audit event.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;

CREATE FUNCTION cytology_rescreen_policy() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prior cytology_rescreenpolicy;
BEGIN
    SELECT * INTO prior FROM cytology_rescreenpolicy ORDER BY sequence DESC LIMIT 1;
    IF NOT catalog_gynecology_member(NEW.recorded_by_id, ARRAY['admin'])
       OR NEW.previous_id IS DISTINCT FROM prior.id OR NEW.sequence <> coalesce(prior.sequence, 0) + 1
       OR NEW.percent = prior.percent OR normalize(NEW.reason, NFKC) !~ '\S'
       OR NEW.recorded_at < prior.recorded_at THEN
        RAISE EXCEPTION 'An administrator must enter an ordered change with a reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION cytology_rescreen_enrollment() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pending record;
    active cytology_rescreenpolicy;
    initial cytology_gynecologyscreen;
BEGIN
    SELECT * INTO active FROM cytology_rescreenpolicy ORDER BY sequence DESC LIMIT 1;
    SELECT * INTO initial FROM cytology_gynecologyscreen
        WHERE id = cytology_first_negative(NEW.case_id);
    SELECT * INTO pending FROM cytology_pending_group();
    PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
    IF active.id IS NULL OR initial.id IS NULL OR NOT stain_runs_open_case(NEW.case_id)
       OR NEW.primary_id <> initial.id OR NEW.policy_id <> active.id
       OR NEW.recorded_at < greatest(initial.recorded_at, active.recorded_at)
       OR NEW.group_id <> coalesce(pending.group_id, initial.id)
       OR pending.policy_id <> active.id OR cardinality(pending.members) >= 10
       OR NEW.recorded_at >= pending.deadline
       OR NOT (
           (NEW.recorded_by_id = initial.recorded_by_id AND EXISTS (
               SELECT FROM cytology_gynecologyscreen s JOIN core_auditevent a
                 ON a.id = NEW.audit_event_id AND a.xmin = s.xmin WHERE s.id = initial.id
           )) OR (active.sequence = 1 AND NEW.recorded_by_id = active.recorded_by_id AND EXISTS (
               SELECT FROM cytology_rescreenpolicy p JOIN core_auditevent a
                 ON a.id = NEW.audit_event_id AND a.xmin = p.xmin WHERE p.id = active.id
           ))
       ) THEN
        RAISE EXCEPTION 'Include the first negative exactly once under its current policy.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_group';
    END IF;
    RETURN NEW;
END;
$$;

-- The database supplies the complete permutation. A tied random key leads to
-- another draw before recording any rank. No caller supplies the winners.
CREATE FUNCTION cytology_rescreen_order(entries bigint[]) RETURNS bigint[]
LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    ordered bigint[];
    keys integer;
BEGIN
    LOOP
        WITH ranked AS MATERIALIZED (
            SELECT id, gen_random_uuid() AS rank FROM unnest(entries) id
        )
        SELECT array_agg(id ORDER BY rank), count(DISTINCT rank)
        INTO ordered, keys FROM ranked;
        EXIT WHEN keys = cardinality(entries);
    END LOOP;
    RETURN ordered;
END;
$$;

CREATE FUNCTION cytology_rescreen_draw() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pending record;
    rate integer;
    staff boolean;
    scheduled boolean;
    minimum bigint[];
BEGIN
    SELECT * INTO pending FROM cytology_pending_group();
    SELECT percent INTO rate FROM cytology_rescreenpolicy WHERE id = pending.policy_id;
    staff := catalog_gynecology_member(NEW.recorded_by_id, ARRAY['admin','cytotechnologist'])
        OR cytology_review_grant(NEW.recorded_by_id, 'rescreen_gynecologic_cytology')
        OR cytology_review_grant(NEW.recorded_by_id, 'supervise_cytology');
    scheduled := EXISTS (
        SELECT FROM jobs_jobsettings WHERE system_account_id = NEW.recorded_by_id
    );
    IF pending.group_id IS NULL OR NEW.group_id <> pending.group_id
       OR NEW.policy_id <> pending.policy_id OR NEW.algorithm <> 1
       OR NEW.ranking IS NOT NULL OR NEW.mandatory IS NOT NULL OR NEW.winners IS NOT NULL
       OR NEW.replacements IS NOT NULL OR NEW.members IS NOT NULL OR NEW.quota IS NOT NULL
       OR NEW.recorded_at < (
           SELECT max(recorded_at) FROM cytology_rescreenenrollment WHERE group_id = NEW.group_id
       ) OR NOT (CASE NEW.cause
           WHEN 'setup' THEN EXISTS (
               SELECT FROM cytology_rescreenpolicy p JOIN core_auditevent a
                 ON a.id = NEW.audit_event_id AND a.xmin = p.xmin
               WHERE p.id = NEW.policy_id AND p.sequence = 1 AND p.recorded_by_id = NEW.recorded_by_id
           )
           WHEN 'full' THEN staff AND cardinality(pending.members) = 10
           WHEN 'expired' THEN (staff OR scheduled) AND NEW.recorded_at >= pending.deadline
           WHEN 'manual' THEN staff AND cardinality(pending.members) < 10
           WHEN 'policy' THEN EXISTS (
               SELECT FROM cytology_rescreenpolicy
               WHERE previous_id = NEW.policy_id AND recorded_by_id = NEW.recorded_by_id
                 AND recorded_at <= NEW.recorded_at
           )
           ELSE false END) THEN
        RAISE EXCEPTION 'Check the pending group, the draw time and the account closing it.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_group';
    END IF;
    NEW.members := cardinality(pending.members);
    NEW.quota := (NEW.members * rate + 99) / 100;
    NEW.ranking := cytology_rescreen_order(pending.members);
    IF ARRAY(SELECT id FROM unnest(NEW.ranking) id ORDER BY id) <> pending.members THEN
        RAISE EXCEPTION 'Every pending member needs a distinct rank.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_group';
    END IF;
    NEW.winners := NEW.ranking[1:NEW.quota];
    NEW.mandatory := ARRAY(
        SELECT e.id FROM cytology_rescreenenrollment e
        LEFT JOIN cytology_rescreenmark m ON m.case_id = e.case_id
        WHERE e.group_id = NEW.group_id AND (NEW.cause = 'setup' OR m.id IS NOT NULL)
        ORDER BY e.id
    );
    minimum := ARRAY(
        SELECT id FROM unnest(NEW.ranking) WITH ORDINALITY AS ranked(id, ordinal)
        WHERE NOT id = ANY(NEW.mandatory) ORDER BY ordinal LIMIT NEW.quota
    );
    NEW.replacements := ARRAY(
        SELECT id FROM unnest(minimum) id WHERE NOT id = ANY(NEW.winners)
    );
    RETURN NEW;
END;
$$;

-- No direct primary, first policy or tenth enrollment can commit without
-- the associated proof, even when constraints are deferred to commit.
CREATE FUNCTION cytology_rescreen_enrolled() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pending record;
BEGIN
    IF TG_TABLE_NAME = 'cytology_gynecologyscreen' THEN
        IF EXISTS (SELECT FROM cytology_rescreenpolicy)
           AND cytology_first_negative(NEW.case_id) IS NOT NULL
           AND NOT EXISTS (SELECT FROM cytology_rescreenenrollment WHERE case_id = NEW.case_id) THEN
            RAISE EXCEPTION 'Keep the enrollment with the first negative.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSIF TG_TABLE_NAME = 'cytology_rescreenpolicy' THEN
        IF NEW.sequence = 1 AND EXISTS (
            SELECT FROM cytology_gynecologyworkflow w
            JOIN cytology_gynecologyscreen s ON s.id = cytology_first_negative(w.case_id)
            WHERE stain_runs_open_case(w.case_id) AND s.recorded_at <= NEW.recorded_at
              AND NOT EXISTS (
                  SELECT FROM cytology_rescreenenrollment e JOIN cytology_rescreendraw d
                    ON d.group_id = e.group_id WHERE e.case_id = w.case_id AND d.cause = 'setup'
              )
        ) THEN
            RAISE EXCEPTION 'Include all open first negatives at setup.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    SELECT * INTO pending FROM cytology_pending_group();
    IF cardinality(pending.members) >= 10 OR pending.policy_id <> (
        SELECT id FROM cytology_rescreenpolicy ORDER BY sequence DESC LIMIT 1
    ) THEN
        RAISE EXCEPTION 'Close a full group or one under a previous percentage.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
"""

STATE = """
CREATE FUNCTION cytology_rescreen_state(subject bigint)
RETURNS TABLE (
    primary_id bigint, primary_author_id bigint, primary_at timestamptz, covered boolean,
    policy_id bigint, percent integer, enrollment_id bigint, enrolled_by_id bigint,
    mark_id bigint, draw_id bigint, supplement_id bigint, deadline timestamptz,
    selected_at timestamptz, result_id bigint, result_at timestamptz,
    result_interpretation_id bigint, result_effective_id bigint,
    decision_id bigint, decision_at timestamptz, stage text, route text,
    interpretation_id bigint, effective_interpretation_id bigint, recorded_at timestamptz
) LANGUAGE sql STABLE AS $$
    WITH facts AS MATERIALIZED (
        SELECT p.head_id, p.recorded_by_id, p.recorded_at, p.covered, p.route,
               s.interpretation_id AS original, p.effective_interpretation_id AS effective,
               start.recorded_by_id AS first_author, e.id AS enrollment, e.policy_id,
               policy.percent, m.id AS mark, d.id AS draw, extra.id AS supplement,
               CASE WHEN d.id IS NULL THEN (
                   SELECT min(recorded_at) + interval '1 hour' FROM cytology_rescreenenrollment
                   WHERE group_id = e.group_id
               ) END AS deadline,
               CASE WHEN e.id = ANY(d.winners || d.mandatory || d.replacements)
                        THEN d.recorded_at
                    WHEN d.id IS NOT NULL THEN least(m.recorded_at, extra.recorded_at)
               END AS selected,
               r.id AS result, r.recorded_at AS reviewed, r.interpretation_id AS reviewed_choice,
               CASE WHEN r.primary_id = p.head_id AND p.covered AND r.action <> 'void'
                    THEN catalog_gynecology_effective(r.interpretation_id) END AS reviewed_effective,
               decision.id AS decision, decision.result_id AS decided,
               decision.interpretation_id AS accepted, decision.recorded_at AS decided_at,
               last_change.number AS changed, resolved.number AS resolved,
               greatest(p.recorded_at, policy.recorded_at, m.recorded_at, e.recorded_at,
                        d.recorded_at, extra.recorded_at, r.recorded_at, decision.recorded_at) AS latest
        FROM cytology_primary_state(subject) p
        LEFT JOIN cytology_gynecologyscreen s ON s.id = p.head_id
        LEFT JOIN cytology_rescreenenrollment e ON e.case_id = subject
        LEFT JOIN cytology_gynecologyscreen start ON start.id = coalesce(
            e.primary_id, cytology_first_negative(subject)
        )
        LEFT JOIN cytology_rescreenpolicy policy ON policy.id = e.policy_id
        LEFT JOIN cytology_rescreendraw d ON d.group_id = e.group_id
        LEFT JOIN cytology_rescreenmark m ON m.case_id = subject
        LEFT JOIN cytology_rescreenmark extra ON extra.supplement_id = e.id
        LEFT JOIN LATERAL (
            SELECT * FROM cytology_rescreenresult WHERE case_id = subject
            ORDER BY number DESC LIMIT 1
        ) r ON true
        LEFT JOIN LATERAL (
            SELECT * FROM cytology_rescreendecision WHERE case_id = subject
            ORDER BY number DESC LIMIT 1
        ) decision ON true
        LEFT JOIN cytology_rescreenresult resolved ON resolved.id = decision.result_id
        LEFT JOIN LATERAL (
            SELECT x.number FROM cytology_rescreenresult x
            JOIN cytology_gynecologyscreen y ON y.id = x.primary_id
            JOIN catalog_gynecologychoicerevision i ON i.id = x.interpretation_id
            JOIN catalog_gynecologychoicerevision j ON j.id = y.interpretation_id
            WHERE x.case_id = subject AND i.choice_id <> j.choice_id
            ORDER BY x.number DESC LIMIT 1
        ) last_change ON true
    ), status AS (
        SELECT f.*,
            CASE WHEN NOT stain_runs_open_case(subject) THEN 'screen'
                 WHEN f.first_author IS NOT NULL AND f.enrollment IS NULL THEN 'setup'
                 WHEN f.enrollment IS NOT NULL AND f.draw IS NULL THEN 'draw'
                 WHEN NOT f.covered THEN 'screen'
                 WHEN f.selected IS NULL THEN 'clear'
                 WHEN f.reviewed_effective IS NULL THEN 'waiting'
                 WHEN f.changed > coalesce(f.resolved, 0) THEN 'changed'
                 ELSE 'clear' END AS stage,
            f.reviewed_effective IS NOT NULL AND f.decided = f.result AS has_decision
        FROM facts f
    )
    SELECT f.head_id, f.recorded_by_id, f.recorded_at, f.covered, f.policy_id, f.percent::integer,
           f.enrollment, f.first_author, f.mark, f.draw, f.supplement, f.deadline, f.selected,
           CASE WHEN f.reviewed_effective IS NOT NULL THEN f.result END,
           CASE WHEN f.reviewed_effective IS NOT NULL THEN f.reviewed END,
           CASE WHEN f.reviewed_effective IS NOT NULL THEN f.reviewed_choice END,
           f.reviewed_effective,
           CASE WHEN f.has_decision THEN f.decision END,
           CASE WHEN f.has_decision THEN f.decided_at END, f.stage,
           CASE WHEN f.stage = 'clear' THEN
               CASE WHEN f.changed IS NOT NULL THEN 'confirmation' ELSE f.route END END,
           CASE WHEN f.stage = 'clear' THEN
               CASE WHEN f.has_decision THEN f.accepted ELSE f.original END END,
           CASE WHEN f.stage = 'clear' THEN
               CASE WHEN f.has_decision AND f.accepted = f.reviewed_choice
                    THEN f.reviewed_effective ELSE f.effective END END,
           f.latest
    FROM status f;
$$;
"""

REVIEW = r"""
-- A flag arriving after a draw always adds its own case. If it overlaps
-- a winner, including a previous supplement, preserve the original floor
-- by selecting the next unselected open case in the same private order.
CREATE FUNCTION cytology_rescreen_mark() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    drawing cytology_rescreendraw;
    member bigint;
    candidate record;
BEGIN
    IF NOT catalog_gynecology_member(NEW.recorded_by_id, ARRAY['admin','cytotechnologist'])
       OR NOT EXISTS (
           SELECT FROM cytology_gynecologyscreen p WHERE p.id = NEW.primary_id
             AND p.recorded_by_id = NEW.recorded_by_id AND (
                 normalize(NEW.reason, NFKC) ~ '\S' OR (NEW.reason = '' AND EXISTS (
                     SELECT FROM core_auditevent a WHERE a.id = NEW.audit_event_id AND a.xmin = p.xmin
                 ))
             )
       ) OR cytology_first_negative(NEW.case_id) IS NULL
       OR NEW.supplement_id IS NOT NULL OR NEW.exhausted THEN
        RAISE EXCEPTION 'Only the current screener can mark a case with a negative entry.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_valid';
    END IF;
    SELECT id INTO member FROM cytology_rescreenenrollment WHERE case_id = NEW.case_id;
    SELECT d.* INTO drawing FROM cytology_rescreendraw d
    JOIN cytology_rescreenenrollment e ON d.group_id = e.group_id WHERE e.id = member;
    IF member = ANY(drawing.winners || drawing.replacements)
       OR EXISTS (SELECT FROM cytology_rescreenmark WHERE supplement_id = member) THEN
        FOR candidate IN
            SELECT e.id, e.case_id FROM cytology_rescreenenrollment e
            WHERE e.group_id = drawing.group_id
              AND NOT e.id = ANY(drawing.winners || drawing.mandatory || drawing.replacements)
              AND NOT EXISTS (SELECT FROM cytology_rescreenmark m
                              WHERE m.case_id = e.case_id OR m.supplement_id = e.id)
            ORDER BY array_position(drawing.ranking, e.id)
        LOOP
            -- R1 holds its own case, never the group. Check again after the wait.
            PERFORM FROM cases_case WHERE id = candidate.case_id FOR UPDATE;
            IF stain_runs_open_case(candidate.case_id) THEN
                NEW.supplement_id := candidate.id;
                EXIT;
            END IF;
        END LOOP;
        NEW.exhausted := NEW.supplement_id IS NULL;
    END IF;
    RETURN NEW;
END;
$$;

-- Repeat the account, choice, patient and material locks for direct writers.
-- These entries never replace or refund the original examination.
CREATE FUNCTION cytology_rescreen_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    live record;
    screen cytology_gynecologyscreen;
    prior cytology_rescreenresult;
    decision cytology_rescreendecision;
    requested bigint[];
    last_time timestamptz;
    parent bigint;
    selected bigint;
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(19553, mod(NEW.recorded_by_id, 2147483647)::integer);
    SELECT * INTO screen FROM cytology_gynecologyscreen
        WHERE id = NEW.primary_id AND case_id = NEW.case_id;
    SELECT * INTO prior FROM cytology_rescreenresult
        WHERE case_id = NEW.case_id ORDER BY number DESC LIMIT 1;
    SELECT * INTO decision FROM cytology_rescreendecision
        WHERE case_id = NEW.case_id ORDER BY number DESC LIMIT 1;
    requested := ARRAY(
        SELECT value::bigint FROM jsonb_each_text(screen.adequacies)
    ) || ARRAY[screen.interpretation_id];
    IF prior.primary_id = screen.id AND catalog_gynecology_effective(prior.interpretation_id)
         IS NOT NULL THEN
        requested := array_append(requested, prior.interpretation_id);
    END IF;
    IF TG_TABLE_NAME <> 'cytology_rescreenmark' THEN
        requested := array_append(requested, NEW.interpretation_id);
    END IF;
    PERFORM FROM catalog_gynecologychoice c JOIN catalog_gynecologychoicerevision r
        ON r.choice_id = c.id WHERE r.id = ANY(requested) ORDER BY c.id FOR SHARE OF c;
    PERFORM FROM patients_patient WHERE id = NEW.patient_id FOR SHARE;
    PERFORM FROM cases_case WHERE id = NEW.case_id AND revision = NEW.case_revision
        AND patient_id = NEW.patient_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Check the open case and patient at the time of recording.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM FROM cases_part WHERE case_id = NEW.case_id ORDER BY sequence FOR UPDATE;
    PERFORM FROM histology_slide s JOIN cases_part p ON s.part_id = p.id
        WHERE p.case_id = NEW.case_id ORDER BY s.id FOR UPDATE OF s;
    SELECT * INTO live FROM cytology_rescreen_state(NEW.case_id);
    IF NOT FOUND OR NOT live.covered OR NEW.primary_id IS DISTINCT FROM live.primary_id
       OR prior.id IS DISTINCT FROM (
            SELECT id FROM cytology_rescreenresult WHERE case_id = NEW.case_id
            ORDER BY number DESC LIMIT 1
       ) OR decision.id IS DISTINCT FROM (
            SELECT id FROM cytology_rescreendecision WHERE case_id = NEW.case_id
            ORDER BY number DESC LIMIT 1
       ) THEN
        RAISE EXCEPTION 'Review the current primary and all its material before recording.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT max(created_at) INTO last_time FROM catalog_gynecologychoicerevision
        WHERE id IN (SELECT catalog_gynecology_effective(id) FROM unnest(requested) id);
    IF NEW.recorded_at IS DISTINCT FROM statement_timestamp()
       OR NEW.recorded_at < greatest(live.recorded_at, prior.recorded_at, decision.recorded_at,
                                    last_time, reports_cytology_recorded_at(NEW.case_id)) THEN
        RAISE EXCEPTION 'Record the review after the work it covers.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_time';
    END IF;
    IF TG_TABLE_NAME = 'cytology_rescreenmark' THEN
        RETURN NEW;
    END IF;
    SELECT choice_id INTO parent FROM catalog_gynecologychoicerevision
        WHERE id = screen.interpretation_id;
    SELECT choice_id INTO selected FROM catalog_gynecologychoicerevision
        WHERE id = prior.interpretation_id;
    IF TG_TABLE_NAME = 'cytology_rescreenresult' THEN
        IF NOT cytology_review_grant(NEW.recorded_by_id, 'rescreen_gynecologic_cytology') THEN
            RAISE EXCEPTION 'The rescreening grant is required.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_grant';
        END IF;
        IF NEW.recorded_by_id IN (live.primary_author_id, live.enrolled_by_id)
           OR NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
           OR ((prior.id IS NOT NULL OR NEW.reason <> '') AND normalize(NEW.reason, NFKC) !~ '\S')
           OR NEW.action NOT IN ('rescreen','correct','void')
           OR (NEW.action = 'rescreen' AND live.stage <> 'waiting')
           OR (NEW.action <> 'rescreen' AND (
                live.result_id IS NULL OR prior.recorded_by_id <> NEW.recorded_by_id
           ))
           OR (NEW.action = 'correct' AND NEW.interpretation_id = live.result_effective_id)
           OR (NEW.action = 'void' AND NEW.interpretation_id IS NOT NULL)
           OR (NEW.action <> 'void' AND NOT EXISTS (
               SELECT FROM catalog_gynecologychoicerevision r WHERE r.id = NEW.interpretation_id
                 AND r.kind = 'interpretation' AND catalog_gynecology_effective(r.id) = r.id
           )) THEN
            RAISE EXCEPTION 'Check the independent reviewer, selection, predecessor and choice.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        IF NOT cytology_review_grant(NEW.recorded_by_id, 'supervise_cytology') THEN
            RAISE EXCEPTION 'The supervision grant is required.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_rescreen_grant';
        END IF;
        IF NEW.previous_id IS DISTINCT FROM decision.id OR NEW.number <> coalesce(decision.number, 0) + 1
           OR NEW.result_id IS DISTINCT FROM live.result_id OR normalize(NEW.reason, NFKC) !~ '\S'
           OR (live.stage <> 'changed' AND live.decision_id IS NULL)
           OR (live.decision_id IS NOT NULL AND NEW.interpretation_id = decision.interpretation_id)
           OR NEW.interpretation_id NOT IN (screen.interpretation_id, prior.interpretation_id)
           OR (parent = selected AND NEW.interpretation_id <> screen.interpretation_id) THEN
            RAISE EXCEPTION 'Choose a current interpretation and record a reasoned decision.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
"""

TABLES = (
    "cytology_rescreenpolicy",
    "cytology_rescreenenrollment",
    "cytology_rescreendraw",
    "cytology_rescreenmark",
    "cytology_rescreenresult",
    "cytology_rescreendecision",
)
DROP_TRIGGERS = """
DROP TRIGGER cytology_rescreen_policy ON cytology_rescreenpolicy;
DROP TRIGGER cytology_rescreen_enrollment ON cytology_rescreenenrollment;
DROP TRIGGER cytology_rescreen_draw ON cytology_rescreendraw;
DROP TRIGGER cytology_rescreen_validate_mark ON cytology_rescreenmark;
DROP TRIGGER cytology_hold_screening ON cytology_rescreenresult;
DROP TRIGGER cytology_workload_check ON cytology_rescreenresult;
"""
TRIGGERS = """
CREATE TRIGGER cytology_rescreen_policy BEFORE INSERT ON cytology_rescreenpolicy
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_policy();
CREATE TRIGGER cytology_rescreen_enrollment BEFORE INSERT ON cytology_rescreenenrollment
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_enrollment();
CREATE TRIGGER cytology_rescreen_draw BEFORE INSERT ON cytology_rescreendraw
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_draw();
CREATE TRIGGER cytology_rescreen_validate_mark BEFORE INSERT ON cytology_rescreenmark
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_mark();
CREATE TRIGGER cytology_hold_screening BEFORE INSERT ON cytology_rescreenresult
    FOR EACH ROW WHEN (NEW.action = 'rescreen') EXECUTE FUNCTION cytology_hold_screening();
CREATE TRIGGER cytology_workload_check AFTER INSERT ON cytology_rescreenresult
    FOR EACH ROW WHEN (NEW.action = 'rescreen') EXECUTE FUNCTION cytology_workload_check();
"""
for table in TABLES:
    DROP_TRIGGERS += f"""
DROP TRIGGER cytology_rescreen_audited ON {table};
DROP TRIGGER cytology_rescreen_kept ON {table};
"""
    TRIGGERS += f"""
CREATE TRIGGER cytology_rescreen_audited AFTER INSERT ON {table}
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_audited();
CREATE TRIGGER cytology_rescreen_kept BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
for table in (*TABLES[:4], "cytology_gynecologyscreen"):
    DROP_TRIGGERS += f"DROP TRIGGER cytology_lock_selection ON {table};\n"
    TRIGGERS += f"""
CREATE TRIGGER cytology_lock_selection BEFORE INSERT ON {table}
    FOR EACH ROW EXECUTE FUNCTION cytology_lock_selection();
"""
for table in TABLES[3:]:
    DROP_TRIGGERS += f"DROP TRIGGER cytology_rescreen_valid ON {table};\n"
    TRIGGERS += f"""
CREATE TRIGGER cytology_rescreen_valid BEFORE INSERT ON {table}
    FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_valid();
"""
for table in ("cytology_gynecologyscreen", *TABLES[:2]):
    DROP_TRIGGERS += f"DROP TRIGGER cytology_rescreen_enrolled ON {table};\n"
    TRIGGERS += f"""
CREATE CONSTRAINT TRIGGER cytology_rescreen_enrolled AFTER INSERT ON {table}
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION cytology_rescreen_enrolled();
"""

REVERSE_GUARD = f"""
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_gynecologyscreen, {", ".join(TABLES)} IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF {" OR ".join(f"EXISTS (SELECT FROM {table})" for table in TABLES)}
       OR EXISTS (SELECT FROM core_auditevent WHERE starts_with(object_type, 'cytology.rescreen')
                  OR starts_with(action, 'cytology.rescreen'))
       OR EXISTS (SELECT FROM core_accessrecord WHERE starts_with(object_type, 'cytology.rescreen'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0008 while rescreening history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
REVERSE = (
    DROP_TRIGGERS
    + """
DROP FUNCTION cytology_rescreen_state(bigint);
DROP FUNCTION cytology_first_negative(bigint);
DROP FUNCTION cytology_pending_group();
DROP FUNCTION cytology_review_grant(bigint, text);
DROP FUNCTION cytology_hold_selection();
DROP FUNCTION cytology_rescreen_order(bigint[]);
"""
)
for name in (
    "cytology_rescreen_valid",
    "cytology_rescreen_mark",
    "cytology_rescreen_draw",
    "cytology_rescreen_enrolled",
    "cytology_rescreen_enrollment",
    "cytology_rescreen_policy",
    "cytology_rescreen_audited",
    "cytology_lock_selection",
):
    REVERSE += f"DROP FUNCTION {name}();\n"


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0008_rescreen_gynecologic_cytology"),
        ("jobs", "0003_report_notice_organization"),
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0007_gynecology_settings"),
        ("core", "0014_lab_call_log_placement"),
        ("cytology", "0007_workload"),
        ("patients", "0003_patient_merges"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RescreenEnrollment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("group_id", models.PositiveBigIntegerField(db_index=True)),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "case",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "primary",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyscreen",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="RescreenMark",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("case_revision", models.PositiveIntegerField()),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("exhausted", models.BooleanField(default=False)),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "case",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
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
                    "primary",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyscreen",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "supplement",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.rescreenenrollment",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="RescreenPolicy",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("sequence", models.PositiveIntegerField(unique=True)),
                ("percent", models.PositiveSmallIntegerField()),
                ("reason", models.CharField(max_length=1000)),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.rescreenpolicy",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="rescreenenrollment",
            name="policy",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cytology.rescreenpolicy",
            ),
        ),
        migrations.CreateModel(
            name="RescreenDraw",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("group_id", models.PositiveBigIntegerField(unique=True)),
                ("cause", models.CharField(max_length=10)),
                ("algorithm", models.PositiveSmallIntegerField(default=1)),
                ("members", models.PositiveSmallIntegerField(editable=False)),
                ("quota", models.PositiveSmallIntegerField(editable=False)),
                (
                    "ranking",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.BigIntegerField(), editable=False, size=None
                    ),
                ),
                (
                    "winners",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.BigIntegerField(), editable=False, size=None
                    ),
                ),
                (
                    "mandatory",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.BigIntegerField(), editable=False, size=None
                    ),
                ),
                (
                    "replacements",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.BigIntegerField(), editable=False, size=None
                    ),
                ),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "policy",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.rescreenpolicy",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="RescreenResult",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("case_revision", models.PositiveIntegerField()),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("number", models.PositiveIntegerField()),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("rescreen", "Rescreened"),
                            ("correct", "Rescreen corrected"),
                            ("void", "Rescreen voided"),
                        ],
                        max_length=8,
                    ),
                ),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "interpretation",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.gynecologychoicerevision",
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
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.rescreenresult",
                    ),
                ),
                (
                    "primary",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyscreen",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="RescreenDecision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("case_revision", models.PositiveIntegerField()),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("number", models.PositiveIntegerField()),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "interpretation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.gynecologychoicerevision",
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
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.rescreendecision",
                    ),
                ),
                (
                    "primary",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyscreen",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "result",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.rescreenresult",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="rescreenpolicy",
            constraint=models.CheckConstraint(
                condition=models.Q(("percent__range", (10, 100))), name="rescreen_policy_percent"
            ),
        ),
        migrations.AddIndex(
            model_name="rescreenresult",
            index=models.Index(
                condition=models.Q(("action", "rescreen")),
                fields=["recorded_by", "recorded_at"],
                name="cytology_rescreen_workload",
            ),
        ),
        migrations.AddConstraint(
            model_name="rescreenresult",
            constraint=models.UniqueConstraint(
                fields=("case", "number"), name="rescreenresult_number"
            ),
        ),
        migrations.AddConstraint(
            model_name="rescreendecision",
            constraint=models.UniqueConstraint(
                fields=("case", "number"), name="rescreendecision_number"
            ),
        ),
        migrations.RunSQL(
            GRANT + SLIDES + NEW_WORKLOAD + COMMON + STATE + QUEUE + REVIEW + TRIGGERS,
            REVERSE_GUARD + OLD_QUEUE + OLD_WORKLOAD + OLD_SLIDES + REVERSE,
        ),
    ]
