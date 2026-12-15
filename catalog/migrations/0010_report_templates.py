"""Add laboratory-authored report templates without preloading any definitions."""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

# A revision is a self-contained document. Compare the exact canonical bytes used by
# catalog.revisions.checksum, without changing spaces, punctuation or Unicode inside strings.
TEMPLATE_RULES = r"""
CREATE FUNCTION catalog_template_canonical(body jsonb) RETURNS text AS $$
BEGIN
    CASE jsonb_typeof(body)
        WHEN 'object' THEN
            RETURN (SELECT '{' || coalesce(string_agg(
                to_json(key)::text || ':' || catalog_template_canonical(value),
                ',' ORDER BY key COLLATE "C"), '') || '}' FROM jsonb_each(body));
        WHEN 'array' THEN
            RETURN (SELECT '[' || coalesce(string_agg(catalog_template_canonical(value),
                ',' ORDER BY ordinality), '') || ']'
                FROM jsonb_array_elements(body) WITH ORDINALITY);
        ELSE
            RETURN body::text;
    END CASE;
END;
$$ LANGUAGE plpgsql IMMUTABLE STRICT;

-- Scope is a set, stored once per reference in ID order. Compare whole rows to catch
-- duplicate, missing, retired, renamed and since-restored choices. The same predicate
-- powers staff summaries and eligibility without loading the definitions in Python.
CREATE FUNCTION catalog_template_scope_current(body jsonb) RETURNS boolean AS $$
    SELECT (body->'case_types')::text = (
        SELECT coalesce(jsonb_agg(jsonb_build_object('id', id, 'revision', revision,
            'code', code, 'name', name) ORDER BY id), '[]'::jsonb)::text FROM catalog_casetype
        WHERE is_active AND id IN (
            SELECT (entry->>'id')::bigint FROM jsonb_array_elements(body->'case_types') entry
        )
    ) AND (body->'procedures')::text = (
        SELECT coalesce(jsonb_agg(jsonb_build_object('id', id, 'revision', revision,
            'code', code, 'name', name) ORDER BY id), '[]'::jsonb)::text FROM catalog_procedure
        WHERE is_active AND id IN (
            SELECT (entry->>'id')::bigint FROM jsonb_array_elements(body->'procedures') entry
        )
    )
$$ LANGUAGE sql STABLE STRICT;

CREATE FUNCTION catalog_template_text(v jsonb, width integer, required boolean DEFAULT true)
RETURNS boolean AS $$
    SELECT jsonb_typeof(v) = 'string' AND length(v #>> '{}') <= width
        AND (NOT required OR normalize(v #>> '{}', NFKC) ~ '\S')
$$ LANGUAGE sql IMMUTABLE;

-- Walk in display order. A condition may name only a choice processed earlier, and
-- only one of that item's own saved options. One key cannot stand for two rows.
CREATE FUNCTION catalog_template_sections_valid(sections jsonb) RETURNS boolean AS $$
DECLARE
    section jsonb;
    item jsonb;
    opt jsonb;
    rule jsonb;
    kind text;
    key_pattern constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$';
    keys text[] := '{}';
    labels text[];
    label_key text;
    choices jsonb := '{}';
    item_count integer := 0;
    option_count integer := 0;
BEGIN
    IF jsonb_typeof(sections) IS DISTINCT FROM 'array'
        OR jsonb_array_length(sections) NOT BETWEEN 1 AND 30 THEN
        RETURN false;
    END IF;
    FOR section IN SELECT value FROM jsonb_array_elements(sections) LOOP
        IF (jsonb_typeof(section) = 'object'
            AND section - ARRAY['name', 'key', 'items'] = '{}'
            AND catalog_template_text(section->'name', 120)
            AND section->>'key' ~ key_pattern
            AND jsonb_typeof(section->'items') = 'array'
            AND jsonb_array_length(section->'items') > 0) IS NOT TRUE THEN
            RETURN false;
        END IF;
        keys := array_append(keys, section->>'key');
        item_count := item_count + jsonb_array_length(section->'items');
        IF item_count > 200 THEN RETURN false; END IF;
        FOR item IN SELECT value FROM jsonb_array_elements(section->'items') LOOP
            kind := item->>'kind';
            IF (jsonb_typeof(item) = 'object'
                AND item - ARRAY['key', 'question', 'kind', 'required', 'unit', 'options', 'condition'] = '{}'
                AND item->>'key' ~ key_pattern
                AND catalog_template_text(item->'question', 500)
                AND kind IN ('single', 'multiple', 'number', 'text', 'date')
                AND jsonb_typeof(item->'required') = 'boolean'
                AND catalog_template_text(item->'unit', 60, kind = 'number')
                AND (kind = 'number' OR item->>'unit' = '')
                AND item->>'unit' !~ E'[\n\r\x0b\f\x1c-\x1e\u0085\u2028\u2029]'
                AND jsonb_typeof(item->'options') = 'array'
                AND (jsonb_array_length(item->'options') > 0) = (kind IN ('single', 'multiple'))
                AND item ? 'condition') IS NOT TRUE THEN
                RETURN false;
            END IF;
            keys := array_append(keys, item->>'key');
            rule := item->'condition';
            IF rule <> 'null'::jsonb AND (jsonb_typeof(rule) = 'object'
                AND rule - ARRAY['item_key', 'option_key'] = '{}'
                AND (choices->(rule->>'item_key')) ? (rule->>'option_key')) IS NOT TRUE THEN
                RETURN false;
            END IF;
            option_count := option_count + jsonb_array_length(item->'options');
            IF option_count > 800 THEN RETURN false; END IF;
            -- Compare after collapsing HTML whitespace. Python handles Unicode case folding.
            -- The database checks canonical equivalence and ASCII case collisions with C collation.
            labels := '{}';
            FOR opt IN SELECT value FROM jsonb_array_elements(item->'options') LOOP
                IF (jsonb_typeof(opt) = 'object' AND opt - ARRAY['key', 'label'] = '{}'
                    AND opt->>'key' ~ key_pattern AND catalog_template_text(opt->'label', 120)) IS NOT TRUE THEN
                    RETURN false;
                END IF;
                label_key := lower(normalize(
                    btrim(regexp_replace(opt->>'label', E'[ \t\n\r\f]+', ' ', 'g')), NFC) COLLATE "C");
                IF label_key COLLATE "C" = ANY(labels) THEN RETURN false; END IF;
                labels := array_append(labels, label_key);
                keys := array_append(keys, opt->>'key');
            END LOOP;
            IF kind IN ('single', 'multiple') THEN
                choices := choices || jsonb_build_object(item->>'key',
                    (SELECT jsonb_agg(value->'key') FROM jsonb_array_elements(item->'options')));
            END IF;
        END LOOP;
    END LOOP;
    RETURN cardinality(keys) = (SELECT count(DISTINCT k) FROM unnest(keys) k);
END;
$$ LANGUAGE plpgsql IMMUTABLE;

CREATE FUNCTION catalog_template_step() RETURNS trigger AS $$
BEGIN
    IF (TG_OP = 'INSERT' AND (NEW.revision <> 1 OR NOT NEW.is_active))
        OR (TG_OP = 'UPDATE' AND NEW.revision <> OLD.revision + 1)
        OR normalize(NEW.name, NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Number each change to a named report template in order.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_template_is_frozen() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM catalog_reporttemplaterevision
            WHERE template_id = NEW.id AND sequence = NEW.revision) THEN
        RAISE EXCEPTION 'Save the attributed report template version with each change.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_template_agrees() RETURNS trigger AS $$
DECLARE
    parent catalog_reporttemplate;
    previous catalog_reporttemplaterevision;
    audit core_auditevent;
    prior_event jsonb := '{}';
    body jsonb := NEW.data;
BEGIN
    IF jsonb_typeof(body) IS DISTINCT FROM 'object'
        OR (body - ARRAY['protocol_name', 'edition', 'case_types', 'procedures', 'sections'])::text
            IS DISTINCT FROM jsonb_build_object(
                'format', 'pl.report-template/1', 'template_id', NEW.template_id,
                'code', NEW.code, 'name', NEW.name, 'is_active', NEW.is_active
            )::text
        OR catalog_template_text(body->'protocol_name', 120, false) IS NOT TRUE
        OR catalog_template_text(body->'edition', 80, false) IS NOT TRUE
        OR jsonb_typeof(body->'case_types') IS DISTINCT FROM 'array'
        OR jsonb_typeof(body->'procedures') IS DISTINCT FROM 'array'
        OR jsonb_array_length(body->'case_types') = 0
        OR jsonb_array_length(body->'case_types') + jsonb_array_length(body->'procedures') > 200
        OR NOT catalog_template_sections_valid(body->'sections') THEN
        RAISE EXCEPTION 'Save a complete, ordered report template definition.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.data_sha256 IS DISTINCT FROM
            encode(sha256(convert_to(catalog_template_canonical(body), 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'The report template checksum must match the frozen definition.'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.is_active THEN
        -- The service already holds these rows in this order. A retirement keeps the
        -- complete prior snapshot and needs no live lookup.
        PERFORM id FROM catalog_casetype WHERE id IN (
            SELECT (entry->>'id')::bigint FROM jsonb_array_elements(body->'case_types') entry
        ) ORDER BY id FOR SHARE;
        PERFORM id FROM catalog_procedure WHERE id IN (
            SELECT (entry->>'id')::bigint FROM jsonb_array_elements(body->'procedures') entry
        ) ORDER BY id FOR SHARE;
        IF catalog_template_scope_current(body) IS NOT TRUE THEN
            RAISE EXCEPTION 'Review the current, active case types and procedures.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    SELECT * INTO parent FROM catalog_reporttemplate WHERE id = NEW.template_id FOR UPDATE;
    SELECT * INTO audit FROM core_auditevent WHERE id = NEW.audit_event_id;
    IF NEW.sequence > 1 THEN
        SELECT * INTO previous FROM catalog_reporttemplaterevision
            WHERE template_id = NEW.template_id AND sequence = NEW.sequence - 1;
        SELECT a.after INTO prior_event FROM core_auditevent a WHERE a.id = previous.audit_event_id;
    END IF;
    IF parent.id IS NULL OR prior_event IS NULL OR audit.id IS NULL
        OR (NEW.sequence, NEW.code, NEW.name, NEW.is_active)
            IS DISTINCT FROM (parent.revision, parent.code, parent.name, parent.is_active)
        OR audit.object_type <> 'catalog.reporttemplate' OR audit.object_id <> parent.id::text
        OR audit.action <> (CASE WHEN NEW.sequence = 1 THEN 'reporttemplate.created'
                               ELSE 'reporttemplate.updated' END)
        OR NOT catalog_gynecology_member(NEW.created_by_id, ARRAY['admin', 'supervisor'])
        OR audit.actor_id IS DISTINCT FROM NEW.created_by_id
        OR NEW.created_at < previous.created_at OR NEW.created_at > statement_timestamp()
        OR NEW.created_at < transaction_timestamp()
        OR audit.occurred_at IS DISTINCT FROM NEW.created_at
        OR audit.reason IS DISTINCT FROM NEW.reason
        OR (NEW.sequence > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
        OR audit.before::text IS DISTINCT FROM prior_event::text
        OR audit.after::text IS DISTINCT FROM (to_jsonb(parent)
            || jsonb_build_object('data_sha256', NEW.data_sha256))::text
        OR previous.data = body
        OR (NOT NEW.is_active AND (previous.is_active IS NOT TRUE
            OR (previous.data - 'is_active')::text <> (body - 'is_active')::text)) THEN
        RAISE EXCEPTION 'The changed report template, version, reason and attributed history must agree.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Save a valid report template definition and scope.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER catalog_reporttemplate_identity BEFORE UPDATE OF id, code ON catalog_reporttemplate
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('report template');
CREATE TRIGGER catalog_reporttemplate_kept BEFORE DELETE ON catalog_reporttemplate
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('report template');
CREATE TRIGGER catalog_reporttemplate_step BEFORE INSERT OR UPDATE ON catalog_reporttemplate
    FOR EACH ROW EXECUTE FUNCTION catalog_template_step();
CREATE CONSTRAINT TRIGGER catalog_reporttemplate_frozen AFTER INSERT OR UPDATE ON catalog_reporttemplate
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION catalog_template_is_frozen();
CREATE TRIGGER catalog_reporttemplate_agrees BEFORE INSERT ON catalog_reporttemplaterevision
    FOR EACH ROW EXECUTE FUNCTION catalog_template_agrees();
CREATE TRIGGER catalog_reporttemplate_history BEFORE UPDATE OR DELETE ON catalog_reporttemplaterevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

DROP_RULES = """
DROP TRIGGER catalog_reporttemplate_history ON catalog_reporttemplaterevision;
DROP TRIGGER catalog_reporttemplate_agrees ON catalog_reporttemplaterevision;
DROP TRIGGER catalog_reporttemplate_frozen ON catalog_reporttemplate;
DROP TRIGGER catalog_reporttemplate_step ON catalog_reporttemplate;
DROP TRIGGER catalog_reporttemplate_kept ON catalog_reporttemplate;
DROP TRIGGER catalog_reporttemplate_identity ON catalog_reporttemplate;
DROP FUNCTION catalog_template_agrees();
DROP FUNCTION catalog_template_is_frozen();
DROP FUNCTION catalog_template_step();
DROP FUNCTION catalog_template_sections_valid(jsonb);
DROP FUNCTION catalog_template_text(jsonb, integer, boolean);
DROP FUNCTION catalog_template_scope_current(jsonb);
DROP FUNCTION catalog_template_canonical(jsonb);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying catalog.0010 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE catalog_reporttemplate, catalog_reporttemplaterevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM catalog_reporttemplate)
        OR EXISTS (SELECT FROM catalog_reporttemplaterevision)
        OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'catalog.reporttemplate') THEN
        RAISE EXCEPTION 'Refusing to unapply catalog.0010 while report template history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0009_gynecology_unsatisfactory"),
        ("core", "0010_audit_event_database_clock"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReportTemplate",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        error_messages={
                            "unique": "Another report template already uses this code."
                        },
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example DEMO.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The name staff see. Leave out patient details.", max_length=120
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="reporttemplate_active_name",
                        violation_error_message="Another active report template already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="reporttemplate_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="reporttemplate_name"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ReportTemplateRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=120)),
                ("is_active", models.BooleanField()),
                ("created_at", models.DateTimeField()),
                ("reason", models.TextField(blank=True)),
                ("data", models.JSONField()),
                ("data_sha256", models.CharField(max_length=64)),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "template",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="catalog.reporttemplate",
                    ),
                ),
            ],
            options={
                "ordering": ["template_id", "-sequence"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("template", "sequence"), name="reporttemplate_revision_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("data_sha256__regex", "^[0-9a-f]{64}$")),
                        name="reporttemplate_sha256",
                    ),
                ],
            },
        ),
        migrations.RunSQL(TEMPLATE_RULES, DROP_RULES),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
