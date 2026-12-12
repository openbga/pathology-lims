import django.db.models.deletion
import django.db.models.functions.comparison
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

# The entered spellings are the source for PostgreSQL's generated numeric columns.
# Validate before their casts, so an extra decimal place is refused, never rounded.
CREATE = r"""
CREATE FUNCTION signout_marker_quantity_valid(entered text, unit text)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT entered IS NOT NULL AND unit IS NOT NULL AND (
        (entered = '' AND unit = '') OR (
            entered COLLATE "C" ~ '^[+-]?[0-9]{1,12}(\.[0-9]{1,6})?$'
            AND length(unit) <= 40
            AND unit !~ '[\x01-\x1f\x7f-\x9f\u2028\u2029]'
            AND normalize(unit, NFKC) !~ '^\s|\s$'
        )
    );
$$;

-- A checked slide belongs to its original order, even after cancellation.
-- A replacement without its own output event cannot take over an ordered chain.
CREATE FUNCTION signout_marker_slide_state(key bigint) RETURNS text LANGUAGE sql STABLE AS $$
    WITH RECURSIVE ancestry AS (
        SELECT id, replaces_id FROM histology_slide WHERE id = key
        UNION
        SELECT s.id, s.replaces_id FROM histology_slide s JOIN ancestry a ON a.replaces_id = s.id
    ), linked AS (
        SELECT e.slide_id, e.order_id FROM ancestry a
        JOIN further_work_event e ON e.slide_id = a.id AND e.kind = 'output'
        ORDER BY (e.slide_id = key) DESC LIMIT 1
    )
    SELECT CASE
        WHEN c.cancelled_at IS NOT NULL THEN 'case'
        WHEN EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = p.id) THEN 'part'
        WHEN s.rejected_at IS NOT NULL THEN 'rejected'
        WHEN b.withdrawn_at IS NOT NULL THEN 'withdrawn'
        WHEN s.checked_at IS NULL OR s.stained_at IS NULL THEN 'unchecked'
        WHEN l.order_id IS NULL THEN ''
        WHEN latest.kind = 'cancelled' THEN 'cancelled'
        WHEN l.slide_id <> s.id OR latest.kind IS DISTINCT FROM 'completed'
            OR latest.slide_id IS DISTINCT FROM s.id THEN 'completion'
        WHEN source.rejected_at IS NOT NULL THEN 'source'
        ELSE '' END
    FROM histology_slide s JOIN cases_part p ON p.id = s.part_id
    JOIN cases_case c ON c.id = p.case_id
    LEFT JOIN histology_block b ON b.id = s.block_id
    LEFT JOIN linked l ON true
    LEFT JOIN further_work_order o ON o.id = l.order_id
    LEFT JOIN histology_slide source ON source.id = o.slide_id
    LEFT JOIN LATERAL (
        SELECT kind, slide_id FROM further_work_event WHERE order_id = l.order_id
        ORDER BY sequence DESC LIMIT 1
    ) latest ON true
    WHERE s.id = key;
$$;

-- Issuance closes editing. It does not remove the result from a release check
-- that runs after the new version's insert.
CREATE FUNCTION signout_marker_completion_live(key bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM further_work_event e
        JOIN further_work_order o ON o.id = e.order_id
        JOIN cases_case c ON c.id = o.case_id
        LEFT JOIN histology_slide source ON source.id = o.slide_id
        LEFT JOIN histology_block b ON b.id = coalesce(o.block_id, source.block_id)
        WHERE e.id = key AND e.kind = 'completed' AND e.output_number IS NOT NULL
          AND o.target_id IS NOT NULL AND c.cancelled_at IS NULL
          AND source.rejected_at IS NULL AND b.withdrawn_at IS NULL
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart WHERE part_id = o.part_id)
          AND NOT EXISTS (SELECT FROM further_work_event n
                          WHERE n.order_id = e.order_id AND n.sequence > e.sequence)
    );
$$;

CREATE FUNCTION signout_marker_recorded_at(subject bigint, signed_completion bigint)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT recorded_at FROM signout_markerresultrevision
    WHERE case_id = subject AND CASE WHEN signed_completion IS NULL THEN slide_id IS NOT NULL
        ELSE slide_id IS NULL AND completion_id = signed_completion END
    ORDER BY case_sequence DESC LIMIT 1;
$$;

CREATE FUNCTION signout_marker_projection(subject bigint, signed_completion bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object(
        'part', p.designator, 'output', r.output,
        'kind', s.data #>> '{stain,kind}', 'code', s.data #>> '{stain,code}',
        'name', s.data #>> '{stain,name}', 'revision', s.sequence,
        'choice', CASE WHEN h.id IS NOT NULL THEN jsonb_build_object(
            'code', h.code, 'name', h.name, 'revision', h.sequence) END,
        'narrative', r.narrative, 'intensity', r.intensity, 'intensity_unit', r.intensity_unit,
        'proportion', r.proportion, 'proportion_unit', r.proportion_unit,
        'recorder', r.recorder,
        'recorded_at', to_char(r.recorded_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
    ) ORDER BY p.sequence, r.output COLLATE "C"), '[]'::jsonb)
    FROM signout_markerresultrevision r
    JOIN cases_part p ON p.id = r.part_id
    JOIN catalog_stainrevision s ON s.id = r.stain_revision_id
    LEFT JOIN catalog_markerchoicerevision h ON h.id = r.choice_revision_id
    WHERE r.case_id = subject AND NOT r.withdrawn
      AND NOT EXISTS (SELECT FROM signout_markerresultrevision n WHERE n.previous_id = r.id)
      AND CASE WHEN signed_completion IS NULL THEN
            r.slide_id IS NOT NULL AND signout_marker_slide_state(r.slide_id) = ''
          ELSE r.slide_id IS NULL AND r.completion_id = signed_completion
            AND signout_marker_completion_live(r.completion_id) END;
$$;
"""

CREATE += r"""
CREATE TRIGGER signout_marker_kept BEFORE UPDATE OR DELETE ON signout_markerresultrevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION signout_marker_valid() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    signed_work boolean := NEW.slide_id IS NULL;
    last_change signout_markerresultrevision;
    prior signout_markerresultrevision;
    choice catalog_markerchoicerevision;
    expected text;
    reviewed bigint;
    reviewed_at timestamptz;
    checked timestamptz;
    completed timestamptz;
    request further_work_order;
BEGIN
    PERFORM cases_require_read_committed();
    IF NEW.choice_revision_id IS NOT NULL THEN
        SELECT h.* INTO choice FROM catalog_markerchoicerevision h
        JOIN catalog_markerchoice c ON c.id = h.choice_id
        WHERE h.id = NEW.choice_revision_id AND h.is_active FOR SHARE OF c;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Use an available result choice.' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    PERFORM further_work_case(NEW.case_id, NEW.part_id, NEW.patient_id, signed_work);
    IF NOT further_work_staff(NEW.recorded_by_id, false, signed_work)
       OR NOT reports_call_staff(NEW.recorded_by_id, NEW.recorder, ARRAY['pathologist'])
       OR NOT EXISTS (
            SELECT FROM cases_case c JOIN cases_part p ON p.case_id = c.id
            WHERE c.id = NEW.case_id AND p.id = NEW.part_id
              AND c.revision = NEW.case_revision AND p.revision = NEW.part_revision
       ) OR NOT EXISTS (
            SELECT FROM catalog_stainrevision s WHERE s.id = NEW.stain_revision_id
              AND s.data #>> '{stain,kind}' IN ('ihc','ish')
       ) THEN
        RAISE EXCEPTION 'Review the case, recorder and marker again.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    IF NEW.completion_id IS NOT NULL THEN
        SELECT o.* INTO request FROM further_work_event e
        JOIN further_work_order o ON o.id = e.order_id
        JOIN catalog_stainrevision s ON s.id = o.stain_revision_id
        WHERE e.id = NEW.completion_id AND e.kind = 'completed'
          AND e.slide_id IS NOT DISTINCT FROM NEW.slide_id
          AND o.case_id = NEW.case_id AND o.part_id = NEW.part_id
          AND o.stain_revision_id = NEW.stain_revision_id AND o.checksum = s.data_sha256
          AND (o.target_id IS NOT NULL) = signed_work
        FOR UPDATE OF o;
        IF NOT FOUND OR EXISTS (SELECT FROM reports_reportversion
                                WHERE further_completion_id = NEW.completion_id) THEN
            RAISE EXCEPTION 'Review this completion again.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        SELECT recorded_at INTO completed FROM further_work_event WHERE id = NEW.completion_id;
    END IF;
    IF signed_work THEN
        SELECT c.number || '-FWORK-' || request.sequence || '-' || e.output_number INTO expected
        FROM further_work_event e JOIN cases_case c ON c.id = NEW.case_id
        WHERE e.id = NEW.completion_id AND signout_marker_completion_live(e.id);
        WITH RECURSIVE chain(id) AS (
            SELECT request.target_id
            UNION ALL
            SELECT v.id FROM reports_reportversion v JOIN chain ON v.replaces_id = chain.id
        )
        SELECT v.id, v.signed_at INTO reviewed, reviewed_at
        FROM chain JOIN reports_reportversion v ON v.id = chain.id
        JOIN reports_report r ON r.id = v.report_id AND r.case_id = NEW.case_id
        WHERE NOT EXISTS (SELECT FROM reports_reportversion n WHERE n.replaces_id = v.id);
        IF reviewed IS NULL OR NEW.target_id IS DISTINCT FROM reviewed THEN
            RAISE EXCEPTION 'Review the current report target.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        SELECT c.number || '-' || p.designator || coalesce(b.number::text, '') || '-' || s.number,
               s.checked_at INTO expected, checked
        FROM histology_slide s JOIN cases_part p ON p.id = s.part_id
        JOIN cases_case c ON c.id = p.case_id
        LEFT JOIN histology_block b ON b.id = s.block_id
        WHERE s.id = NEW.slide_id AND p.id = NEW.part_id
          AND s.stain_revision_id = NEW.stain_revision_id
          AND signout_marker_slide_state(s.id) = ''
          AND NEW.completion_id IS NOT DISTINCT FROM (
                SELECT id FROM further_work_event WHERE slide_id = s.id AND kind = 'completed'
          );
        SELECT id, assigned_at INTO reviewed, reviewed_at FROM signout_assignment a
        WHERE a.case_id = NEW.case_id AND a.pathologist_id = NEW.recorded_by_id
          AND NOT EXISTS (SELECT FROM signout_assignment n WHERE n.replaces_id = a.id);
        IF reviewed IS NULL OR NEW.assignment_id IS DISTINCT FROM reviewed THEN
            RAISE EXCEPTION 'Review the current assignment.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    IF expected IS NULL OR NEW.output IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'The result needs its own valid checked output.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT * INTO last_change FROM signout_markerresultrevision WHERE case_id = NEW.case_id
    ORDER BY case_sequence DESC LIMIT 1;
    SELECT * INTO prior FROM signout_markerresultrevision
    WHERE CASE WHEN signed_work THEN completion_id = NEW.completion_id ELSE slide_id = NEW.slide_id END
    ORDER BY number DESC LIMIT 1;
    IF NEW.case_sequence <> coalesce(last_change.case_sequence, 0) + 1
       OR NEW.previous_id IS DISTINCT FROM prior.id OR NEW.number <> coalesce(prior.number, 0) + 1
       OR (prior.id IS NOT NULL AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (NEW.withdrawn AND (prior.id IS NULL OR prior.withdrawn))
       OR (NEW.choice_revision_id, NEW.narrative, NEW.intensity, NEW.intensity_unit,
           NEW.proportion, NEW.proportion_unit, NEW.withdrawn) IS NOT DISTINCT FROM
          (prior.choice_revision_id, prior.narrative, prior.intensity, prior.intensity_unit,
           prior.proportion, prior.proportion_unit, prior.withdrawn) THEN
        RAISE EXCEPTION 'Record a change to the current marker result with its reason.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.choice_revision_id IS NOT NULL AND NEW.choice_revision_id IS DISTINCT FROM prior.choice_revision_id
       AND NOT EXISTS (SELECT FROM catalog_markerchoice WHERE id = choice.choice_id
                       AND is_active AND revision = choice.sequence) THEN
        RAISE EXCEPTION 'Review the current list of results.' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT signout_marker_quantity_valid(NEW.intensity, NEW.intensity_unit)
       OR NOT signout_marker_quantity_valid(NEW.proportion, NEW.proportion_unit)
       OR length(NEW.narrative) > 4000
       OR (NEW.narrative <> '' AND normalize(NEW.narrative, NFKC) !~ '\S')
       OR (NEW.reason <> '' AND normalize(NEW.reason, NFKC) !~ '\S')
       OR (CASE WHEN NEW.withdrawn THEN NEW.choice_revision_id IS NOT NULL
               OR (NEW.narrative, NEW.intensity, NEW.proportion) <> ('','','')
          ELSE NEW.choice_revision_id IS NULL AND NEW.narrative = '' END) THEN
        RAISE EXCEPTION 'Check the result wording and quantities.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.recorded_at <> statement_timestamp()
       OR NEW.recorded_at < greatest(last_change.recorded_at, reviewed_at, checked, completed, choice.created_at) THEN
        RAISE EXCEPTION 'The marker result must follow the reviewed work.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'marker_time';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER signout_marker_valid BEFORE INSERT ON signout_markerresultrevision
    FOR EACH ROW EXECUTE FUNCTION signout_marker_valid();

-- One new audit event for this exact immutable revision in the same transaction.
CREATE FUNCTION signout_marker_audited() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM core_auditevent a
        WHERE a.object_type = 'signout.markerresultrevision' AND a.object_id = NEW.id::text
          AND a.xmin = NEW.xmin AND a.actor_id = NEW.recorded_by_id AND a.reason = NEW.reason
          AND a.action = CASE WHEN NEW.withdrawn THEN 'marker.withdrawn'
                         WHEN NEW.number = 1 THEN 'marker.recorded' ELSE 'marker.changed' END
          AND a.before = '{}'::jsonb AND a.after = jsonb_build_object(
            'case', NEW.case_id, 'part', NEW.part_id, 'slide', NEW.slide_id,
            'completion', NEW.completion_id, 'assignment', NEW.assignment_id,
            'target', NEW.target_id, 'stain_revision', NEW.stain_revision_id,
            'case_sequence', NEW.case_sequence, 'number', NEW.number, 'previous', NEW.previous_id,
            'withdrawn', NEW.withdrawn, 'choice_revision', NEW.choice_revision_id,
            'narrative', NEW.narrative, 'intensity', NEW.intensity, 'intensity_unit', NEW.intensity_unit,
            'proportion', NEW.proportion, 'proportion_unit', NEW.proportion_unit
          )
    ) THEN
        RAISE EXCEPTION 'Keep the marker result and its attributed history together.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER signout_marker_audited AFTER INSERT ON signout_markerresultrevision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION signout_marker_audited();
"""

DROP = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE signout_markerresultrevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord, reports_reportversion IN SHARE MODE;
    IF EXISTS (SELECT FROM signout_markerresultrevision)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'signout.markerresultrevision')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type = 'signout.markerresultrevision')
       OR EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'markers'
                  OR content::jsonb #> '{addition,markers}' IS NOT NULL
                  OR content::jsonb #> '{amendment,markers}' IS NOT NULL
                  OR content::jsonb #> '{amendment,preserved,markers}' IS NOT NULL) THEN
        RAISE EXCEPTION 'Marker result history must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER signout_marker_audited ON signout_markerresultrevision;
DROP FUNCTION signout_marker_audited();
DROP TRIGGER signout_marker_valid ON signout_markerresultrevision;
DROP FUNCTION signout_marker_valid();
DROP TRIGGER signout_marker_kept ON signout_markerresultrevision;
DROP FUNCTION signout_marker_projection(bigint,bigint);
DROP FUNCTION signout_marker_recorded_at(bigint,bigint);
DROP FUNCTION signout_marker_completion_live(bigint);
DROP FUNCTION signout_marker_slide_state(bigint);
DROP FUNCTION signout_marker_quantity_valid(text,text);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0006_marker_catalog"),
        ("further_work", "0002_history"),
        ("histology", "0007_slide_period_indexes"),
        ("patients", "0003_patient_merges"),
        ("reports", "0014_further_completion"),
        ("signout", "0006_previous_case_relation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MarkerResultRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_sequence", models.PositiveIntegerField()),
                ("case_revision", models.PositiveIntegerField()),
                ("part_revision", models.PositiveIntegerField()),
                ("output", models.CharField(max_length=128)),
                ("number", models.PositiveIntegerField()),
                (
                    "narrative",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                    ),
                ),
                ("intensity", models.CharField(blank=True, max_length=20)),
                (
                    "intensity_value",
                    models.GeneratedField(
                        db_persist=True,
                        expression=django.db.models.functions.comparison.Cast(
                            django.db.models.functions.comparison.NullIf(
                                "intensity", models.Value("")
                            ),
                            models.DecimalField(decimal_places=6, max_digits=18),
                        ),
                        null=True,
                        output_field=models.DecimalField(decimal_places=6, max_digits=18),
                    ),
                ),
                ("intensity_unit", models.CharField(blank=True, max_length=40)),
                ("proportion", models.CharField(blank=True, max_length=20)),
                (
                    "proportion_value",
                    models.GeneratedField(
                        db_persist=True,
                        expression=django.db.models.functions.comparison.Cast(
                            django.db.models.functions.comparison.NullIf(
                                "proportion", models.Value("")
                            ),
                            models.DecimalField(decimal_places=6, max_digits=18),
                        ),
                        null=True,
                        output_field=models.DecimalField(decimal_places=6, max_digits=18),
                    ),
                ),
                ("proportion_unit", models.CharField(blank=True, max_length=40)),
                ("withdrawn", models.BooleanField(default=False)),
                (
                    "reason",
                    models.CharField(
                        blank=True,
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                ("recorder", models.CharField(max_length=301)),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                (
                    "assignment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="signout.assignment",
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
                    "choice_revision",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.markerchoicerevision",
                    ),
                ),
                (
                    "completion",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="further_work.event",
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
                        to="signout.markerresultrevision",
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
                    "slide",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.slide",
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
                "verbose_name": "marker result revision",
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("case", "case_sequence"), name="marker_case_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("slide", "number"), name="marker_slide_revision"
                    ),
                    models.UniqueConstraint(
                        fields=("completion", "number"), name="marker_completion_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("assignment__isnull", False),
                                ("slide__isnull", False),
                                ("target", None),
                            ),
                            models.Q(
                                ("assignment", None),
                                ("completion__isnull", False),
                                ("slide", None),
                                ("target__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="marker_output_mode",
                    ),
                ],
            },
        ),
        migrations.RunSQL(CREATE, DROP),
    ]
