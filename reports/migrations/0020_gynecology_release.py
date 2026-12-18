"""Tie a gynecologic original to the reviewed screening and effective authority.

Keep 0019's draft, send-back and reverse accession guards. Only the report
insert gate changes. Ordinary and non-gynecologic releases retain their rules.
"""

from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models

INSTANT = import_module("reports.migrations.0013_report_call_log").INSTANT

GATES = """
-- Name this deferred FK explicitly so the same savepoint can check it even
-- when the caller has made all other constraints immediate.
ALTER TABLE reports_gynecologyrelease ADD CONSTRAINT reports_gynecology_release_has_report
    FOREIGN KEY (case_id) REFERENCES reports_report (case_id) DEFERRABLE INITIALLY DEFERRED;
CREATE TRIGGER reports_gynecology_kept BEFORE UPDATE OR DELETE ON reports_gynecologyrelease
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Author, personal decision (even a withdrawal), both interpretation flags,
-- compatible adequacies, material, assignment of the patient and open status
-- come from the same projection that decides which queue owns the work.
CREATE FUNCTION reports_gynecology_current(link reports_gynecologyrelease)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM cytology_primary_state(link.case_id) s
        WHERE s.covered AND s.head_id = link.screen_id AND s.route = link.route
          AND s.authority_id IS NOT DISTINCT FROM link.authority_id
          AND s.effective_interpretation_id = link.effective_interpretation_id
    );
$$;

-- The author and the selected choice parents are stable even on a first
-- grant. Hold them before the patient and case, as the application does.
CREATE FUNCTION reports_gynecology_link() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    screen cytology_gynecologyscreen;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO screen FROM cytology_gynecologyscreen
        WHERE id = NEW.screen_id AND case_id = NEW.case_id;
    IF NOT FOUND OR screen.interpretation_id IS NULL THEN
        RAISE EXCEPTION 'Use a current primary screening of this case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM FROM accounts_user WHERE id = screen.recorded_by_id FOR SHARE;
    PERFORM FROM catalog_gynecologychoice c JOIN catalog_gynecologychoicerevision r
        ON r.choice_id = c.id WHERE r.id = screen.interpretation_id OR r.id IN (
            SELECT value::bigint FROM jsonb_each_text(screen.adequacies)
        ) ORDER BY c.id FOR SHARE OF c;
    PERFORM FROM patients_patient WHERE id = screen.patient_id FOR SHARE;
    PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
    IF EXISTS (SELECT FROM reports_report WHERE case_id = NEW.case_id)
       OR NOT reports_gynecology_current(NEW) THEN
        RAISE EXCEPTION 'Review the current primary screening and release decision.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_link BEFORE INSERT ON reports_gynecologyrelease
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_link();

DROP TRIGGER reports_gynecology_gate ON reports_report;
CREATE FUNCTION reports_gynecology_report() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    marked boolean;
    link reports_gynecologyrelease;
BEGIN
    SELECT EXISTS (SELECT FROM cytology_gynecologyworkflow WHERE case_id = NEW.case_id) INTO marked;
    SELECT * INTO link FROM reports_gynecologyrelease WHERE case_id = NEW.case_id;
    IF NOT EXISTS (SELECT FROM cases_case WHERE id = NEW.case_id)
       OR marked <> (link.case_id IS NOT NULL)
       OR (marked AND NOT reports_gynecology_current(link)) THEN
        RAISE EXCEPTION 'A report must follow the release route fixed at accession.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_gate BEFORE INSERT ON reports_report
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_report();

-- histology.0009 already closes material changes at R1. Assignment history
-- has the same boundary, including for a writer arriving during sign-out.
CREATE FUNCTION reports_gynecology_assignment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM cytology_gynecologyworkflow WHERE case_id = NEW.case_id) THEN
        PERFORM cases_require_read_committed();
        PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
        IF NOT stain_runs_open_case(NEW.case_id) THEN
            RAISE EXCEPTION 'Only an open gynecologic case can be assigned.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_gynecology_assignment BEFORE INSERT ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_assignment();
"""

PROJECTION = r"""
CREATE FUNCTION reports_gynecology_supervisor(person bigint)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT further_work_staff(person, false, true) AND EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts' AND p.codename = 'supervise_cytology'
          AND (EXISTS (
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
          ))
    );
$$;

CREATE FUNCTION reports_gynecology_recorded_at(screen_key bigint)
RETURNS timestamptz LANGUAGE sql STABLE AS $$
    SELECT greatest(
        s.recorded_at, h.recorded_at, reports_cytology_recorded_at(s.case_id),
        (SELECT created_at FROM catalog_gynecologyauthority WHERE user_id = s.recorded_by_id
            ORDER BY sequence DESC LIMIT 1),
        (SELECT created_at FROM catalog_gynecologychoicerevision
            WHERE id = catalog_gynecology_effective(s.interpretation_id)),
        (SELECT max(created_at) FROM catalog_gynecologychoicerevision
            WHERE id IN (SELECT catalog_gynecology_effective(value::bigint)
                         FROM jsonb_each_text(s.adequacies)))
    ) FROM cytology_gynecologyscreen s
    JOIN cytology_gynecologyhistory h ON h.id = s.history_id WHERE s.id = screen_key;
$$;

CREATE FUNCTION reports_gynecology_choice(revision_id bigint)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object(
        'choice_id', r.choice_id, 'revision_id', r.id, 'sequence', r.sequence,
        'code', r.code, 'wording', r.wording,
        'is_negative', r.is_negative, 'allow_release', r.allow_release
    ) FROM catalog_gynecologychoicerevision r WHERE r.id = revision_id;
$$;

CREATE FUNCTION reports_gynecology_projection(
    link reports_gynecologyrelease, screened text, review jsonb
) RETURNS jsonb LANGUAGE sql STABLE AS $$
    WITH parts AS (
        SELECT p.id, p.designator, p.sequence, l.part_revision, jsonb_agg(jsonb_build_object(
            'slide_id', l.slide_id, 'number', l.number, 'revision', l.revision,
            'code', p.designator || '-' || l.number
        ) ORDER BY l.number) AS slides
        FROM cytology_gynecologyscreenslide l JOIN cases_part p ON p.id = l.part_id
        WHERE l.screening_id = link.screen_id GROUP BY p.id, l.part_revision
    )
    SELECT jsonb_build_object(
        'format', 'pl.gynecology/1', 'screen_id', s.id, 'route', link.route,
        'screener', jsonb_build_object('id', s.recorded_by_id, 'name', s.recorder),
        'screened_at', screened, 'review', review,
        'interpretation', reports_gynecology_choice(s.interpretation_id),
        'parts', (SELECT jsonb_agg(jsonb_build_object(
            'part_id', p.id, 'designator', p.designator, 'part_revision', p.part_revision,
            'preparation', CASE h.preparations ->> p.id::text
                WHEN 'smear' THEN 'Conventional' WHEN 'liquid_based' THEN 'Liquid-based' END,
            'adequacy', reports_gynecology_choice((s.adequacies ->> p.id::text)::bigint),
            'slides', p.slides
        ) ORDER BY p.sequence) FROM parts p)
    ) FROM cytology_gynecologyscreen s JOIN cytology_gynecologyhistory h ON h.id = s.history_id
    WHERE s.id = link.screen_id;
$$;

CREATE FUNCTION reports_gynecology_diagnoses(section jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT jsonb_build_array(jsonb_build_object(
        'parts', jsonb_agg(p.body -> 'designator' ORDER BY p.ord),
        'diagnosis', section #> '{interpretation,wording}', 'microscopic', '', 'comment', ''
    )) FROM jsonb_array_elements(section -> 'parts') WITH ORDINALITY p(body, ord);
$$;

-- jsonb equality alone accepts decimal and exponent tokens as whole IDs.
-- Only the positive integer IDs, sequences and revisions are numeric here.
CREATE FUNCTION reports_gynecology_integers(item json)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE STRICT AS $$
BEGIN
    CASE json_typeof(item)
        WHEN 'number' THEN RETURN item::text ~ '^[1-9][0-9]*$';
        WHEN 'array' THEN RETURN NOT EXISTS (
            SELECT FROM json_array_elements(item) WHERE NOT reports_gynecology_integers(value)
        );
        WHEN 'object' THEN RETURN NOT EXISTS (
            SELECT FROM json_each(item) WHERE NOT reports_gynecology_integers(value)
        );
        ELSE RETURN true;
    END CASE;
END;
$$;
"""

# Separate from 0018's signed correction chain so a later migration can
# accept exactly its validated, attributed replacements of these choices.
DERIVATIVE = """
CREATE OR REPLACE FUNCTION reports_gynecology_derivative(document jsonb, source jsonb)
RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
    SELECT document -> 'gynecology' = source -> 'gynecology'
       AND document -> 'diagnoses' = source -> 'diagnoses';
$$;
"""

RELEASE = r"""
-- Runs after follows_history (case held at READ COMMITTED), is_consistent
-- and log_agrees (unique JSON keys). All file and sign-off rules still run.
CREATE FUNCTION reports_reportversion_reviewed_gynecology() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
    link reports_gynecologyrelease;
    screen cytology_gynecologyscreen;
    document jsonb := NEW.content::jsonb;
    original json := NEW.content::json;
    copied json;
    section jsonb := document -> 'gynecology';
    screened text := section ->> 'screened_at';
    source jsonb;
    shown text := document #>> '{signature,signer,name}';
    expected jsonb;
    laboratory jsonb;
    direct boolean;
    @INSTANT@
BEGIN
    SELECT w.case_id INTO subject FROM reports_report r
        JOIN cytology_gynecologyworkflow w ON w.case_id = r.case_id WHERE r.id = NEW.report_id;
    IF NOT FOUND THEN
        IF section IS NOT NULL THEN
            RAISE EXCEPTION 'Only a gynecologic case can include this screening.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO link FROM reports_gynecologyrelease WHERE case_id = subject;
    copied := coalesce(original #> '{addition,original}', original #> '{amendment,preserved}');
    IF link.case_id IS NULL OR section IS NULL
       OR (original #> '{signature,signer,id}')::text IS DISTINCT FROM NEW.signed_by_id::text
       OR (original #> '{version,sequence}')::text IS DISTINCT FROM NEW.sequence::text
       OR (copied #> '{version,sequence}')::text !~ '^[1-9][0-9]*$'
       OR (copied #> '{signature,signer,id}')::text !~ '^[1-9][0-9]*$'
       OR NOT reports_gynecology_integers(original -> 'gynecology')
       OR document -> 'diagnoses' IS DISTINCT FROM reports_gynecology_diagnoses(section) THEN
        RAISE EXCEPTION 'Keep the exact screening, findings, version and signature.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    direct := NEW.kind = 'original' AND link.route = 'direct';
    IF NOT reports_call_staff(NEW.signed_by_id, shown,
           CASE WHEN direct THEN ARRAY['cytotechnologist'] ELSE ARRAY['pathologist'] END)
       OR (NOT direct AND NOT further_work_staff(NEW.signed_by_id, false, true))
       OR NOT EXISTS (
           SELECT FROM core_signoff f JOIN accounts_user u ON u.id = f.signed_by_id
           WHERE f.id = NEW.signoff_id AND u.username = f.signer_username
             AND left(u.password, 1) <> '!'
       ) THEN
        RAISE EXCEPTION 'Check the signing account and its current grants.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.kind <> 'original' THEN
        SELECT content::jsonb INTO source FROM reports_reportversion
            WHERE id = reports_shared_source(NEW.report_id);
        IF reports_gynecology_derivative(document, source) IS NOT TRUE THEN
            RAISE EXCEPTION 'Preserve the signed gynecologic findings and review.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;

    PERFORM reports_cytology_lock(subject);
    SELECT * INTO screen FROM cytology_gynecologyscreen WHERE id = link.screen_id FOR SHARE;
    IF NOT reports_gynecology_current(link) OR further_work_open(subject)
       OR NEW.signed_at < reports_gynecology_recorded_at(link.screen_id)
       OR direct <> (screen.recorded_by_id = NEW.signed_by_id)
       OR (NOT direct AND (
           NOT reports_gynecology_supervisor(NEW.signed_by_id)
           OR NEW.signed_by_id IS DISTINCT FROM (
               SELECT pathologist_id FROM signout_assignment WHERE case_id = subject
               ORDER BY sequence DESC LIMIT 1
           )
       )) THEN
        RAISE EXCEPTION 'Check coverage, assignment and current release authority.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    SELECT jsonb_build_object('name', name, 'address', array_remove(ARRAY[
        address_line1, address_line2,
        concat_ws(' ', nullif(city, '') || CASE WHEN region <> '' THEN ',' ELSE '' END,
                  nullif(region, ''), nullif(postal_code, '')), country
    ], '')) INTO laboratory FROM core_lab WHERE id = 1;
    expected := reports_gynecology_projection(link, screened, jsonb_build_object(
        'version', NEW.number, 'signer', document #> '{signature,signer}',
        'signed_at', document #> '{signature,signed_at}'
    ));
    IF laboratory IS NULL OR laboratory -> 'address' = '[]'::jsonb
       OR document -> 'laboratory' IS DISTINCT FROM laboratory
       OR screened !~ instant_form OR screened::timestamptz IS DISTINCT FROM screen.recorded_at
       OR section IS DISTINCT FROM expected
       OR document -> 'parts' IS DISTINCT FROM reports_cytology_parts(subject)
       OR document -> 'signature' IS DISTINCT FROM jsonb_build_object(
           'meaning', 'Signed out', 'signed_at', document #> '{signature,signed_at}',
           'signer', jsonb_build_object('id', NEW.signed_by_id, 'name', shown)
       ) OR NOT (document ?& ARRAY['case','patient','client','clinician'])
       OR (document - ARRAY['format','version','signature','laboratory','case','patient',
                            'client','clinician','parts','diagnoses','gynecology','markers',
                            'call_log']) <> '{}'::jsonb THEN
        RAISE EXCEPTION 'Include exactly the reviewed screening, parts and signature.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Keep the gynecologic screening in its recorded form.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_reportversion_reviewed_gynecology BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_reviewed_gynecology();
""".replace("@INSTANT@", INSTANT)

DROP = """
DROP TRIGGER reports_reportversion_reviewed_gynecology ON reports_reportversion;
DROP FUNCTION reports_reportversion_reviewed_gynecology();
DROP FUNCTION reports_gynecology_derivative(jsonb, jsonb);
DROP FUNCTION reports_gynecology_integers(json);
DROP FUNCTION reports_gynecology_diagnoses(jsonb);
DROP FUNCTION reports_gynecology_projection(reports_gynecologyrelease, text, jsonb);
DROP FUNCTION reports_gynecology_choice(bigint);
DROP FUNCTION reports_gynecology_recorded_at(bigint);
DROP FUNCTION reports_gynecology_supervisor(bigint);
DROP TRIGGER reports_gynecology_assignment ON signout_assignment;
DROP FUNCTION reports_gynecology_assignment();
DROP TRIGGER reports_gynecology_gate ON reports_report;
DROP FUNCTION reports_gynecology_report();
CREATE TRIGGER reports_gynecology_gate BEFORE INSERT ON reports_report
    FOR EACH ROW EXECUTE FUNCTION reports_gynecology_gate();
DROP TRIGGER reports_gynecology_link ON reports_gynecologyrelease;
DROP FUNCTION reports_gynecology_link();
DROP FUNCTION reports_gynecology_current(reports_gynecologyrelease);
DROP TRIGGER reports_gynecology_kept ON reports_gynecologyrelease;
ALTER TABLE reports_gynecologyrelease DROP CONSTRAINT reports_gynecology_release_has_report;
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_gynecologyrelease, reports_report, reports_reportversion
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_gynecologyrelease)
       OR EXISTS (SELECT FROM reports_reportversion WHERE content::jsonb ? 'gynecology') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0020 while gynecologic releases exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0007_supervise_cytology"),
        ("catalog", "0007_gynecology_settings"),
        ("cytology", "0006_primary"),
        ("reports", "0019_gynecology_gates"),
    ]

    operations = [
        migrations.CreateModel(
            name="GynecologyRelease",
            fields=[
                (
                    "case",
                    models.OneToOneField(
                        db_constraint=False,
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="gynecology_release",
                        serialize=False,
                        to="reports.report",
                        to_field="case",
                    ),
                ),
                ("route", models.CharField(editable=False, max_length=12)),
                (
                    "authority",
                    models.ForeignKey(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.gynecologyauthority",
                    ),
                ),
                (
                    "effective_interpretation",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.gynecologychoicerevision",
                    ),
                ),
                (
                    "screen",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cytology.gynecologyscreen",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.RunSQL(GATES + PROJECTION + DERIVATIVE + RELEASE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
