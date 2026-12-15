"""Keep attributed primary screenings, their exact rosters and release eligibility."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

# Lists, detail, writes and original issue use this same reading. Only an
# actual hold affects coverage. A dispatch suspends work until return, and
# each dispatch or return step changes an open form or preview.
PROJECTION = r"""
CREATE FUNCTION cytology_primary_state(subject bigint)
RETURNS TABLE (
    head_id bigint, recorded_by_id bigint, recorded_at timestamptz,
    covered boolean, blockers text[], route text, authority_id bigint,
    effective_interpretation_id bigint, history_id bigint, move_sequence integer,
    merge_sequence bigint, hold_sequence bigint, material_sequence bigint,
    dispatch_sequence bigint, return_sequence bigint, part_ids bigint[], checked bigint[]
) LANGUAGE sql STABLE AS $$
    WITH accession AS (
        SELECT c.patient_id, h.id AS history, h.preparations,
            coalesce((SELECT max(sequence) FROM cases_casecorrection
                      WHERE case_id = subject AND kind = 'move'), 0) AS moved,
            (SELECT count(*) FROM patients_patientmerge WHERE kept_id = c.patient_id) AS merged
        FROM cytology_gynecologyworkflow w JOIN cases_case c ON c.id = w.case_id
        LEFT JOIN LATERAL (
            SELECT id, preparations FROM cytology_gynecologyhistory
            WHERE case_id = subject ORDER BY number DESC LIMIT 1
        ) h ON true
        WHERE w.case_id = subject
    ), parts AS (
        SELECT p.id, p.sequence, p.revision, normalize(p.site_text, NFKC) ~ '\S' AS has_source,
               a.preparations ->> p.id::text AS method
        FROM accession a CROSS JOIN cases_part p
        WHERE p.case_id = subject
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
    ), material AS (
        SELECT s.id, s.number, s.revision, p.id AS part, p.sequence, p.revision AS part_revision,
            s.rejected_at IS NULL AS active, s.checked_at IS NOT NULL AS checked,
            s.block_id IS NULL AND s.kind = p.method AS matching,
            s.to_cut_again AND NOT EXISTS (
                SELECT FROM histology_slide n WHERE n.replaces_id = s.id
            ) AS owed
        FROM parts p JOIN histology_slide s ON s.part_id = p.id
    ), roster AS (
        SELECT count(*) + coalesce(sum(revision), 0) AS work,
            count(DISTINCT part) FILTER (WHERE active AND matching) AS prepared,
            bool_or(active AND NOT matching) AS mismatched,
            bool_or(active AND NOT checked) AS unchecked, bool_or(owed) AS replacement,
            array_agg(ARRAY[part, part_revision, id, number, revision] ORDER BY sequence, number)
                FILTER (WHERE active AND checked AND matching) AS slides
        FROM material
    ), holds AS (
        SELECT count(*) + count(d.id) AS steps, bool_or(d.id IS NULL) AS held
        FROM requisitions_deficiency i LEFT JOIN requisitions_decision d ON d.deficiency_id = i.id
        WHERE i.case_id = subject AND i.holding
    ), facts AS MATERIALIZED (
        SELECT a.*, r.work, r.slides, h.steps, s.id AS head, s.recorded_by_id AS author,
            s.recorded_at AS screened, s.interpretation_id AS selected,
            catalog_gynecology_effective(s.interpretation_id) AS effective,
            (SELECT array_agg(id ORDER BY sequence) FROM parts) AS retained,
            array_remove(ARRAY[
                CASE WHEN NOT stain_runs_open_case(subject) THEN 'closed' END,
                CASE WHEN h.held THEN 'held' END,
                CASE WHEN NOT EXISTS (SELECT FROM parts) THEN 'no_parts' END,
                CASE WHEN EXISTS (SELECT FROM parts WHERE NOT has_source) THEN 'source' END,
                CASE WHEN EXISTS (SELECT FROM parts WHERE method IS NULL) THEN 'preparation' END,
                CASE WHEN r.mismatched OR r.prepared <> (SELECT count(*) FROM parts)
                    THEN 'slides' END,
                CASE WHEN r.unchecked THEN 'unchecked' END,
                CASE WHEN r.replacement THEN 'replacement' END,
                CASE WHEN EXISTS (
                    SELECT FROM referrals_outstanding o JOIN material m ON m.id = o.item_id
                    WHERE o.kind = 'slide' AND m.active
                ) THEN 'away' END
            ], NULL) AS blocked,
            s.action <> 'void' AND s.patient_id = a.patient_id AND s.move_sequence = a.moved
                AND s.merge_sequence = a.merged AND s.history_id = a.history
                AND s.hold_sequence = h.steps AND s.material_sequence = r.work
                AND r.slides = (
                    SELECT array_agg(ARRAY[l.part_id, l.part_revision, l.slide_id,
                                           l.number, l.revision] ORDER BY p.sequence, l.number)
                    FROM cytology_gynecologyscreenslide l JOIN cases_part p ON p.id = l.part_id
                    WHERE l.screening_id = s.id
                ) AND NOT EXISTS (
                    SELECT FROM jsonb_each_text(s.adequacies) item
                    WHERE catalog_gynecology_effective(item.value::bigint) IS NULL
                ) AS matches
        FROM accession a CROSS JOIN roster r CROSS JOIN holds h
        LEFT JOIN LATERAL (
            SELECT * FROM cytology_gynecologyscreen WHERE case_id = subject
            ORDER BY number DESC LIMIT 1
        ) s ON true
    ), assessed AS (
        SELECT f.*, coalesce(f.matches AND f.effective IS NOT NULL
                             AND cardinality(f.blocked) = 0, false) AS covered
        FROM facts f
    )
    SELECT f.head, f.author, f.screened, f.covered, f.blocked,
        CASE WHEN NOT f.covered THEN NULL
             WHEN selected.is_negative AND selected.allow_release
              AND effective.is_negative AND effective.allow_release AND authority.granted
              AND roles.direct AND (roles.logger OR NOT EXISTS (
                  SELECT FROM reports_printable_calls(subject)
              )) THEN 'direct'
             ELSE 'confirmation' END,
        authority.id, f.effective, f.history, f.moved, f.merged, f.steps, f.work,
        (SELECT count(*) FROM referrals_dispatchrevision r JOIN referrals_dispatch d
            ON d.id = r.dispatch_id WHERE d.case_id = subject),
        (SELECT count(*) FROM referrals_returnattempt t JOIN referrals_dispatchline l
            ON l.id = t.line_id JOIN referrals_dispatch d ON d.id = l.dispatch_id
            WHERE d.case_id = subject),
        f.retained, f.slides
    FROM assessed f
    LEFT JOIN catalog_gynecologychoicerevision selected ON selected.id = f.selected
    LEFT JOIN catalog_gynecologychoicerevision effective ON effective.id = f.effective
    LEFT JOIN LATERAL (
        SELECT id, granted FROM catalog_gynecologyauthority
        WHERE user_id = f.author ORDER BY sequence DESC LIMIT 1
    ) authority ON true
    -- Match reports.call_selectors.can_log without reading any conversation.
    LEFT JOIN LATERAL (
        SELECT bool_or(g.name = 'cytotechnologist') AS direct,
            bool_or(g.name IN ('pathologist', 'client_services', 'supervisor', 'admin')) AS logger
        FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = f.author AND u.is_active AND u.client_id IS NULL
    ) roles ON true;
$$;

CREATE FUNCTION cytology_primary_queue(subject bigint, requested text, author bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT CASE requested WHEN 'gynecology' THEN NOT covered
                          WHEN 'confirmation' THEN route = 'confirmation'
                          WHEN 'direct' THEN route = 'direct' AND recorded_by_id = author
                          ELSE false END
    FROM cytology_primary_state(subject);
$$;
"""

RULES = r"""
-- Every relevant source change must advance the part revision, even a
-- second edit within the transaction which recorded a correction.
CREATE FUNCTION cytology_primary_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM cytology_gynecologyworkflow WHERE case_id = OLD.case_id) THEN
        RAISE EXCEPTION 'Advance the part revision when the source changes.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_primary_source BEFORE UPDATE OF site_text, revision ON cases_part
    FOR EACH ROW WHEN (NEW.revision < OLD.revision OR
        (NEW.revision = OLD.revision AND NEW.site_text IS DISTINCT FROM OLD.site_text))
    EXECUTE FUNCTION cytology_primary_source();

CREATE TRIGGER cytology_primary_kept BEFORE UPDATE OR DELETE ON cytology_gynecologyscreen
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER cytology_primary_slides_kept BEFORE UPDATE OR DELETE ON cytology_gynecologyscreenslide
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION cytology_primary_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    live record;
    prior cytology_gynecologyscreen;
    selections bigint[];
    selected_time timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    IF NOT catalog_gynecology_member(NEW.recorded_by_id, ARRAY['cytotechnologist', 'admin'])
       OR jsonb_typeof(NEW.adequacies) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'Check the screener and the selected descriptions.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- Match the canonical integer tokens, rejecting strings and decimal
    -- equivalents as well as unknown revisions and choices of the wrong kind.
    SELECT array_agg(DISTINCT r.id) INTO selections
    FROM jsonb_each(NEW.adequacies) x
    JOIN catalog_gynecologychoicerevision r ON r.id::text = x.value::text
    WHERE r.kind = 'adequacy';
    IF NEW.action <> 'void' THEN
        selections := array_append(selections, NEW.interpretation_id);
    END IF;
    PERFORM FROM catalog_gynecologychoice c JOIN catalog_gynecologychoicerevision r
        ON r.choice_id = c.id WHERE r.id = ANY(selections) ORDER BY c.id FOR SHARE OF c;
    PERFORM FROM patients_patient WHERE id = NEW.patient_id FOR SHARE;
    PERFORM FROM cases_case WHERE id = NEW.case_id AND revision = NEW.case_revision
        AND patient_id = NEW.patient_id FOR UPDATE;
    IF NOT FOUND OR NOT reports_call_staff(
        NEW.recorded_by_id, NEW.recorder, ARRAY['cytotechnologist', 'admin']
    ) THEN
        RAISE EXCEPTION 'Review the open case and the screening account.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM FROM cases_part WHERE case_id = NEW.case_id ORDER BY sequence FOR UPDATE;
    PERFORM FROM histology_slide s JOIN cases_part p ON p.id = s.part_id
        WHERE p.case_id = NEW.case_id ORDER BY s.id FOR UPDATE OF s;
    SELECT * INTO live FROM cytology_primary_state(NEW.case_id);
    IF NOT FOUND OR cardinality(live.blockers) <> 0
       OR (NEW.history_id, NEW.move_sequence, NEW.merge_sequence,
           NEW.hold_sequence, NEW.material_sequence) IS DISTINCT FROM
          (live.history_id, live.move_sequence, live.merge_sequence,
           live.hold_sequence, live.material_sequence) THEN
        RAISE EXCEPTION 'Review the history and the checked slides of every remaining part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT * INTO prior FROM cytology_gynecologyscreen WHERE id = live.head_id FOR SHARE;
    IF NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
       OR (prior.id IS NOT NULL AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (NEW.action = 'screen' AND live.covered AND NEW.recorded_by_id = prior.recorded_by_id)
       OR (NEW.action <> 'screen' AND (NOT live.covered OR NEW.recorded_by_id <> prior.recorded_by_id))
       OR (NEW.action = 'correct' AND NEW.interpretation_id = live.effective_interpretation_id
           AND NEW.interpretation_id <> prior.interpretation_id) THEN
        RAISE EXCEPTION 'Review the latest screening, its author and the reason for the change.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    IF NEW.action = 'void' THEN
        IF NEW.interpretation_id IS NOT NULL OR NEW.adequacies <> '{}'::jsonb THEN
            RAISE EXCEPTION 'A void records only the reason.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        -- Correcting only an adequacy preserves the selected interpretation,
        -- including its original release restriction. The effective revision
        -- of the same parent still governs compatibility and chronology.
        IF NEW.action = 'correct' AND NEW.interpretation_id = prior.interpretation_id THEN
            IF NEW.adequacies = (
                SELECT jsonb_object_agg(x.key, catalog_gynecology_effective(x.value::bigint))
                FROM jsonb_each_text(prior.adequacies) x
            ) THEN
                RAISE EXCEPTION 'Change a selection before saving a correction.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
            selections := array_replace(selections, prior.interpretation_id,
                                        live.effective_interpretation_id);
        END IF;
        IF NOT EXISTS (SELECT FROM catalog_gynecologychoicerevision
                       WHERE id = NEW.interpretation_id AND kind = 'interpretation')
           OR EXISTS (SELECT FROM unnest(selections) id
                      WHERE catalog_gynecology_effective(id) IS DISTINCT FROM id)
           OR (SELECT count(*) FROM jsonb_each(NEW.adequacies)) <> cardinality(live.part_ids)
           OR EXISTS (
               SELECT FROM unnest(live.part_ids) part
               WHERE NOT EXISTS (
                   SELECT FROM catalog_gynecologychoicerevision r
                   WHERE r.id = ANY(selections) AND r.kind = 'adequacy'
                     AND r.id::text = (NEW.adequacies -> part::text)::text
               )
           ) THEN
            RAISE EXCEPTION 'Choose a current interpretation and one description for each part.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        SELECT max(created_at) INTO selected_time
        FROM catalog_gynecologychoicerevision WHERE id = ANY(selections);
    END IF;

    IF NEW.recorded_at IS DISTINCT FROM statement_timestamp()
       OR NEW.recorded_at < greatest(prior.recorded_at, selected_time,
           reports_cytology_recorded_at(NEW.case_id),
           (SELECT recorded_at FROM cytology_gynecologyhistory WHERE id = NEW.history_id),
           (SELECT max(recorded_at) FROM patients_patientmerge WHERE kept_id = NEW.patient_id)) THEN
        RAISE EXCEPTION 'Record the screening after the work it covers.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_primary_time';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_primary_valid BEFORE INSERT ON cytology_gynecologyscreen
    FOR EACH ROW EXECUTE FUNCTION cytology_primary_valid();

-- Capture every contributing row under the same case and slide locks. Verify
-- the result too, including when another write occurred in this statement.
CREATE FUNCTION cytology_primary_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO cytology_gynecologyscreenslide
        (screening_id, part_id, part_revision, slide_id, number, revision)
    SELECT NEW.id, p.id, p.revision, s.id, s.number, s.revision
    FROM cases_part p JOIN histology_slide s ON s.part_id = p.id
    WHERE p.case_id = NEW.case_id AND s.checked_at IS NOT NULL AND s.rejected_at IS NULL
        AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
    ORDER BY p.sequence, s.number;
    IF NOT EXISTS (
        SELECT FROM cytology_primary_state(NEW.case_id) WHERE head_id = NEW.id AND covered
    ) THEN
        RAISE EXCEPTION 'The screening must cover all remaining parts and their checked slides.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_primary_valid';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER cytology_primary_capture AFTER INSERT ON cytology_gynecologyscreen
    FOR EACH ROW WHEN (NEW.action <> 'void') EXECUTE FUNCTION cytology_primary_capture();
CREATE TRIGGER cytology_primary_only_at_capture BEFORE INSERT ON cytology_gynecologyscreenslide
    FOR EACH ROW EXECUTE FUNCTION cytology_screen_only_at_capture();

CREATE FUNCTION cytology_primary_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent e
        WHERE e.object_type = 'cytology.gynecologyscreen' AND e.object_id = NEW.id::text
          AND e.xmin = NEW.xmin AND e.actor_id = NEW.recorded_by_id AND e.reason = NEW.reason
          AND e.action = CASE NEW.action WHEN 'screen' THEN 'cytology.primary_screened'
                         WHEN 'correct' THEN 'cytology.primary_corrected'
                         ELSE 'cytology.primary_voided' END
          AND e.before = '{}'::jsonb AND e.after::text = jsonb_build_object(
              'case', NEW.case_id, 'number', NEW.number, 'previous', NEW.previous_id
          )::text
    ) THEN
        RAISE EXCEPTION 'Keep the primary screening and its attributed history together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER cytology_primary_audited AFTER INSERT ON cytology_gynecologyscreen
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION cytology_primary_audited();
"""

REVERSE = """
DROP TRIGGER cytology_primary_audited ON cytology_gynecologyscreen;
DROP FUNCTION cytology_primary_audited();
DROP TRIGGER cytology_primary_only_at_capture ON cytology_gynecologyscreenslide;
DROP TRIGGER cytology_primary_capture ON cytology_gynecologyscreen;
DROP FUNCTION cytology_primary_capture();
DROP TRIGGER cytology_primary_valid ON cytology_gynecologyscreen;
DROP FUNCTION cytology_primary_valid();
DROP TRIGGER cytology_primary_slides_kept ON cytology_gynecologyscreenslide;
DROP TRIGGER cytology_primary_kept ON cytology_gynecologyscreen;
DROP TRIGGER cytology_primary_source ON cases_part;
DROP FUNCTION cytology_primary_source();
DROP FUNCTION cytology_primary_queue(bigint, text, bigint);
DROP FUNCTION cytology_primary_state(bigint);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_gynecologyscreen, cytology_gynecologyscreenslide IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_gynecologyscreen)
       OR EXISTS (SELECT FROM cytology_gynecologyscreenslide)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'cytology.gynecologyscreen')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type = 'cytology.gynecologyscreen') THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0006 while primary screenings exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0007_supervise_cytology"),
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0007_gynecology_settings"),
        ("cytology", "0005_gynecology_history"),
        ("histology", "0009_gynecology_slides"),
        ("patients", "0003_patient_merges"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GynecologyScreen",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("move_sequence", models.PositiveIntegerField()),
                ("merge_sequence", models.PositiveBigIntegerField()),
                ("hold_sequence", models.PositiveBigIntegerField()),
                ("material_sequence", models.PositiveBigIntegerField()),
                ("number", models.PositiveIntegerField()),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("screen", "Screened"),
                            ("correct", "Screening corrected"),
                            ("void", "Screening voided"),
                        ],
                        max_length=7,
                    ),
                ),
                ("adequacies", models.JSONField()),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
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
                    "history",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyhistory",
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
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="GynecologyScreenSlide",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("part_revision", models.PositiveIntegerField()),
                ("number", models.PositiveSmallIntegerField()),
                ("revision", models.PositiveIntegerField()),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
                    ),
                ),
                (
                    "screening",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="slides",
                        to="cytology.gynecologyscreen",
                    ),
                ),
                (
                    "slide",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.slide",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="gynecologyscreen",
            constraint=models.UniqueConstraint(
                fields=("case", "number"), name="cytology_primary_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="gynecologyscreen",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("action", "screen"), ("number", 1), ("previous", None), ("reason", "")
                    ),
                    models.Q(
                        ("action__in", ["screen", "correct", "void"]),
                        ("number__gt", 1),
                        ("previous__isnull", False),
                        ("reason__regex", "\\S"),
                    ),
                    _connector="OR",
                ),
                name="cytology_primary_sequence",
            ),
        ),
        migrations.AddConstraint(
            model_name="gynecologyscreenslide",
            constraint=models.UniqueConstraint(
                fields=("screening", "slide"), name="cytology_primary_slide_once"
            ),
        ),
        migrations.RunSQL(PROJECTION + RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
