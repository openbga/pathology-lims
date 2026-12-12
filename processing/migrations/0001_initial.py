import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = """
CREATE TRIGGER processing_run_kept BEFORE UPDATE OR DELETE ON processing_run
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER processing_expected_kept BEFORE UPDATE OR DELETE ON processing_expected
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER processing_attempt_kept BEFORE UPDATE OR DELETE ON processing_attempt
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER processing_member_kept BEFORE UPDATE OR DELETE ON processing_member
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER processing_end_kept BEFORE UPDATE OR DELETE ON processing_end
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER processing_embedding_kept BEFORE UPDATE OR DELETE ON processing_embedding
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Material is permanent. A withdrawal closes it to new work, leaving earlier
-- memberships in place. A closed case still permits sealing an existing run.
CREATE FUNCTION processing_open_block(c bigint, b bigint, active_only boolean DEFAULT true)
RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT 1 FROM histology_block block
        JOIN cases_part p ON p.id = block.part_id
        JOIN cases_case cs ON cs.id = p.case_id
        WHERE cs.id = c AND block.id = b AND (NOT active_only OR block.withdrawn_at IS NULL)
          AND cs.cancelled_at IS NULL AND NOT EXISTS (
              SELECT 1 FROM reports_report r
              JOIN reports_reportversion v ON v.report_id = r.id
              WHERE r.case_id = c AND v.kind = 'original'
          )
    )
$$ LANGUAGE sql STABLE;

CREATE FUNCTION processing_check_embedding() RETURNS trigger AS $$
BEGIN
    IF NEW.embedded_at <> statement_timestamp()
       OR NOT processing_open_block(NEW.case_id, NEW.block_id) THEN
        RAISE EXCEPTION 'Embedding records an active block of this case at this time.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER processing_embedding_owner BEFORE INSERT ON processing_embedding
FOR EACH ROW EXECUTE FUNCTION processing_check_embedding();

-- Only the run creation transaction can fill the roster. It must leave it full.
CREATE FUNCTION processing_complete_list() RETURNS trigger AS $$
BEGIN
    IF NEW.started_at < transaction_timestamp() OR NEW.started_at > statement_timestamp()
       OR NEW.expected_count <> (SELECT count(*) FROM processing_expected WHERE run_id = NEW.id)
    THEN
        RAISE EXCEPTION 'Start a run with the whole reviewed cassette list.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER processing_list_complete AFTER INSERT ON processing_run
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION processing_complete_list();

-- The run is always the last lock. The service has already locked the selected
-- material. Never take a lock on a different case named by a wrong identifier.
CREATE FUNCTION processing_check_entry() RETURNS trigger AS $$
DECLARE
    list processing_run%ROWTYPE;
    wanted processing_expected%ROWTYPE;
    event stations_scan%ROWTYPE;
    selected bigint;
BEGIN
    IF TG_TABLE_NAME IN ('processing_expected', 'processing_end') THEN
        selected := NEW.run_id;
    ELSE
        SELECT * INTO wanted FROM processing_expected WHERE id = NEW.expected_id;
        selected := wanted.run_id;
    END IF;
    SELECT * INTO list FROM processing_run WHERE id = selected FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM processing_end WHERE run_id = selected) THEN
        RAISE EXCEPTION 'A processing entry requires a run that has not ended.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'processing_expected' THEN
        IF (SELECT count(*) FROM processing_expected WHERE run_id = selected) >= list.expected_count
           OR NOT processing_open_block(NEW.case_id, NEW.block_id)
           OR NOT EXISTS (
              SELECT 1 FROM histology_block b JOIN cases_part p ON p.id = b.part_id
              JOIN cases_case c ON c.id = p.case_id
              WHERE (c.id, p.id, b.id) = (NEW.case_id, NEW.part_id, NEW.block_id)
                AND (c.revision, p.revision, b.revision) =
                    (NEW.case_revision, NEW.part_revision, NEW.block_revision)
           ) THEN
            RAISE EXCEPTION 'A run keeps only its reviewed cassettes and their revisions.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF TG_TABLE_NAME = 'processing_attempt' THEN
        SELECT * INTO event FROM stations_scan WHERE id = NEW.scan_id;
        IF event.scanned_at < list.started_at OR event.scanned_at < transaction_timestamp()
           OR event.scanned_at > statement_timestamp()
        THEN
            RAISE EXCEPTION 'Processing scans must follow the start and use the current clock.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'processing_time_order';
        END IF;
        IF event.id IS NULL OR event.station <> 'processing'
           OR (event.case_id, event.source_kind, event.source_id)
              IS DISTINCT FROM (wanted.case_id, 'block'::varchar, wanted.block_id)
           OR NOT processing_open_block(wanted.case_id, wanted.block_id, event.outcome <> 'stale')
           OR (event.outcome = 'mismatch' AND event.scanned_kind = 'block'
               AND event.scanned_id = wanted.block_id)
           OR NOT EXISTS (SELECT 1 FROM custody_custodyevent WHERE scan_id = NEW.scan_id)
        THEN
            RAISE EXCEPTION 'This scan does not verify the selected processing row.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF TG_TABLE_NAME = 'processing_member' THEN
        IF NEW.attempt_id IS DISTINCT FROM (
            SELECT a.id FROM processing_attempt a JOIN stations_scan s ON s.id = a.scan_id
            WHERE a.expected_id = wanted.id AND s.outcome = 'matched'
            ORDER BY a.id LIMIT 1
        ) THEN
            RAISE EXCEPTION 'Only the first match counts for this processing row.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        IF NEW.ended_at <> statement_timestamp() OR NEW.ended_at < list.started_at
           OR EXISTS (
              SELECT 1 FROM processing_expected e
              JOIN processing_attempt a ON a.expected_id = e.id
              JOIN stations_scan s ON s.id = a.scan_id
              WHERE e.run_id = selected AND s.scanned_at > NEW.ended_at
           ) THEN
            RAISE EXCEPTION 'The end of a run follows its start and all scans.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'processing_time_order';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER processing_expected_check BEFORE INSERT ON processing_expected
FOR EACH ROW EXECUTE FUNCTION processing_check_entry();
CREATE TRIGGER processing_attempt_check BEFORE INSERT ON processing_attempt
FOR EACH ROW EXECUTE FUNCTION processing_check_entry();
CREATE TRIGGER processing_member_check BEFORE INSERT ON processing_member
FOR EACH ROW EXECUTE FUNCTION processing_check_entry();
CREATE TRIGGER processing_end_check BEFORE INSERT ON processing_end
FOR EACH ROW EXECUTE FUNCTION processing_check_entry();

-- Ordinary station scans are never run evidence. A Processing scan requires
-- exactly one attempt, with a count for the first match, before it can commit.
CREATE FUNCTION processing_linked_scan() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM processing_attempt a
        LEFT JOIN processing_member m ON m.expected_id = a.expected_id
        WHERE a.scan_id = NEW.id AND (NEW.outcome <> 'matched' OR m.attempt_id <= a.id)
    ) THEN
        RAISE EXCEPTION 'A processing scan belongs to its run and counts a match once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER processing_scan_link AFTER INSERT ON stations_scan
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.station = 'processing')
EXECUTE FUNCTION processing_linked_scan();
"""

REVERSE = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying processing.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE stations_scan, processing_run, processing_expected, processing_attempt,
        processing_member, processing_end, processing_embedding IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM processing_run) OR EXISTS (SELECT 1 FROM processing_embedding)
       OR EXISTS (SELECT 1 FROM stations_scan WHERE station = 'processing')
       OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type LIKE 'processing.%')
    THEN
        RAISE EXCEPTION 'Processing and embedding history must be retained.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER processing_scan_link ON stations_scan;
DROP FUNCTION processing_linked_scan();
DROP TRIGGER processing_end_check ON processing_end;
DROP TRIGGER processing_member_check ON processing_member;
DROP TRIGGER processing_attempt_check ON processing_attempt;
DROP TRIGGER processing_expected_check ON processing_expected;
DROP FUNCTION processing_check_entry();
DROP TRIGGER processing_list_complete ON processing_run;
DROP FUNCTION processing_complete_list();
DROP TRIGGER processing_embedding_owner ON processing_embedding;
DROP FUNCTION processing_check_embedding();
DROP FUNCTION processing_open_block(bigint, bigint, boolean);
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cases", "0003_corrections"),
        ("histology", "0007_slide_period_indexes"),
        ("stations", "0003_processing"),
        ("custody", "0001_initial"),
        ("reports", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Embedding",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "embedded_at",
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
                    "block",
                    models.OneToOneField(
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
            ],
            options={
                "default_permissions": (),
            },
        ),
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
                ("block_revision", models.PositiveIntegerField()),
                (
                    "block",
                    models.ForeignKey(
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
                        to="processing.expected",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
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
                        to="processing.attempt",
                    ),
                ),
                (
                    "expected",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="member",
                        to="processing.expected",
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
                ("processor", models.CharField(max_length=120)),
                ("program", models.CharField(max_length=120)),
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
            ],
            options={
                "ordering": ("-started_at", "-pk"),
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="expected",
            name="run",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="roster",
                to="processing.run",
            ),
        ),
        migrations.CreateModel(
            name="End",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "ended_at",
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
                    "run",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="end",
                        to="processing.run",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="run",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("expected_count__gt", 0),
                    ("processor__regex", "\\S"),
                    ("program__regex", "\\S"),
                ),
                name="processing_run_named_list",
            ),
        ),
        migrations.AddConstraint(
            model_name="expected",
            constraint=models.UniqueConstraint(
                fields=("run", "block"), name="processing_block_once"
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
