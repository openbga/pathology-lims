"""Derive post-issue comparisons. Preserve release data and untouched signed versions."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

# The case locks at R1 freeze receipt and patient. Only issued revisions can change
# the interpretation or shared histology. Read keys only, never a signed document.
PROJECTION = r"""
CREATE VIEW cytology_correlation_sources AS
SELECT c.id AS case_id, c.patient_id, c.received_at, r.id AS report_id,
       coalesce(f.id, original.id) AS origin_id,
       coalesce(f.signed_at, original.signed_at) AS signed_at,
       coalesce(i.requires_correlation, false) AS flagged,
       CASE WHEN k.kind = 'surgical' THEN 'histology'
            WHEN i.is_negative THEN 'lookback' END AS kind
FROM cases_case c
JOIN catalog_casetype k ON k.id = c.case_type_id
JOIN reports_report r ON r.case_id = c.id
JOIN reports_reportversion original ON original.report_id = r.id AND original.sequence = 1
LEFT JOIN cytology_gynecologyworkflow w ON w.case_id = c.id
LEFT JOIN reports_gynecologyrelease g ON g.case_id = w.case_id
-- Only issued amendments can move a finding. Search the issued revision keys
-- once, including corrections targeting addenda. Newest is by issue sequence.
LEFT JOIN (
    SELECT DISTINCT ON (v.report_id) v.report_id, v.id, v.signed_at,
           (a.amendment_values ->> 'gynecology:interpretation')::bigint AS interpretation_id
    FROM reports_reportversion v
    JOIN reports_amendmentrevision a ON a.id = v.amendment_revision_id
    WHERE v.amendment_revision_id IS NOT NULL AND (
        a.amendment_values ? 'gynecology:interpretation' OR EXISTS (
            SELECT FROM jsonb_object_keys(a.amendment_values) key
            WHERE starts_with(key, 'diagnosis:') OR starts_with(key, 'comment:')
        )
    )
    ORDER BY v.report_id, v.sequence DESC
) f ON f.report_id = r.id
LEFT JOIN catalog_gynecologychoicerevision i
    ON i.id = coalesce(f.interpretation_id, g.effective_interpretation_id)
WHERE c.cancelled_at IS NULL
  AND (k.kind = 'surgical' OR (k.kind = 'gyn_cytology' AND g.case_id IS NOT NULL));

-- A patient's closed cases stay on their original records through any number of merges.
CREATE VIEW cytology_correlation_pairs AS
WITH RECURSIVE family AS (
    SELECT id, id AS survivor FROM patients_patient WHERE merged_into_id IS NULL
    UNION ALL
    SELECT p.id, f.survivor FROM patients_patient p JOIN family f ON f.id = p.merged_into_id
), signed AS (
    SELECT s.*, f.survivor FROM cytology_correlation_sources s
    JOIN family f ON f.id = s.patient_id
)
SELECT t.origin_id AS trigger_id, p.origin_id AS peer_id, p.kind,
       t.case_id AS trigger_case_id, p.case_id AS peer_case_id,
       -- Only an exact insert needs these keys. Keep them out of the shared CTE.
       (SELECT v.id FROM reports_reportversion v WHERE v.report_id = t.report_id
        AND v.kind IN ('original', 'amendment') ORDER BY v.sequence DESC LIMIT 1) AS trigger_source_id,
       (SELECT v.id FROM reports_reportversion v WHERE v.report_id = p.report_id
        AND v.kind IN ('original', 'amendment') ORDER BY v.sequence DESC LIMIT 1) AS peer_source_id,
       (SELECT v.id FROM reports_reportversion v WHERE v.report_id = t.report_id
        ORDER BY v.sequence DESC LIMIT 1) AS trigger_latest_id,
       (SELECT v.id FROM reports_reportversion v WHERE v.report_id = p.report_id
        ORDER BY v.sequence DESC LIMIT 1) AS peer_latest_id,
       t.patient_id AS trigger_patient_id, p.patient_id AS peer_patient_id,
       t.survivor, t.signed_at, p.received_at AS peer_received_at
FROM signed t JOIN signed p ON p.survivor = t.survivor AND p.case_id <> t.case_id
WHERE t.flagged AND p.kind IS NOT NULL;

-- Subtract calendar years on the laboratory date, clamping leap day. Reuse the
-- day_start implementation for a midnight in a gap or a repeated hour.
CREATE FUNCTION cytology_correlation_in_range(
    kind text, signed_at timestamptz, received_at timestamptz, zone_name text
) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN kind = 'lookback' THEN
        received_at < signed_at AND received_at >= cytology_workload_start(
            (reports_local_time(signed_at, zone_name)::date - interval '5 years')::date, zone_name
        ) ELSE true END;
$$;

-- A null peer is a trigger page, including a trigger with no candidates. Union
-- recorded heads back in so a retired finding still leads to its protected history.
CREATE VIEW cytology_correlation_rows AS
WITH heads AS (
    SELECT r.id, r.trigger_id, r.peer_id, r.kind
    FROM cytology_correlationreview r
    WHERE NOT EXISTS (SELECT FROM cytology_correlationreview n WHERE n.previous_id = r.id)
), items AS (
    SELECT origin_id AS trigger_id, NULL::bigint AS peer_id, NULL::text AS kind,
           true AS eligible, NULL::bigint AS review_id
    FROM cytology_correlation_sources WHERE flagged
    UNION ALL
    SELECT trigger_id, peer_id, kind, true, NULL FROM cytology_correlation_pairs
    UNION ALL
    SELECT trigger_id, NULL, NULL, false, NULL FROM heads
    UNION ALL
    SELECT trigger_id, peer_id, kind, false, id FROM heads
), pages AS (
    SELECT trigger_id, peer_id, kind, bool_or(eligible) AS eligible, max(review_id) AS review_id
    FROM items GROUP BY trigger_id, peer_id, kind
)
SELECT concat(x.trigger_id, '/', x.peer_id) AS id,
       x.trigger_id, t.id AS trigger_case_id, t.number AS trigger_number,
       a.number AS trigger_version, a.signed_at, t.is_demonstration AS trigger_demonstration,
       t.priority_id, t.is_demonstration OR coalesce(p.is_demonstration, false) AS is_demonstration,
       x.peer_id, p.id AS peer_case_id, p.number AS peer_number, b.number AS peer_version,
       b.signed_at AS peer_signed_at, p.received_at AS peer_received_at,
       p.is_demonstration AS peer_demonstration, x.kind, x.eligible, x.review_id
FROM pages x
JOIN reports_reportversion a ON a.id = x.trigger_id
JOIN reports_report ar ON ar.id = a.report_id
JOIN cases_case t ON t.id = ar.case_id
LEFT JOIN reports_reportversion b ON b.id = x.peer_id
LEFT JOIN reports_report br ON br.id = b.report_id
LEFT JOIN cases_case p ON p.id = br.case_id;
"""

GUARDS = r"""
-- A signed original has no snapshot of surgical vs consultation. Preserve the
-- kind in effect at cutover or first issue, whichever is later. Issue already
-- holds the case, so use a shared gate instead of locking the type out of order.
CREATE FUNCTION cytology_correlation_issue() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock_shared(19628, mod(c.case_type_id, 2147483647)::integer)
        FROM reports_report r JOIN cases_case c ON c.id = r.case_id
        WHERE r.id = NEW.report_id;
    RETURN NULL;
END;
$$;
CREATE TRIGGER cytology_correlation_issue AFTER INSERT ON reports_reportversion
    FOR EACH ROW WHEN (NEW.sequence = 1) EXECUTE FUNCTION cytology_correlation_issue();

CREATE FUNCTION cytology_correlation_keep_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM pg_advisory_xact_lock(19628, mod(OLD.id, 2147483647)::integer);
    IF EXISTS (
        SELECT FROM cases_case c JOIN reports_report r ON r.case_id = c.id
        JOIN reports_reportversion v ON v.report_id = r.id AND v.sequence = 1
        WHERE c.case_type_id = OLD.id
    ) THEN
        RAISE EXCEPTION 'A case type with a signed report cannot switch surgical status.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
-- The existing cytology guards still apply from accession.
CREATE TRIGGER cytology_correlation_keep_kind BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN ((OLD.kind = 'surgical' AND NEW.kind = 'consultation')
                    OR (OLD.kind = 'consultation' AND NEW.kind = 'surgical'))
    EXECUTE FUNCTION cytology_correlation_keep_kind();

-- The immutable linked review holds the private decision, cause and correction reason.
-- Keep general change and activity payloads limited to attribution and evidence keys.
CREATE FUNCTION cytology_correlation_after(r cytology_correlationreview)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_object(
        'trigger', r.trigger_id, 'peer', r.peer_id,
        'trigger_source', r.trigger_source_id, 'peer_source', r.peer_source_id,
        'trigger_latest', r.trigger_latest_id, 'peer_latest', r.peer_latest_id,
        'number', r.number, 'previous', r.previous_id,
        'draft', r.draft_id, 'amendment_revision', r.amendment_revision_id
    );
$$;

CREATE FUNCTION cytology_correlation_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent a JOIN accounts_user u ON u.id = a.actor_id
        WHERE a.id = NEW.audit_event_id AND a.xmin = NEW.xmin
          AND a.actor_id = NEW.recorded_by_id
          AND a.object_type = 'cytology.correlationreview' AND a.action = a.object_type
          AND a.object_id = NEW.id::text AND a.before = '{}'::jsonb AND a.reason = ''
          AND a.after::text = cytology_correlation_after(NEW)::text
          AND a.occurred_at BETWEEN transaction_timestamp() AND NEW.recorded_at
          AND NEW.recorder = coalesce(nullif(btrim(u.first_name || ' ' || u.last_name), ''), u.username)
    ) THEN
        RAISE EXCEPTION 'Keep the exact review with its fresh attributed event.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;

-- The target must be the latest shared source, even if a newer addendum exists.
-- A visible row inserted by a transaction still in progress belongs to this
-- transaction, including a released child savepoint. Recover the full XID from
-- its age so the check continues to work across transaction number wraparound.
CREATE FUNCTION cytology_correlation_amendment(r cytology_correlationreview)
RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
    proposal record;
BEGIN
    IF r.affects_care IS NOT TRUE THEN
        IF r.draft_id IS NULL AND r.amendment_revision_id IS NULL AND NOT r.reuse_draft THEN
            RETURN NULL;
        END IF;
        RAISE EXCEPTION 'Only an effect on care has an amendment.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_correlation_valid';
    END IF;
    PERFORM FROM reports_amendmentdraft WHERE id = r.draft_id FOR UPDATE;
    SELECT d.target_id, d.xmin AS opened, a.xmin AS saved, a.revision, a.id, a.source_id,
           a.category_id, a.category_revision, a.saved_at, a.has_identity, a.referral_source_id
    INTO proposal
    FROM reports_amendmentdraft d JOIN reports_amendmentrevision a ON a.draft_id = d.id
    JOIN reports_amendmentcategory c ON c.id = a.category_id
    WHERE d.id = r.draft_id AND d.opened_by_id = r.recorded_by_id
      AND (d.target_id = r.peer_source_id
           OR (r.kind = 'histology' AND d.target_id = r.trigger_source_id))
      AND c.is_active AND c.revision = a.category_revision
      AND NOT EXISTS (SELECT FROM reports_reportversion v WHERE v.replaces_id = d.target_id)
    ORDER BY a.revision DESC LIMIT 1;
    IF NOT FOUND OR proposal.id IS DISTINCT FROM r.amendment_revision_id
       OR proposal.source_id <> proposal.target_id OR proposal.saved_at > r.recorded_at
       OR EXISTS (SELECT FROM reports_amendmentrevision a
                  WHERE a.draft_id = r.draft_id AND a.revision > proposal.revision)
       OR ((proposal.has_identity OR proposal.referral_source_id IS NOT NULL)
           AND NOT cytology_review_grant(r.recorded_by_id, 'view_patient_information'))
       OR (NOT r.reuse_draft AND (
           proposal.revision <> 1 OR proposal.saved <> proposal.opened
           OR pg_xact_status(
               (pg_current_xact_id()::text::bigint - age(proposal.opened))::text::xid8
           ) IS DISTINCT FROM 'in progress'
           OR NOT EXISTS (
               SELECT FROM core_auditevent a WHERE a.xmin = proposal.opened
                 AND a.action = 'report.amendment_opened' AND a.actor_id = r.recorded_by_id
                 AND a.object_type = 'reports.reportversion' AND a.object_id = proposal.target_id::text
                 AND a.occurred_at BETWEEN proposal.saved_at AND r.recorded_at
                 AND a.before = '{}'::jsonb AND a.reason = ''
                 AND a.after::text = jsonb_build_object(
                     'draft', r.draft_id, 'amendment_revision', proposal.id,
                     'revision', 1, 'source', proposal.source_id, 'category', proposal.category_id,
                     'category_revision', proposal.category_revision,
                     'saved_at', to_char(proposal.saved_at AT TIME ZONE 'UTC',
                                         'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
                 )::text
           )
       )) THEN
        RAISE EXCEPTION 'Use the current owned amendment and its exact revision.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_correlation_valid';
    END IF;
    RETURN proposal.target_id;
END;
$$;

CREATE FUNCTION cytology_correlation_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    pair cytology_correlation_pairs;
    prior cytology_correlationreview;
    target bigint;
    prior_target bigint;
    last_issue timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM pg_advisory_xact_lock_shared(19553, mod(NEW.recorded_by_id, 2147483647)::integer);
    IF NOT cytology_review_grant(NEW.recorded_by_id, 'supervise_cytology')
       OR (NEW.affects_care AND NOT (
           catalog_gynecology_member(NEW.recorded_by_id, ARRAY['pathologist'])
           AND cytology_review_grant(NEW.recorded_by_id, 'sign_out_cases')
       )) THEN
        RAISE EXCEPTION 'Check supervision and amendment authority.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_correlation_grant';
    END IF;

    -- Match the identifier gate used by merges and report signatures. Read the pair
    -- again after waiting for both patient, case, report and draft changes.
    PERFORM pg_advisory_xact_lock_shared(19570, 0);
    SELECT * INTO pair FROM cytology_correlation_pairs
        WHERE trigger_id = NEW.trigger_id AND peer_id = NEW.peer_id;
    PERFORM FROM patients_patient
        WHERE id IN (pair.trigger_patient_id, pair.peer_patient_id, pair.survivor)
        ORDER BY id FOR SHARE;
    PERFORM FROM catalog_casetype k JOIN cases_case c ON c.case_type_id = k.id
        WHERE c.id IN (pair.trigger_case_id, pair.peer_case_id) ORDER BY k.id FOR SHARE OF k;
    IF NEW.amendment_revision_id IS NOT NULL THEN
        PERFORM FROM reports_amendmentcategory c JOIN reports_amendmentrevision a
            ON c.id = a.category_id WHERE a.id = NEW.amendment_revision_id FOR SHARE OF c;
    END IF;
    PERFORM FROM cases_case WHERE id IN (pair.trigger_case_id, pair.peer_case_id)
        ORDER BY id FOR UPDATE;
    PERFORM FROM reports_report WHERE case_id IN (pair.trigger_case_id, pair.peer_case_id)
        ORDER BY case_id FOR UPDATE;
    SELECT * INTO pair FROM cytology_correlation_pairs
        WHERE trigger_id = NEW.trigger_id AND peer_id = NEW.peer_id;
    IF NOT FOUND OR NEW.zone = '' OR NOT cytology_correlation_in_range(
           pair.kind, pair.signed_at, pair.peer_received_at, NEW.zone
       ) OR (NEW.kind, NEW.trigger_case_id, NEW.peer_case_id,
             NEW.trigger_patient_id, NEW.peer_patient_id, NEW.trigger_source_id,
             NEW.peer_source_id, NEW.trigger_latest_id, NEW.peer_latest_id)
          IS DISTINCT FROM
            (pair.kind, pair.trigger_case_id, pair.peer_case_id,
             pair.trigger_patient_id, pair.peer_patient_id, pair.trigger_source_id,
             pair.peer_source_id, pair.trigger_latest_id, pair.peer_latest_id) THEN
        RAISE EXCEPTION 'Review the two current issued findings and their exact sources.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM reports_local_time(pair.signed_at, NEW.zone);
    SELECT * INTO prior FROM cytology_correlationreview
        WHERE trigger_id = NEW.trigger_id AND peer_id = NEW.peer_id ORDER BY number DESC LIMIT 1;
    SELECT max(signed_at) INTO last_issue FROM reports_reportversion
        WHERE id IN (pair.trigger_latest_id, pair.peer_latest_id);
    IF NEW.recorded_at IS DISTINCT FROM statement_timestamp()
       OR NEW.recorded_at < greatest(last_issue, prior.recorded_at) THEN
        RAISE EXCEPTION 'Record a review after the reports and any earlier review.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'cytology_correlation_time';
    END IF;
    IF NEW.number <> coalesce(prior.number, 0) + 1 OR NEW.previous_id IS DISTINCT FROM prior.id
       OR (prior.id IS NULL AND NEW.reason <> '')
       OR (prior.id IS NOT NULL AND normalize(NEW.reason, NFKC) !~ '\S')
       OR length(NEW.cause) > 2000
       OR (NEW.outcome <> 'agreement' AND normalize(NEW.cause, NFKC) !~ '\S')
       OR NEW.outcome NOT IN ('agreement', 'minor', 'major', 'unrelated')
       OR (NEW.outcome = 'unrelated' AND NEW.kind <> 'histology')
       OR ((NEW.outcome IN ('minor', 'major')) <> (NEW.affects_care IS NOT NULL)) THEN
        RAISE EXCEPTION 'Keep one reasoned sequence of review decisions.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    target := cytology_correlation_amendment(NEW);
    SELECT target_id INTO prior_target FROM reports_amendmentdraft WHERE id = prior.draft_id;
    IF prior.id IS NOT NULL
       AND (NEW.outcome, NEW.cause, NEW.affects_care, target = NEW.peer_source_id)
           IS NOT DISTINCT FROM
           (prior.outcome, prior.cause, prior.affects_care, prior_target = prior.peer_source_id) THEN
        RAISE EXCEPTION 'A correction must change the review.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Check the issued pair and laboratory time zone.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;

CREATE TRIGGER cytology_correlation_valid BEFORE INSERT ON cytology_correlationreview
    FOR EACH ROW EXECUTE FUNCTION cytology_correlation_valid();
CREATE TRIGGER cytology_correlation_audited AFTER INSERT ON cytology_correlationreview
    FOR EACH ROW EXECUTE FUNCTION cytology_correlation_audited();
CREATE TRIGGER cytology_correlation_kept BEFORE UPDATE OR DELETE ON cytology_correlationreview
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE cytology_correlationreview IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM cytology_correlationreview)
       OR EXISTS (SELECT FROM core_auditevent WHERE starts_with(object_type, 'cytology.correlation')
                  OR starts_with(action, 'cytology.correlation'))
       OR EXISTS (SELECT FROM core_accessrecord WHERE starts_with(object_type, 'cytology.correlation'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply cytology.0009 while correlation history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER cytology_correlation_kept ON cytology_correlationreview;
DROP TRIGGER cytology_correlation_audited ON cytology_correlationreview;
DROP TRIGGER cytology_correlation_valid ON cytology_correlationreview;
DROP FUNCTION cytology_correlation_audited();
DROP FUNCTION cytology_correlation_after(cytology_correlationreview);
DROP FUNCTION cytology_correlation_valid();
DROP FUNCTION cytology_correlation_amendment(cytology_correlationreview);
DROP VIEW cytology_correlation_rows;
DROP FUNCTION cytology_correlation_in_range(text,timestamptz,timestamptz,text);
DROP VIEW cytology_correlation_pairs;
DROP VIEW cytology_correlation_sources;
DROP TRIGGER cytology_correlation_keep_kind ON catalog_casetype;
DROP FUNCTION cytology_correlation_keep_kind();
DROP TRIGGER cytology_correlation_issue ON reports_reportversion;
DROP FUNCTION cytology_correlation_issue();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_gynecology_correlation"),
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("core", "0014_lab_call_log_placement"),
        ("cytology", "0008_rescreen"),
        ("patients", "0003_patient_merges"),
        ("reports", "0022_rescreen_release"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CorrelationRow",
            fields=[
                ("id", models.CharField(max_length=40, primary_key=True, serialize=False)),
                ("trigger_id", models.BigIntegerField()),
                ("trigger_case_id", models.BigIntegerField()),
                ("trigger_number", models.CharField(max_length=20)),
                ("trigger_version", models.CharField(max_length=30)),
                ("signed_at", models.DateTimeField()),
                ("trigger_demonstration", models.BooleanField()),
                ("is_demonstration", models.BooleanField()),
                ("peer_id", models.BigIntegerField(null=True)),
                ("peer_case_id", models.BigIntegerField(null=True)),
                ("peer_number", models.CharField(max_length=20, null=True)),
                ("peer_version", models.CharField(max_length=30, null=True)),
                ("peer_signed_at", models.DateTimeField(null=True)),
                ("peer_received_at", models.DateTimeField(null=True)),
                ("peer_demonstration", models.BooleanField(null=True)),
                (
                    "kind",
                    models.CharField(
                        choices=[("histology", "Histology"), ("lookback", "Five-year review")],
                        max_length=10,
                        null=True,
                    ),
                ),
                ("review_id", models.BigIntegerField(null=True)),
                ("eligible", models.BooleanField()),
            ],
            options={
                "db_table": "cytology_correlation_rows",
                "managed": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="CorrelationReview",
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
                        choices=[("histology", "Histology"), ("lookback", "Five-year review")],
                        max_length=10,
                    ),
                ),
                ("zone", models.CharField(max_length=255)),
                ("number", models.PositiveIntegerField()),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("agreement", "Agreement"),
                            ("minor", "Minor discrepancy"),
                            ("major", "Major discrepancy"),
                            ("unrelated", "Not associated"),
                        ],
                        max_length=10,
                    ),
                ),
                (
                    "cause",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                ("affects_care", models.BooleanField(null=True)),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("reuse_draft", models.BooleanField(default=False)),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "amendment_revision",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.amendmentrevision",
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
                    "draft",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.amendmentdraft",
                    ),
                ),
                (
                    "peer",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
                (
                    "peer_case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "peer_patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "peer_latest",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
                (
                    "peer_source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="cytology.correlationreview",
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
                    "trigger",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
                (
                    "trigger_case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "trigger_patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "trigger_latest",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
                (
                    "trigger_source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("trigger", "peer", "number"), name="correlation_review_number"
                    )
                ],
            },
        ),
        migrations.RunSQL(PROJECTION + GUARDS, REVERSE),
    ]
