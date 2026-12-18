"""Add opt-in workload policy. Leave all prior screening and audit records intact."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

PROJECTION = """
-- Count what was recorded, including work on subsequently changed or closed cases.
-- Corrections retain a roster but do not represent another examination.
CREATE VIEW cytology_workload_slides AS
    SELECT 'non_gynecologic'::text AS route, c.screening_id, c.slide_id,
           s.recorded_by_id AS user_id, s.recorded_at, s.case_id
    FROM cytology_screening s JOIN cytology_screeningslide c ON c.screening_id = s.id
    WHERE s.action = 'screen'
    UNION ALL
    SELECT 'gynecologic', c.screening_id, c.slide_id, s.recorded_by_id, s.recorded_at, s.case_id
    FROM cytology_gynecologyscreen s JOIN cytology_gynecologyscreenslide c ON c.screening_id = s.id
    WHERE s.action = 'screen';

CREATE FUNCTION cytology_workload_state(person bigint, instant timestamptz)
RETURNS TABLE (
    slide_count bigint, maximum integer, review_months integer, zone text,
    personal_limit integer, assessed_on date, hours numeric, allowance integer
) LANGUAGE sql STABLE AS $$
    SELECT total.n, p.maximum, p.review_months::integer, p.zone::text,
           a."limit", a.assessed_on, d.hours,
           CASE WHEN a."limit" IS NOT NULL AND d.hours IS NOT NULL
                THEN floor(least(p.maximum, a."limit") * least(d.hours, 8) / 8)::integer END
    FROM (
        SELECT count(*) AS n FROM cytology_workload_slides
        WHERE user_id = person AND recorded_at > instant - interval '24 hours'
          AND recorded_at <= instant
    ) total
    LEFT JOIN (
        SELECT * FROM cytology_workloadpolicy WHERE recorded_at <= instant
        ORDER BY sequence DESC LIMIT 1
    ) p ON true
    LEFT JOIN (
        SELECT * FROM cytology_workloadlimit WHERE user_id = person AND recorded_at <= instant
        ORDER BY sequence DESC LIMIT 1
    ) a ON p.id IS NOT NULL
    LEFT JOIN LATERAL (
        SELECT hours FROM cytology_workloadday WHERE user_id = person
          AND day = reports_local_time(instant, p.zone)::date AND recorded_at <= instant
        ORDER BY sequence DESC LIMIT 1
    ) d ON true;
$$;
"""

LOCKS = """
-- The application takes the accounts.acting gates first. Repeat this order
-- for direct writes. A policy writer also excludes readers during first setup.
CREATE FUNCTION cytology_hold_workload(actor bigint, person bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    gate integer;
BEGIN
    PERFORM cases_require_read_committed();
    FOR gate IN SELECT DISTINCT mod(id, 2147483647)::integer
                FROM unnest(ARRAY[actor, person]) id WHERE id IS NOT NULL ORDER BY 1
    LOOP
        PERFORM pg_advisory_xact_lock_shared(19553, gate);
    END LOOP;
    IF person IS NULL THEN
        PERFORM pg_advisory_xact_lock(19626, 0);
    ELSE
        PERFORM pg_advisory_xact_lock_shared(19626, 0);
        PERFORM FROM accounts_user WHERE id = person FOR NO KEY UPDATE;
    END IF;
END;
$$;

-- A direct INSERT can have waited in this statement. Never let the earlier
-- statement clock sidestep a just committed policy, assessment, day or screen.
CREATE FUNCTION cytology_workload_clock(person bigint, instant timestamptz)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM cytology_workloadpolicy WHERE recorded_at > instant)
       OR EXISTS (SELECT FROM cytology_workloadlimit WHERE recorded_at > instant
                  AND (person IS NULL OR user_id = person))
       OR EXISTS (SELECT FROM cytology_workloadday WHERE recorded_at > instant
                  AND (person IS NULL OR user_id = person))
       OR EXISTS (SELECT FROM cytology_workload_slides WHERE recorded_at > instant
                  AND (person IS NULL OR user_id = person)) THEN
        RAISE EXCEPTION 'Record changes after the work and settings already on file.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_time';
    END IF;
END;
$$;
"""

SCREENING = """
-- Sort before both existing validation triggers so direct writers take
-- their locks in application order, before the choices, patient and case.
CREATE FUNCTION cytology_hold_screening() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cytology_hold_workload(NEW.recorded_by_id, NEW.recorded_by_id);
    PERFORM cytology_workload_clock(NEW.recorded_by_id, statement_timestamp());
    RETURN NEW;
END;
$$;
CREATE TRIGGER cytology_hold_screening BEFORE INSERT ON cytology_screening
    FOR EACH ROW WHEN (NEW.action = 'screen') EXECUTE FUNCTION cytology_hold_screening();
CREATE TRIGGER cytology_hold_screening BEFORE INSERT ON cytology_gynecologyscreen
    FOR EACH ROW WHEN (NEW.action = 'screen') EXECUTE FUNCTION cytology_hold_screening();

-- Sort after both capture triggers. In a batch the last check for each
-- person sees every captured slide, including other routes at the same instant.
CREATE FUNCTION cytology_workload_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_work record;
BEGIN
    SELECT * INTO current_work FROM cytology_workload_state(NEW.recorded_by_id, NEW.recorded_at);
    IF current_work.maximum IS NULL THEN
        RETURN NULL;
    ELSIF current_work.personal_limit IS NULL THEN
        RAISE EXCEPTION 'The screener needs an individual workload assessment.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_unassessed';
    ELSIF current_work.hours IS NULL THEN
        RAISE EXCEPTION 'Declare screening hours for this laboratory day.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_hours';
    ELSIF current_work.slide_count > current_work.allowance THEN
        RAISE EXCEPTION 'The screening would exceed the rolling workload limit.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_exceeded';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER cytology_workload_check AFTER INSERT ON cytology_screening
    FOR EACH ROW WHEN (NEW.action = 'screen') EXECUTE FUNCTION cytology_workload_check();
CREATE TRIGGER cytology_workload_check AFTER INSERT ON cytology_gynecologyscreen
    FOR EACH ROW WHEN (NEW.action = 'screen') EXECUTE FUNCTION cytology_workload_check();
"""


RECORDS = r"""
-- With no numeric typmod the guard can reject excess precision before it
-- would be rounded. Reversal drops this new table after checking it is empty.
ALTER TABLE cytology_workloadday ALTER COLUMN hours TYPE numeric;

-- Match cases.days.day_start, including aliases handled by reports_local_time.
CREATE FUNCTION cytology_workload_start(d date, zone_name text)
RETURNS timestamptz LANGUAGE plpgsql STABLE STRICT AS $$
DECLARE
    midnight timestamptz := d::timestamp AT TIME ZONE 'UTC';
    low timestamptz;
    high timestamptz;
    middle timestamptz;
BEGIN
    -- The adjacent UTC midnights cover both possible offsets, assuming
    -- offsets under 24 hours and at most one change in this 48-hour span.
    -- Try the earlier rule first. A rollback can briefly restore yesterday
    -- after the first midnight (America/St_Johns on 2008-11-02).
    high := midnight + ((d - 1)::timestamp
                        - reports_local_time(midnight - interval '24 hours', zone_name));
    IF reports_local_time(high, zone_name) = d::timestamp THEN
        RETURN high;
    END IF;
    low := midnight + ((d + 1)::timestamp
                       - reports_local_time(midnight + interval '24 hours', zone_name));
    IF reports_local_time(low, zone_name) = d::timestamp THEN
        RETURN low;
    END IF;

    -- Neither offset gives midnight. The two candidates bracket a gap,
    -- which can start before midnight or skip the entire date.
    WHILE high - low > interval '1 microsecond' LOOP
        middle := low + (high - low) / 2;
        IF reports_local_time(middle, zone_name)::date < d THEN
            low := middle;
        ELSE
            high := middle;
        END IF;
    END LOOP;
    RETURN high;
END;
$$;

-- The explicit supervision grant is independent of any signing authority.
CREATE FUNCTION cytology_workload_supervisor(person bigint) RETURNS boolean LANGUAGE sql AS $$
    SELECT catalog_gynecology_member(person, ARRAY[
        'admin','supervisor','pathologist','pathologists_assistant',
        'histotechnologist','cytotechnologist','client_services','billing'
    ]) AND EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts' AND p.codename = 'supervise_cytology'
          AND (EXISTS (
              SELECT FROM accounts_user_user_permissions a
              WHERE a.user_id = person AND a.permission_id = p.id AND NOT EXISTS (
                  SELECT FROM accounts_capabilityend e
                  WHERE e.user_id = person AND e.permission_id = p.id
                    AND e.ends_at <= transaction_timestamp()
              ) FOR KEY SHARE OF a
          ) OR EXISTS (
              SELECT FROM auth_group_permissions a JOIN accounts_user_groups m
                  ON a.group_id = m.group_id
              WHERE m.user_id = person AND a.permission_id = p.id
              FOR KEY SHARE OF a, m
          ))
    );
$$;

CREATE FUNCTION cytology_workload_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    person bigint;
    policy cytology_workloadpolicy;
    initial_zone text;
    prior record;
    today date;
    entered date;
    duration numeric;
BEGIN
    IF TG_TABLE_NAME <> 'cytology_workloadpolicy' THEN
        person := NEW.user_id;
    END IF;
    PERFORM cytology_hold_workload(NEW.recorded_by_id, person);
    PERFORM cytology_workload_clock(person, statement_timestamp());
    SELECT * INTO policy FROM cytology_workloadpolicy ORDER BY sequence DESC LIMIT 1;
    -- A declaration may precede setup. Serialize competing first entries
    -- until a single zone is on file, even for two different accounts.
    IF policy.id IS NULL THEN
        IF TG_TABLE_NAME = 'cytology_workloadday' AND NOT EXISTS (SELECT FROM cytology_workloadday) THEN
            PERFORM pg_advisory_xact_lock(19626, 1);
        END IF;
        SELECT zone INTO initial_zone FROM cytology_workloadday ORDER BY id LIMIT 1;
    END IF;
    IF NEW.zone = '' OR NEW.zone <> coalesce(policy.zone, initial_zone) THEN
        RAISE EXCEPTION 'Reconcile the laboratory time zone before recording workload.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_zone';
    END IF;
    today := reports_local_time(NEW.recorded_at, NEW.zone)::date;

    IF TG_TABLE_NAME = 'cytology_workloadpolicy' THEN
        prior := policy;
        IF NOT catalog_gynecology_member(NEW.recorded_by_id, ARRAY['admin'])
           OR NEW.maximum < 1 OR NEW.review_months < 1
           OR (NEW.maximum, NEW.review_months) = (policy.maximum, policy.review_months) THEN
            RAISE EXCEPTION 'An administrator must set positive workload values and change at least one.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        IF NOT catalog_gynecology_member(person, ARRAY['cytotechnologist','admin']) THEN
            RAISE EXCEPTION 'Choose an active screening account.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF TG_TABLE_NAME = 'cytology_workloadlimit' THEN
            entered := NEW.assessed_on;
        ELSE
            entered := NEW.day;
        END IF;
        IF entered < date '0001-01-01' OR entered > today THEN
            RAISE EXCEPTION 'Use a laboratory date through today.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        duration := extract(epoch FROM cytology_workload_start(entered + 1, NEW.zone)
                                     - cytology_workload_start(entered, NEW.zone));
        IF duration <= 0 THEN
            RAISE EXCEPTION 'Choose an existing laboratory date.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF TG_TABLE_NAME = 'cytology_workloadlimit' THEN
            SELECT * INTO prior FROM cytology_workloadlimit
                WHERE user_id = person ORDER BY sequence DESC LIMIT 1;
            IF NOT cytology_workload_supervisor(NEW.recorded_by_id)
               OR policy.id IS NULL OR NEW."limit" NOT BETWEEN 1 AND policy.maximum
               OR NEW.assessed_on < prior.assessed_on
               OR (NEW."limit", NEW.assessed_on) = (prior."limit", prior.assessed_on) THEN
                RAISE EXCEPTION 'Check the supervision grant, assessment date and laboratory maximum.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
        ELSE
            SELECT * INTO prior FROM cytology_workloadday
                WHERE user_id = person AND day = entered ORDER BY sequence DESC LIMIT 1;
            IF NEW.recorded_by_id <> person
               OR scale(NEW.hours) > 2 OR NEW.hours NOT BETWEEN 0 AND floor(duration / 36) / 100
               OR (NEW.note <> '' AND normalize(NEW.note, NFKC) !~ '\S')
               OR (prior.id IS NULL AND NEW.hours IS NULL AND NEW.note = '')
               OR (NEW.hours, NEW.note) IS NOT DISTINCT FROM (prior.hours, prior.note) THEN
                RAISE EXCEPTION 'Check the author, hours and note for this date.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
        END IF;
    END IF;

    IF NEW.previous_id IS DISTINCT FROM prior.id OR NEW.sequence <> coalesce(prior.sequence, 0) + 1
       OR NEW.recorded_at IS DISTINCT FROM statement_timestamp()
       OR ((prior.id IS NOT NULL OR NEW.reason <> '') AND normalize(NEW.reason, NFKC) !~ '\S') THEN
        RAISE EXCEPTION 'Keep the workload history in order with a reason for each change.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN invalid_parameter_value THEN
    RAISE EXCEPTION 'Use a known laboratory time zone.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_workload_zone';
END;
$$;

CREATE FUNCTION cytology_workload_audited() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    kind text := replace(TG_TABLE_NAME, 'cytology_', 'cytology.');
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent e
        WHERE e.id = NEW.audit_event_id AND e.xmin = NEW.xmin
          AND e.object_type = kind AND e.object_id = NEW.id::text AND e.action = kind
          AND e.actor_id = NEW.recorded_by_id
          AND e.occurred_at BETWEEN transaction_timestamp() AND NEW.recorded_at
          AND e.reason = '' AND e.before = '{}'::jsonb
          AND e.after::text = jsonb_build_object('sequence', NEW.sequence, 'previous', NEW.previous_id)::text
    ) THEN
        RAISE EXCEPTION 'Keep the workload revision and its attributed audit event together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
"""

TABLES = ("cytology_workloadpolicy", "cytology_workloadlimit", "cytology_workloadday")
for table in TABLES:
    RECORDS += f"""
CREATE TRIGGER cytology_workload_valid BEFORE INSERT ON {table}
    FOR EACH ROW EXECUTE FUNCTION cytology_workload_valid();
CREATE TRIGGER cytology_workload_audited AFTER INSERT ON {table}
    FOR EACH ROW EXECUTE FUNCTION cytology_workload_audited();
CREATE TRIGGER cytology_workload_kept BEFORE UPDATE OR DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_screening, cytology_gynecologyscreen,
        cytology_workloadpolicy, cytology_workloadlimit, cytology_workloadday IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_workloadpolicy)
       OR EXISTS (SELECT FROM cytology_workloadlimit)
       OR EXISTS (SELECT FROM cytology_workloadday)
       OR EXISTS (SELECT FROM core_auditevent WHERE starts_with(object_type, 'cytology.workload')
                  OR starts_with(action, 'cytology.workload')) THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0007 while workload history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

REVERSE = """
DROP TRIGGER cytology_workload_check ON cytology_screening;
DROP TRIGGER cytology_workload_check ON cytology_gynecologyscreen;
DROP FUNCTION cytology_workload_check();
DROP TRIGGER cytology_hold_screening ON cytology_screening;
DROP TRIGGER cytology_hold_screening ON cytology_gynecologyscreen;
DROP FUNCTION cytology_hold_screening();
"""
for table in TABLES:
    REVERSE += f"""
DROP TRIGGER cytology_workload_kept ON {table};
DROP TRIGGER cytology_workload_audited ON {table};
DROP TRIGGER cytology_workload_valid ON {table};
"""
REVERSE += """
DROP FUNCTION cytology_workload_audited();
DROP FUNCTION cytology_workload_valid();
DROP FUNCTION cytology_workload_supervisor(bigint);
DROP FUNCTION cytology_workload_start(date, text);
DROP FUNCTION cytology_workload_clock(bigint, timestamptz);
DROP FUNCTION cytology_hold_workload(bigint, bigint);
DROP FUNCTION cytology_workload_state(bigint, timestamptz);
DROP VIEW cytology_workload_slides;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0007_gynecology_settings"),
        ("core", "0014_lab_call_log_placement"),
        ("cytology", "0006_primary"),
        ("reports", "0021_gynecology_amendments"),
        ("histology", "0009_gynecology_slides"),
        ("patients", "0003_patient_merges"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkloadDay",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("zone", models.CharField(max_length=255)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                ("day", models.DateField()),
                (
                    "hours",
                    models.DecimalField(blank=True, decimal_places=2, max_digits=4, null=True),
                ),
                ("note", models.CharField(blank=True, max_length=1000)),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="WorkloadLimit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("zone", models.CharField(max_length=255)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                ("limit", models.PositiveIntegerField()),
                ("assessed_on", models.DateField()),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="WorkloadPolicy",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("zone", models.CharField(max_length=255)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                ("maximum", models.PositiveIntegerField()),
                ("review_months", models.PositiveSmallIntegerField()),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.AddIndex(
            model_name="gynecologyscreen",
            index=models.Index(
                condition=models.Q(("action", "screen")),
                fields=["recorded_by", "recorded_at"],
                name="cytology_primary_workload",
            ),
        ),
        migrations.AddIndex(
            model_name="screening",
            index=models.Index(
                condition=models.Q(("action", "screen")),
                fields=["recorded_by", "recorded_at"],
                name="cytology_screen_workload",
            ),
        ),
        migrations.AddField(
            model_name="workloadday",
            name="audit_event",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.auditevent"
            ),
        ),
        migrations.AddField(
            model_name="workloadday",
            name="previous",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="successor",
                to="cytology.workloadday",
            ),
        ),
        migrations.AddField(
            model_name="workloadday",
            name="recorded_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="workloadday",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="workloadlimit",
            name="audit_event",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.auditevent"
            ),
        ),
        migrations.AddField(
            model_name="workloadlimit",
            name="previous",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="successor",
                to="cytology.workloadlimit",
            ),
        ),
        migrations.AddField(
            model_name="workloadlimit",
            name="recorded_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="workloadlimit",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="workloadpolicy",
            name="audit_event",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.auditevent"
            ),
        ),
        migrations.AddField(
            model_name="workloadpolicy",
            name="previous",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="successor",
                to="cytology.workloadpolicy",
            ),
        ),
        migrations.AddField(
            model_name="workloadpolicy",
            name="recorded_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="workloadday",
            constraint=models.UniqueConstraint(
                fields=("user", "day", "sequence"), name="workload_day_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="workloadlimit",
            constraint=models.UniqueConstraint(
                fields=("user", "sequence"), name="workload_limit_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="workloadpolicy",
            constraint=models.UniqueConstraint(fields=("sequence",), name="workload_policy_once"),
        ),
        migrations.RunSQL(PROJECTION + LOCKS + RECORDS + SCREENING, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
