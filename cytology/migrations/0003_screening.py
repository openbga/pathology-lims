"""Append screenings and freeze the checked slides covered by each reading."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

# The roster query drives both the recording decision and release. A direct
# slide identifies a preparation. Many slides can contribute to one block.
# Rejected direct slides remain here because they can still owe a replacement.
CREATE = r"""
CREATE FUNCTION cytology_screen_preparations(subject bigint)
RETURNS TABLE (
    part_id bigint, slide_id bigint, block_id bigint, preparation_revision integer,
    part_revision integer, move_sequence integer, part_record_id bigint,
    part_rejected boolean, active boolean, has_source boolean, has_adequacy boolean,
    unchecked boolean, replacement_due boolean, checked bigint[],
    last_checked timestamptz, head_id bigint, covered boolean
) LANGUAGE sql STABLE AS $$
    WITH parts AS (
        SELECT p.id, p.revision, c.patient_id, j.part_id IS NOT NULL AS rejected,
            normalize(p.site_text, NFKC) ~ '\S' AS has_source,
            a.id AS details, coalesce(a.adequacy <> '', false) AS has_adequacy,
            coalesce((SELECT max(sequence) FROM cases_casecorrection
                      WHERE case_id = subject AND kind = 'move'), 0) AS last_move
        FROM cytology_workflow w JOIN cases_case c ON c.id = w.case_id
        JOIN cases_part p ON p.case_id = c.id
        LEFT JOIN requisitions_rejectedpart j ON j.part_id = p.id
        LEFT JOIN LATERAL (
            SELECT id, adequacy FROM cytology_partrecord
            WHERE part_id = p.id ORDER BY number DESC LIMIT 1
        ) a ON true
        WHERE w.case_id = subject
    ), material AS (
        SELECT s.id, s.part_id, s.block_id, s.revision, s.checked_at, s.rejected_at,
               s.rejected_at IS NULL AND s.checked_at IS NULL AS unchecked,
               s.rejected_at IS NOT NULL AND s.to_cut_again AND NOT EXISTS (
                   SELECT FROM histology_slide n WHERE n.replaces_id = s.id
               ) AS owed
        FROM parts p JOIN histology_slide s ON s.part_id = p.id
        -- An unstained slide is never reviewed. A requested replacement
        -- still counts as outstanding work on its block until it is recorded.
        WHERE s.kind <> 'unstained' OR s.to_cut_again
    ), items AS (
        SELECT s.part_id, s.id AS slide_id, NULL::bigint AS block_id,
            s.revision, s.rejected_at IS NULL AS retained,
            s.unchecked, s.owed,
            CASE WHEN s.checked_at IS NOT NULL AND s.rejected_at IS NULL
                THEN ARRAY[ARRAY[s.id, s.revision]] END AS checked,
            s.checked_at AS last_checked
        FROM material s WHERE s.block_id IS NULL
        UNION ALL
        SELECT b.part_id, NULL, b.id, b.revision, b.withdrawn_at IS NULL,
            coalesce(bool_or(s.unchecked), false), coalesce(bool_or(s.owed), false),
            array_agg(ARRAY[s.id, s.revision] ORDER BY s.id)
                FILTER (WHERE s.checked_at IS NOT NULL AND s.rejected_at IS NULL),
            max(s.checked_at) FILTER (WHERE s.rejected_at IS NULL)
        FROM parts p JOIN histology_block b ON b.part_id = p.id
        LEFT JOIN material s ON s.block_id = b.id GROUP BY b.id
    )
    SELECT i.part_id, i.slide_id, i.block_id, i.revision, p.revision, p.last_move, p.details,
           p.rejected, i.retained AND NOT p.rejected, p.has_source, p.has_adequacy,
           i.unchecked, i.owed, i.checked, i.last_checked, h.id,
           coalesce(
               i.retained AND NOT p.rejected AND p.has_source AND p.has_adequacy
               AND NOT i.unchecked AND NOT i.owed
               AND h.action <> 'void' AND h.preparation_revision = i.revision
               AND h.patient_id = p.patient_id AND h.move_sequence = p.last_move
               AND h.part_revision = p.revision AND h.part_record_id = p.details
               AND i.checked = (
                   SELECT array_agg(ARRAY[c.slide_id, c.revision] ORDER BY c.slide_id)
                   FROM cytology_screeningslide c WHERE c.screening_id = h.id
               ), false)
    FROM items i JOIN parts p ON p.id = i.part_id
    LEFT JOIN LATERAL (
        SELECT id, action, preparation_revision, patient_id, move_sequence,
               part_revision, part_record_id
        FROM cytology_screening
        WHERE slide_id = i.slide_id OR block_id = i.block_id
        ORDER BY number DESC LIMIT 1
    ) h ON true;
$$;

CREATE FUNCTION cytology_screen_started(subject bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT FROM cytology_screen_preparations(subject) WHERE active);
$$;
CREATE FUNCTION cytology_screen_pending(subject bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT FROM cytology_screen_preparations(subject) WHERE active AND NOT covered);
$$;

-- Physical completion must not wait for documentation or screening. Otherwise
-- further work could not be marked ready again until after it had left the bench.
CREATE FUNCTION cytology_screen_complete(subject bigint, screened boolean DEFAULT false)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce(bool_or(active)
        AND count(DISTINCT part_id) FILTER (WHERE active) = (
            SELECT count(*) FROM cases_part p WHERE p.case_id = subject
            AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
        )
        AND bool_and(part_rejected OR (block_id IS NOT NULL AND NOT active) OR NOT replacement_due)
        AND bool_and(NOT active OR (checked IS NOT NULL AND NOT unchecked
                                    AND (NOT screened OR covered))), false)
    FROM cytology_screen_preparations(subject);
$$;
CREATE FUNCTION cytology_screen_current(subject bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT cytology_screen_complete(subject, true);
$$;
CREATE FUNCTION cytology_screen_ready(subject bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT cytology_screen_current(subject) AND NOT EXISTS (
        SELECT FROM histology_sendback WHERE case_id = subject AND resolved_at IS NULL
    );
$$;
"""

CREATE += r"""
-- A screening and an open form identify the source by its part revision.
-- The case correction trigger still requires a correction naming site_text.
-- Even a second change in that transaction must advance the revision.
CREATE FUNCTION cytology_screen_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM cytology_workflow WHERE case_id = OLD.case_id) THEN
        RAISE EXCEPTION 'Keep the part revision in order and advance it when the source changes.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_screen_source BEFORE UPDATE OF site_text, revision ON cases_part
    FOR EACH ROW WHEN (NEW.revision < OLD.revision OR
        (NEW.revision = OLD.revision AND NEW.site_text IS DISTINCT FROM OLD.site_text))
    EXECUTE FUNCTION cytology_screen_source();

-- A cell block can be withdrawn, but its recorded contents stay with it.
CREATE FUNCTION cytology_screen_material() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (
        SELECT FROM cases_part p JOIN cytology_workflow w ON w.case_id = p.case_id
        WHERE p.id = OLD.part_id
    ) THEN
        IF TG_TABLE_NAME = 'histology_slide' THEN
            RAISE EXCEPTION 'A slide revision cannot decrease, even after rejection.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RAISE EXCEPTION 'Keep the cell block contents as recorded and its revisions in order.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_screen_block BEFORE UPDATE OF content_note, revision ON histology_block
    FOR EACH ROW WHEN (NEW.content_note IS DISTINCT FROM OLD.content_note OR NEW.revision < OLD.revision)
    EXECUTE FUNCTION cytology_screen_material();

-- Preserve the existing closed-case refusal before checking the revision
-- of any direct or block slide, including slides excluded from coverage.
CREATE TRIGGER cytology_screen_slide_revision AFTER UPDATE OF revision ON histology_slide
    FOR EACH ROW WHEN (NEW.revision < OLD.revision)
    EXECUTE FUNCTION cytology_screen_material();

CREATE TRIGGER cytology_screen_kept BEFORE UPDATE OR DELETE ON cytology_screening
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER cytology_screen_slides_kept BEFORE UPDATE OR DELETE ON cytology_screeningslide
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION cytology_screen_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    item record;
    prior cytology_screening;
    details_time timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    -- The recording key's deferred FK check must not wait on a move
    -- which is itself waiting for this writer's case lock.
    PERFORM FROM patients_patient WHERE id = NEW.patient_id FOR KEY SHARE;
    PERFORM further_work_case(NEW.case_id, NEW.part_id, NEW.patient_id, false);
    IF NOT EXISTS (
        SELECT FROM cases_case WHERE id = NEW.case_id AND revision = NEW.case_revision
    ) OR NOT reports_call_staff(NEW.recorded_by_id, NEW.recorder, ARRAY['cytotechnologist','admin']) THEN
        RAISE EXCEPTION 'Review the open case and the screening account.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM FROM cases_part WHERE id = NEW.part_id AND case_id = NEW.case_id FOR UPDATE;
    PERFORM FROM histology_block WHERE id = NEW.block_id AND part_id = NEW.part_id FOR UPDATE;
    PERFORM FROM histology_slide WHERE part_id = NEW.part_id
        AND (id = NEW.slide_id OR block_id = NEW.block_id) ORDER BY id FOR UPDATE;
    SELECT * INTO item FROM cytology_screen_preparations(NEW.case_id) p
        WHERE p.part_id = NEW.part_id AND p.slide_id IS NOT DISTINCT FROM NEW.slide_id
          AND p.block_id IS NOT DISTINCT FROM NEW.block_id;
    IF NOT FOUND OR NOT item.active OR NOT item.has_source OR NOT item.has_adequacy
       OR item.unchecked OR item.replacement_due OR item.checked IS NULL
       OR (NEW.part_revision, NEW.move_sequence, NEW.part_record_id, NEW.preparation_revision)
          IS DISTINCT FROM
          (item.part_revision, item.move_sequence, item.part_record_id, item.preparation_revision) THEN
        RAISE EXCEPTION 'Review the part and all of the checked slides of this preparation.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF EXISTS (
        SELECT FROM referrals_outstanding o
        WHERE (o.kind = 'block' AND o.item_id = NEW.block_id)
           OR (o.kind = 'slide' AND EXISTS (
               SELECT FROM generate_subscripts(item.checked, 1) i WHERE o.item_id = item.checked[i][1]
           ))
    ) THEN
        RAISE EXCEPTION 'Record the return of material out on a send-out first.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT * INTO prior FROM cytology_screening WHERE id = item.head_id;
    IF NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
       OR NEW.id = prior.id
       OR (prior.id IS NOT NULL AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (NEW.notes <> '' AND normalize(NEW.notes, NFKC) !~ '\S')
       OR (NEW.action = 'screen' AND item.covered AND NEW.recorded_by_id = prior.recorded_by_id)
       OR (NEW.action <> 'screen' AND (NOT item.covered OR NEW.recorded_by_id <> prior.recorded_by_id))
       OR (NEW.action = 'correct' AND NEW.notes = prior.notes)
       OR (NEW.action = 'void' AND NEW.notes <> '') THEN
        RAISE EXCEPTION 'Review the latest screening, its author and the reason for this change.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT recorded_at INTO details_time FROM cytology_partrecord WHERE id = item.part_record_id;
    IF NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < greatest(prior.recorded_at, details_time, item.last_checked,
           (SELECT max(recorded_at) FROM cases_casecorrection WHERE case_id = NEW.case_id)) THEN
        RAISE EXCEPTION 'Record the screening after the work it covers.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_screen_time';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_screen_valid BEFORE INSERT ON cytology_screening
    FOR EACH ROW EXECUTE FUNCTION cytology_screen_valid();

-- Capture the complete roster automatically. A caller can neither supply a
-- partial list nor append slides to a previous screening. A void records no
-- new examination and its predecessor retains the reviewed roster.
CREATE FUNCTION cytology_screen_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO cytology_screeningslide (screening_id, slide_id, revision)
        SELECT NEW.id, s.id, s.revision FROM histology_slide s
        WHERE (s.id = NEW.slide_id OR s.block_id = NEW.block_id)
          AND s.kind <> 'unstained' AND s.rejected_at IS NULL AND s.checked_at IS NOT NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'The screening must have a checked slide.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER cytology_screen_capture AFTER INSERT ON cytology_screening
    FOR EACH ROW WHEN (NEW.action <> 'void') EXECUTE FUNCTION cytology_screen_capture();
CREATE FUNCTION cytology_screen_only_at_capture() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'Only a new screening can record its slides.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_screen_only_at_capture BEFORE INSERT ON cytology_screeningslide
    FOR EACH ROW EXECUTE FUNCTION cytology_screen_only_at_capture();

CREATE FUNCTION cytology_screen_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent e
        WHERE e.object_type = 'cytology.screening' AND e.object_id = NEW.id::text
          AND e.actor_id = NEW.recorded_by_id AND e.xmin = NEW.xmin AND e.reason = ''
          AND e.action = CASE NEW.action WHEN 'screen' THEN 'cytology.screened'
                         WHEN 'correct' THEN 'cytology.screening_corrected'
                         ELSE 'cytology.screening_voided' END
          AND e.before = '{}'::jsonb
          AND e.after = jsonb_build_object(
              'case', NEW.case_id, 'part', NEW.part_id, 'part_record', NEW.part_record_id,
              'slide', NEW.slide_id, 'block', NEW.block_id, 'number', NEW.number, 'previous', NEW.previous_id)
    ) THEN
        RAISE EXCEPTION 'Keep the screening and its attributed audit event together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER cytology_screen_audited AFTER INSERT ON cytology_screening
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION cytology_screen_audited();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_screening, cytology_screeningslide IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_screening) OR EXISTS (SELECT FROM cytology_screeningslide)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'cytology.screening')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type = 'cytology.screening') THEN
        RAISE EXCEPTION 'Screening history must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER cytology_screen_audited ON cytology_screening;
DROP FUNCTION cytology_screen_audited();
DROP TRIGGER cytology_screen_only_at_capture ON cytology_screeningslide;
DROP FUNCTION cytology_screen_only_at_capture();
DROP TRIGGER cytology_screen_capture ON cytology_screening;
DROP FUNCTION cytology_screen_capture();
DROP TRIGGER cytology_screen_valid ON cytology_screening;
DROP FUNCTION cytology_screen_valid();
DROP TRIGGER cytology_screen_slides_kept ON cytology_screeningslide;
DROP TRIGGER cytology_screen_kept ON cytology_screening;
DROP TRIGGER cytology_screen_slide_revision ON histology_slide;
DROP TRIGGER cytology_screen_block ON histology_block;
DROP FUNCTION cytology_screen_material();
DROP TRIGGER cytology_screen_source ON cases_part;
DROP FUNCTION cytology_screen_source();
DROP FUNCTION cytology_screen_ready(bigint);
DROP FUNCTION cytology_screen_current(bigint);
DROP FUNCTION cytology_screen_complete(bigint, boolean);
DROP FUNCTION cytology_screen_pending(bigint);
DROP FUNCTION cytology_screen_started(bigint);
DROP FUNCTION cytology_screen_preparations(bigint);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cytology", "0002_part_records"),
        ("histology", "0008_cytology_preparations"),
        ("referrals", "0002_dispatch"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Screening",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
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
                ("case_revision", models.PositiveIntegerField()),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                ("move_sequence", models.PositiveIntegerField()),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
                    ),
                ),
                ("part_revision", models.PositiveIntegerField()),
                (
                    "part_record",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.partrecord",
                    ),
                ),
                (
                    "slide",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.slide",
                    ),
                ),
                (
                    "block",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.block",
                    ),
                ),
                ("preparation_revision", models.PositiveIntegerField()),
                ("number", models.PositiveIntegerField()),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.screening",
                    ),
                ),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("screen", "Screened"),
                            ("correct", "Notes corrected"),
                            ("void", "Screening voided"),
                        ],
                        max_length=7,
                    ),
                ),
                (
                    "notes",
                    models.CharField(
                        blank=True,
                        help_text="Kept in screening history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                    ),
                ),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept in screening history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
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
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("block__isnull", False), ("slide", None)),
                            models.Q(("block", None), ("slide__isnull", False)),
                            _connector="OR",
                        ),
                        name="cytology_screen_one_preparation",
                    ),
                    models.UniqueConstraint(
                        fields=("slide", "number"), name="cytology_screen_slide_once"
                    ),
                    models.UniqueConstraint(
                        fields=("block", "number"), name="cytology_screen_block_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("action", "screen"),
                                ("number", 1),
                                ("previous", None),
                                ("reason", ""),
                            ),
                            models.Q(
                                ("action__in", ["screen", "correct", "void"]),
                                ("number__gt", 1),
                                ("previous__isnull", False),
                                ("reason__regex", "\\S"),
                            ),
                            _connector="OR",
                        ),
                        name="cytology_screen_sequence",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ScreeningSlide",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "screening",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="slides",
                        to="cytology.screening",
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
                ("revision", models.PositiveIntegerField()),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("screening", "slide"), name="cytology_screen_roster_once"
                    )
                ],
            },
        ),
        migrations.RunSQL(CREATE, DROP),
    ]
