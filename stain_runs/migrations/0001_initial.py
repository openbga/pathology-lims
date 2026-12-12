import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER stain_runs_run_kept BEFORE UPDATE OR DELETE ON stain_runs_run
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER stain_runs_expected_kept BEFORE UPDATE OR DELETE ON stain_runs_expected
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER stain_runs_attempt_kept BEFORE UPDATE OR DELETE ON stain_runs_attempt
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER stain_runs_member_kept BEFORE UPDATE OR DELETE ON stain_runs_member
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER stain_runs_result_kept BEFORE UPDATE OR DELETE ON stain_runs_result
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- A row lock orders writers but does not advance a transaction snapshot. In
-- particular, repeats append memberships and results without changing the slide.
CREATE FUNCTION stain_runs_require_read_committed(rule text) RETURNS void AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Stain runs and slide checks require READ COMMITTED isolation.'
            USING ERRCODE = 'check_violation', CONSTRAINT = rule;
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION stain_runs_open_case(key bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT 1 FROM cases_case c WHERE c.id = key AND c.cancelled_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM reports_report r
              JOIN reports_reportversion v ON v.report_id = r.id
              WHERE r.case_id = key AND v.kind = 'original'
          )
    )
$$ LANGUAGE sql STABLE;

CREATE FUNCTION stain_runs_active_slide(key bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT 1 FROM histology_slide s
        JOIN cases_part p ON p.id = s.part_id
        LEFT JOIN histology_block b ON b.id = s.block_id
        WHERE s.id = key AND s.stain_revision_id IS NOT NULL
          AND s.checked_at IS NULL AND s.rejected_at IS NULL
          AND b.withdrawn_at IS NULL AND stain_runs_open_case(p.case_id)
    )
$$ LANGUAGE sql STABLE;

CREATE FUNCTION stain_runs_check_start() RETURNS trigger AS $$
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    IF NEW.started_at <> statement_timestamp() OR NOT EXISTS (
        SELECT 1 FROM catalog_stainrevision r
        WHERE r.id = NEW.stain_revision_id AND r.data_sha256 = NEW.checksum
          AND (r.data #>> '{stain,kind}' IN ('special', 'ihc', 'ish')
               OR (r.data #>> '{stain,needs_control}')::boolean)
          AND (NEW.fluorescent IS NOT NULL) =
              ((r.data #>> '{stain,needs_control}')::boolean AND r.data #>> '{stain,kind}' <> 'ihc')
    ) THEN
        RAISE EXCEPTION 'Start a run with its exact stain revision and declaration.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_start BEFORE INSERT ON stain_runs_run
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_start();

-- Only the transaction recording the run can populate the reviewed list.
CREATE FUNCTION stain_runs_complete_list() RETURNS trigger AS $$
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    IF NEW.expected_count <> (SELECT count(*) FROM stain_runs_expected WHERE run_id = NEW.id)
    THEN
        RAISE EXCEPTION 'Record the entire reviewed slide list with the run.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER stain_runs_list_complete AFTER INSERT ON stain_runs_run
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stain_runs_complete_list();

-- Case, block and slide locks precede the run lock. A mismatch never needs
-- a lock on the case belonging to the observed identifier.
CREATE FUNCTION stain_runs_check_entry() RETURNS trigger AS $$
DECLARE
    ledger stain_runs_run%ROWTYPE;
    wanted stain_runs_expected%ROWTYPE;
    event stations_scan%ROWTYPE;
    selected bigint;
    bound text;
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    IF TG_TABLE_NAME = 'stain_runs_expected' THEN
        selected := NEW.run_id;
    ELSE
        SELECT * INTO wanted FROM stain_runs_expected WHERE id = NEW.expected_id;
        selected := wanted.run_id;
        PERFORM id FROM histology_slide WHERE id = wanted.slide_id FOR UPDATE;
    END IF;
    SELECT * INTO ledger FROM stain_runs_run WHERE id = selected FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM stain_runs_result WHERE run_id = selected) THEN
        RAISE EXCEPTION 'This entry requires an open stain run.' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'stain_runs_expected' THEN
        IF (SELECT count(*) FROM stain_runs_expected WHERE run_id = selected) >= ledger.expected_count
           OR NOT stain_runs_active_slide(NEW.slide_id)
           OR NOT EXISTS (
              SELECT 1 FROM histology_slide s
              JOIN cases_part p ON p.id = s.part_id JOIN cases_case c ON c.id = p.case_id
              LEFT JOIN histology_block b ON b.id = s.block_id
              WHERE (c.id, p.id, s.id) = (NEW.case_id, NEW.part_id, NEW.slide_id)
                AND s.stain_revision_id = ledger.stain_revision_id
                AND s.block_id IS NOT DISTINCT FROM NEW.block_id
                AND (c.revision, p.revision, b.revision, s.revision) IS NOT DISTINCT FROM
                    (NEW.case_revision, NEW.part_revision, NEW.block_revision, NEW.slide_revision)
           ) OR EXISTS (
              SELECT 1 FROM stain_runs_member m JOIN stain_runs_expected e ON e.id = m.expected_id
              LEFT JOIN stain_runs_result r ON r.run_id = e.run_id
              WHERE m.slide_id = NEW.slide_id AND r.id IS NULL
           ) THEN
            RAISE EXCEPTION 'The reviewed slide, its source and all revisions must agree.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF TG_TABLE_NAME = 'stain_runs_attempt' THEN
        SELECT * INTO event FROM stations_scan WHERE id = NEW.scan_id;
        IF event.scanned_at < ledger.started_at OR event.scanned_at < transaction_timestamp()
           OR event.scanned_at > statement_timestamp() OR EXISTS (
               SELECT 1 FROM stain_runs_expected e
               JOIN stain_runs_attempt a ON a.expected_id = e.id JOIN stations_scan s ON s.id = a.scan_id
               WHERE e.run_id = selected AND s.scanned_at > event.scanned_at
           ) THEN
            RAISE EXCEPTION 'A run observation follows the start and uses the current clock.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'stain_runs_time_order';
        END IF;
        -- Same binding as stain_runs.evidence.station. A generic Staining check,
        -- even by this operator for the same slide, has a different digest.
        bound := concat_ws('|', 'stain_runs/1', selected, wanted.id,
                           replace(event.submission_id::text, '-', ''), NEW.review_digest);
        IF event.id IS NULL OR event.station <> 'staining'
           OR (event.case_id, event.source_kind, event.source_id)
              IS DISTINCT FROM (wanted.case_id, 'slide'::varchar, wanted.slide_id)
           OR NOT stain_runs_open_case(wanted.case_id)
           OR (event.outcome <> 'stale' AND (NOT stain_runs_active_slide(wanted.slide_id) OR EXISTS (
              SELECT 1 FROM stain_runs_expected e JOIN stain_runs_member m ON m.expected_id = e.id
              WHERE e.run_id = selected AND NOT stain_runs_active_slide(m.slide_id)
           )))
           OR (event.outcome = 'mismatch' AND event.scanned_kind = 'slide'
               AND event.scanned_id = wanted.slide_id)
           OR NEW.review_digest !~ '^[0-9a-f]{64}$'
           OR event.material <> encode(sha256(convert_to(bound, 'UTF8')), 'hex')
           OR NOT EXISTS (SELECT 1 FROM custody_custodyevent WHERE scan_id = NEW.scan_id)
        THEN
            RAISE EXCEPTION 'This observation does not belong to the selected stain run row.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        IF NEW.slide_id <> wanted.slide_id OR NOT stain_runs_active_slide(NEW.slide_id)
           OR NEW.attempt_id IS DISTINCT FROM (
                SELECT a.id FROM stain_runs_attempt a JOIN stations_scan s ON s.id = a.scan_id
                WHERE a.expected_id = wanted.id AND s.outcome = 'matched'
                ORDER BY a.id LIMIT 1
           ) OR EXISTS (
                SELECT 1 FROM stain_runs_member m JOIN stain_runs_expected e ON e.id = m.expected_id
                LEFT JOIN stain_runs_result r ON r.run_id = e.run_id
                WHERE m.slide_id = NEW.slide_id AND (m.id >= NEW.id OR r.id IS NULL)
           ) THEN
            RAISE EXCEPTION 'Count only the first match, in order, in one open run at a time.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_expected_check BEFORE INSERT ON stain_runs_expected
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_entry();
CREATE TRIGGER stain_runs_attempt_check BEFORE INSERT ON stain_runs_attempt
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_entry();
CREATE TRIGGER stain_runs_member_check BEFORE INSERT ON stain_runs_member
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_entry();

CREATE FUNCTION stain_runs_count_match() RETURNS trigger AS $$
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    IF EXISTS (SELECT 1 FROM stations_scan WHERE id = NEW.scan_id AND outcome = 'matched')
       AND NOT EXISTS (
          SELECT 1 FROM stain_runs_member WHERE expected_id = NEW.expected_id AND attempt_id <= NEW.id
       ) THEN
        RAISE EXCEPTION 'A match must count once before it commits.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER stain_runs_match_counted AFTER INSERT ON stain_runs_attempt
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION stain_runs_count_match();

CREATE FUNCTION stain_runs_check_result() RETURNS trigger AS $$
DECLARE
    ledger stain_runs_run%ROWTYPE;
    stain jsonb;
    counted integer;
    active boolean;
    recorded boolean;
    paired boolean;
    statuses text[];
    decision text;
BEGIN
    PERFORM stain_runs_require_read_committed(TG_NAME);
    SELECT * INTO ledger FROM stain_runs_run WHERE id = NEW.run_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Select an existing run.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.ended_at <> statement_timestamp() OR NEW.ended_at < ledger.started_at
       OR EXISTS (
          SELECT 1 FROM stain_runs_expected e
          JOIN stain_runs_attempt a ON a.expected_id = e.id JOIN stations_scan s ON s.id = a.scan_id
          WHERE e.run_id = NEW.run_id AND s.scanned_at > NEW.ended_at
       ) THEN
        RAISE EXCEPTION 'The end of a run follows its start and all observations.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stain_runs_time_order';
    END IF;
    SELECT count(*), bool_and(stain_runs_active_slide(s.id)), bool_and(s.stained_at IS NOT NULL)
        INTO counted, active, recorded
        FROM stain_runs_expected e JOIN stain_runs_member m ON m.expected_id = e.id
        JOIN histology_slide s ON s.id = m.slide_id WHERE e.run_id = NEW.run_id;
    IF NEW.outcome = 'abandoned' THEN
        IF (counted > 0 AND active) OR NEW.reason !~ '\S'
           OR (NEW.control_reference, NEW.reaction, NEW.positive, NEW.negative) <> ('', '', '', '')
        THEN
            RAISE EXCEPTION 'Only an empty or blocked run may be abandoned with a reason.'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF counted = 0 OR NOT active OR NOT recorded OR NEW.reason <> '' THEN
        RAISE EXCEPTION 'A completed run records all of its matched slides together.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT data -> 'stain' INTO stain FROM catalog_stainrevision WHERE id = ledger.stain_revision_id;
    IF NOT (stain ->> 'needs_control')::boolean THEN
        IF NEW.outcome <> 'not_required'
           OR (NEW.control_reference, NEW.reaction, NEW.positive, NEW.negative) <> ('', '', '', '')
        THEN
            RAISE EXCEPTION 'No control applies to this revision.' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    paired := stain ->> 'kind' = 'ihc' OR ledger.fluorescent IS TRUE;
    IF paired THEN
        statuses := ARRAY[NEW.positive, NEW.negative];
    ELSE
        statuses := ARRAY[NEW.reaction];
    END IF;
    decision := CASE
        WHEN 'unacceptable' = ANY(statuses) THEN 'unacceptable'
        WHEN 'missing' = ANY(statuses) THEN 'missing'
        ELSE 'acceptable'
    END;
    IF (paired AND NEW.reaction <> '') OR (NOT paired AND (NEW.positive, NEW.negative) <> ('', ''))
       OR NOT statuses <@ ARRAY['acceptable', 'unacceptable', 'missing']
       OR (NEW.control_reference !~ '\S' AND
           (NEW.control_reference <> '' OR NOT 'missing' = ALL(statuses)))
       OR NEW.outcome <> decision
    THEN
        RAISE EXCEPTION 'The control fields must agree with this run and its recorded statuses.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stain_runs_result_check BEFORE INSERT ON stain_runs_result
FOR EACH ROW EXECUTE FUNCTION stain_runs_check_result();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying stain runs requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE stain_runs_run, stain_runs_expected, stain_runs_attempt, stain_runs_member,
        stain_runs_result IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM stain_runs_run)
       OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type LIKE 'stain_runs.%')
       OR EXISTS (SELECT 1 FROM core_accessrecord WHERE object_type LIKE 'stain_runs.%')
    THEN
        RAISE EXCEPTION 'Stain run history must be retained.' USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
"""

DROP = """
DROP TRIGGER stain_runs_result_check ON stain_runs_result;
DROP FUNCTION stain_runs_check_result();
DROP TRIGGER stain_runs_match_counted ON stain_runs_attempt;
DROP FUNCTION stain_runs_count_match();
DROP TRIGGER stain_runs_member_check ON stain_runs_member;
DROP TRIGGER stain_runs_attempt_check ON stain_runs_attempt;
DROP TRIGGER stain_runs_expected_check ON stain_runs_expected;
DROP FUNCTION stain_runs_check_entry();
DROP TRIGGER stain_runs_list_complete ON stain_runs_run;
DROP FUNCTION stain_runs_complete_list();
DROP TRIGGER stain_runs_start ON stain_runs_run;
DROP FUNCTION stain_runs_check_start();
DROP FUNCTION stain_runs_active_slide(bigint);
DROP FUNCTION stain_runs_open_case(bigint);
DROP FUNCTION stain_runs_require_read_committed(text);
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cases", "0003_corrections"),
        ("catalog", "0005_stain_catalog_rules"),
        ("histology", "0007_slide_period_indexes"),
        ("custody", "0001_initial"),
        ("reports", "0001_initial"),
        ("stations", "0003_processing"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Expected",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("part_revision", models.PositiveIntegerField()),
                ("block_revision", models.PositiveIntegerField(null=True)),
                ("slide_revision", models.PositiveIntegerField()),
                (
                    "block",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.block",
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
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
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
        migrations.CreateModel(
            name="Attempt",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("review_digest", models.CharField(max_length=64)),
                (
                    "scan",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="stations.scan",
                    ),
                ),
                (
                    "expected",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="attempts",
                        to="stain_runs.expected",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="Run",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("stainer", models.CharField(max_length=120)),
                ("checksum", models.CharField(max_length=64)),
                ("fluorescent", models.BooleanField(null=True)),
                (
                    "started_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                ("expected_count", models.PositiveIntegerField()),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "stain_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.stainrevision",
                    ),
                ),
            ],
            options={
                "ordering": ("-started_at", "-pk"),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="Result",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "ended_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), db_index=True
                    ),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("acceptable", "Acceptable"),
                            ("unacceptable", "Unacceptable"),
                            ("missing", "Missing"),
                            ("not_required", "Not required"),
                            ("abandoned", "Abandoned"),
                        ],
                        max_length=12,
                    ),
                ),
                ("control_reference", models.CharField(blank=True, max_length=120)),
                (
                    "reaction",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("acceptable", "Acceptable"),
                            ("unacceptable", "Unacceptable"),
                            ("missing", "Missing"),
                        ],
                        max_length=12,
                    ),
                ),
                (
                    "positive",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("acceptable", "Acceptable"),
                            ("unacceptable", "Unacceptable"),
                            ("missing", "Missing"),
                        ],
                        max_length=12,
                    ),
                ),
                (
                    "negative",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("acceptable", "Acceptable"),
                            ("unacceptable", "Unacceptable"),
                            ("missing", "Missing"),
                        ],
                        max_length=12,
                    ),
                ),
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
                    "run",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="result",
                        to="stain_runs.run",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="expected",
            name="run",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="roster",
                to="stain_runs.run",
            ),
        ),
        migrations.CreateModel(
            name="Member",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "attempt",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="stain_runs.attempt",
                    ),
                ),
                (
                    "expected",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="member",
                        to="stain_runs.expected",
                    ),
                ),
                (
                    "slide",
                    models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="stain_visits",
                        to="histology.slide",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "indexes": [models.Index(fields=["slide", "-id"], name="stain_run_slide_history")],
            },
        ),
        migrations.AddConstraint(
            model_name="run",
            constraint=models.CheckConstraint(
                condition=models.Q(("expected_count__gt", 0), ("stainer__regex", "\\S")),
                name="stain_run_named_list",
            ),
        ),
        migrations.AddConstraint(
            model_name="expected",
            constraint=models.UniqueConstraint(
                fields=("run", "slide"), name="stain_run_slide_once"
            ),
        ),
        migrations.RunSQL(RULES, REVERSE_GUARD + DROP),
    ]
