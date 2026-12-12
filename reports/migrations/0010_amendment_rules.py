"""An amendment signs one saved proposal against the last corrected shared fields.

Keep the version, file, sign-off, delivery and clock checks. Reuse the frozen
definitions in 0008 to extend the meaning, reservation and destination checks and
to restore the exact previous rules on reversal. No earlier document is rebuilt.
"""

from importlib import import_module
from itertools import groupby
from sys import maxunicode
from unicodedata import normalize

from django.db import migrations, models

ADDITIONS = import_module("reports.migrations.0008_report_addenda")
SCHEMA = import_module("reports.migrations.0009_amendments")
REVERSE_GUARD = SCHEMA.REVERSE_GUARD.replace("reports.0009", "reports.0010")

RELEASE = ADDITIONS.RULES % {
    "meaning": "WHEN 'addendum' THEN 'addendum_signed' WHEN 'amendment' THEN 'amendment_signed'",
    "label": "WHEN 'addendum' THEN 'Addendum signed' WHEN 'amendment' THEN 'Amendment signed'",
    "reserved": ", 'addendum_signed', 'amendment_signed'",
    "selection": "v.kind = 'original' AND",
    "inheritance": ADDITIONS.INHERIT.replace(
        "v.kind = 'addendum'", "v.kind IN ('addendum', 'amendment')"
    ),
}


def install_identifier_rule(apps, schema_editor):
    """Freeze the characters contributing to clients.models.identifier_key.

    PostgreSQL's [:alnum:] varies by locale and can exclude whole numeral systems.
    Build the ranges once at migration time, using the writer's Unicode rules.
    """

    def contributes(char):
        folded = normalize("NFKC", char).casefold()
        return any(map(str.isalnum, normalize("NFKC", folded)))

    ranges = []
    for included, chars in groupby(map(chr, range(maxunicode + 1)), contributes):
        if included:
            span = "".join(chars)
            ranges.append(f"{span[0]}-{span[-1]}")
    schema_editor.execute(
        """CREATE FUNCTION reports_identifier_has_key(value text) RETURNS boolean AS $$
            SELECT value COLLATE "C" ~ %s
        $$ LANGUAGE sql IMMUTABLE;""",
        ["[" + "".join(ranges) + "]"],
    )


def remove_identifier_rule(apps, schema_editor):
    schema_editor.execute("DROP FUNCTION reports_identifier_has_key(text)")


# The application and the database derive paths from the frozen groups and part
# letters. Checking a new version against this result protects every other field,
# including optional sections already present in an older format.
CORRECTIONS = r"""
CREATE FUNCTION reports_shared_source(report_key bigint) RETURNS bigint AS $$
    SELECT id FROM reports_reportversion
    WHERE report_id = report_key AND kind IN ('original', 'amendment')
    ORDER BY sequence DESC LIMIT 1;
$$ LANGUAGE sql;

CREATE FUNCTION reports_corrected_fields(
    source jsonb, proposed jsonb, changes jsonb,
    collection_zone text DEFAULT NULL, collection_instant timestamptz DEFAULT NULL
)
RETURNS jsonb AS $$
DECLARE
    corrected jsonb := source - ARRAY['version', 'signature', 'addition', 'amendment'];
    item record;
    entered text;
    replacement jsonb;
    names text[] := ARRAY[]::text[];
    received text;
    collected date;
    reading timestamp;
    identity_changed boolean := proposed ?| ARRAY[
        'family_name', 'given_names', 'identifier_scheme', 'identifier_issuer', 'identifier_value'
    ];
    ident jsonb;
    blank constant jsonb := '{"scheme":"","issuer":"","value":""}';
BEGIN
    IF jsonb_typeof(proposed) IS DISTINCT FROM 'object' OR proposed = '{}'::jsonb
        OR jsonb_typeof(changes) IS DISTINCT FROM 'array'
        OR jsonb_typeof(source -> 'diagnoses') IS DISTINCT FROM 'array'
        OR jsonb_typeof(source -> 'parts') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'An amendment must specify changes to printed fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
    END IF;
    IF identity_changed AND corrected #> '{patient,identifier}' = 'null'::jsonb THEN
        corrected := jsonb_set(corrected, '{patient,identifier}', blank);
    END IF;
    FOR item IN
        SELECT * FROM (
            SELECT 1 AS section, d.ord AS position, k.col,
                k.field || ':' || g.letters AS selector,
                k.label || ' (' || replace(g.letters, ',', ', ') || ')' AS label,
                ARRAY['diagnoses', (d.ord - 1)::text, k.field] AS path,
                4000 AS maximum, k.field = 'diagnosis' AS required
            FROM jsonb_array_elements(source -> 'diagnoses') WITH ORDINALITY d(body, ord)
            CROSS JOIN LATERAL (
                SELECT string_agg(letter, ',' ORDER BY pos) AS letters
                FROM jsonb_array_elements_text(d.body -> 'parts') WITH ORDINALITY p(letter, pos)
            ) g
            CROSS JOIN (VALUES (1, 'diagnosis', 'Diagnosis'), (2, 'comment', 'Comment'))
                AS k(col, field, label)
            UNION ALL
            SELECT 2, p.ord, 1, 'site:' || (p.body ->> 'designator'),
                'Site (' || (p.body ->> 'designator') || ')',
                ARRAY['parts', (p.ord - 1)::text, 'site'], 200, true
            FROM jsonb_array_elements(source -> 'parts') WITH ORDINALITY p(body, ord)
            UNION ALL
            SELECT 3, 1, * FROM (VALUES
                (1, 'collected_on', 'Collection date', ARRAY['case','collected_on'], 10, true),
                (2, 'collected_time', 'Collection time', ARRAY['case','collected_time'], 5, false),
                (3, 'clinical_history', 'Clinical history',
                    ARRAY['case','clinical_history'], 4000, false),
                (4, 'family_name', 'Family name', ARRAY['patient','family_name'], 80, false),
                (5, 'given_names', 'Given names', ARRAY['patient','given_names'], 120, false),
                (6, 'identifier_scheme', 'Identifier scheme',
                    ARRAY['patient','identifier','scheme'], 120, false),
                (7, 'identifier_issuer', 'Identifier issuer',
                    ARRAY['patient','identifier','issuer'], 120, false),
                (8, 'identifier_value', 'Identifier',
                    ARRAY['patient','identifier','value'], 60, false)
            ) AS fixed_fields
        ) AS candidate
        WHERE proposed ? candidate.selector ORDER BY section, position, col
    LOOP
        entered := proposed ->> item.selector;
        IF jsonb_typeof(proposed -> item.selector) IS DISTINCT FROM 'string'
            OR length(entered) > item.maximum OR entered ~ E'\r'
            OR (item.required AND entered = '')
            OR normalize(entered, NFKC) ~ '^\s|\s$'
            OR (item.section <> 1 AND item.selector <> 'clinical_history' AND entered ~ E'\n')
        THEN
            RAISE EXCEPTION 'Use valid text for each selected report field.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
        replacement := to_jsonb(entered);
        IF item.selector = 'collected_time' THEN
            IF entered = '' THEN
                replacement := 'null'::jsonb;
            ELSIF entered ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$' THEN
                replacement := to_jsonb(entered || ':00');
            ELSE
                RAISE EXCEPTION 'Use a valid collection time.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
            END IF;
        END IF;
        IF (corrected #> item.path) IS NULL OR (corrected #> item.path) = replacement THEN
            RAISE EXCEPTION 'A selected amendment field must change.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
        corrected := jsonb_set(corrected, item.path, replacement, false);
        names := array_append(names, item.label);
    END LOOP;
    IF cardinality(names) <> (SELECT count(*) FROM jsonb_object_keys(proposed))
        OR to_jsonb(names) IS DISTINCT FROM changes THEN
        RAISE EXCEPTION 'Select existing fields and list exactly the changes in report order.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
    END IF;
    -- Check the resulting pair, including either unchanged half. The receipt has its
    -- original date and offset. The proposed clock belongs to the zone used on save.
    IF proposed ?| ARRAY['collected_on', 'collected_time'] THEN
        received := source #>> '{case,received_at}';
        IF received IS NULL OR coalesce(corrected #>> '{case,collected_on}', '')
            !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' THEN
            RAISE EXCEPTION 'Use a valid collection date and receipt.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
        collected := (corrected #>> '{case,collected_on}')::date;
        IF collected > left(received, 10)::date THEN
            RAISE EXCEPTION 'Use a collection date no later than receipt.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
        reading := collected + (corrected #>> '{case,collected_time}')::time;
        IF reading IS NOT NULL AND (
            -- Request the zone file even when its name also denotes a fixed abbreviation.
            collection_instant AT TIME ZONE (':' || collection_zone) IS DISTINCT FROM reading
            OR collection_instant > received::timestamptz
        ) THEN
            RAISE EXCEPTION 'Use a real collection time no later than receipt.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
    END IF;
    IF reading IS NULL AND (collection_zone IS NOT NULL OR collection_instant IS NOT NULL) THEN
        RAISE EXCEPTION 'Only a timed collection correction has a zone and instant.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
    END IF;
    IF identity_changed THEN
        ident := corrected #> '{patient,identifier}';
        IF ident = blank THEN
            corrected := jsonb_set(corrected, '{patient,identifier}', 'null'::jsonb);
            IF coalesce(corrected #>> '{patient,family_name}', '') = '' THEN
                RAISE EXCEPTION 'Keep a family name or an identifier.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
            END IF;
        ELSIF coalesce(ident ->> 'scheme', '') = ''
            OR NOT reports_identifier_has_key(coalesce(ident ->> 'value', '')) THEN
            RAISE EXCEPTION 'A printed identifier needs its scheme and a letter or digit.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
        END IF;
    END IF;
    RETURN corrected;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'The correction must match valid printed fields.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_corrected_fields';
END;
$$ LANGUAGE plpgsql;
"""

DRAFTS = r"""
-- The case lock serializes openings, revisions and issue. Read the current
-- replacement and latest sequence in fresh statements after acquiring the lock.
CREATE FUNCTION reports_amendable_target(target_key bigint) RETURNS bigint AS $$
DECLARE
    report_key bigint;
BEGIN
    SELECT r.id INTO report_key
    FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
    JOIN cases_case c ON c.id = r.case_id
    WHERE v.id = target_key AND c.cancelled_at IS NULL FOR UPDATE OF c;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM reports_reportversion WHERE replaces_id = target_key
    ) THEN
        RAISE EXCEPTION 'Choose an unreplaced signed version.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_amendable_target';
    END IF;
    RETURN report_key;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION reports_amendment_starts() RETURNS trigger AS $$
DECLARE
    report_key bigint;
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    report_key := reports_amendable_target(NEW.target_id);
    IF NEW.opened_at > statement_timestamp() OR NEW.opened_at < (
        SELECT max(signed_at) FROM reports_reportversion WHERE report_id = report_key
    ) THEN
        RAISE EXCEPTION 'Open an amendment after issue, no later than the database clock.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_amendment_starts BEFORE INSERT ON reports_amendmentdraft
    FOR EACH ROW EXECUTE FUNCTION reports_amendment_starts();

CREATE FUNCTION reports_amendment_has_revision() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM reports_amendmentrevision WHERE draft_id = NEW.id AND revision = 1
    ) THEN
        RAISE EXCEPTION 'Open an amendment together with its reason and category.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER reports_amendment_has_revision AFTER INSERT ON reports_amendmentdraft
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION reports_amendment_has_revision();

CREATE FUNCTION reports_amendment_revision_valid() RETURNS trigger AS $$
DECLARE
    draft reports_amendmentdraft;
    previous reports_amendmentrevision;
    report_key bigint;
    source jsonb;
BEGIN
    PERFORM reports_require_read_committed(TG_NAME);
    PERFORM 1 FROM reports_amendmentcategory
        WHERE id = NEW.category_id AND revision = NEW.category_revision AND is_active
            AND code = NEW.category_code AND name = NEW.category_name FOR SHARE;
    IF NOT FOUND OR length(NEW.reason) > 2000 OR normalize(NEW.reason, NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Keep a reason and the active category as selected.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT * INTO draft FROM reports_amendmentdraft WHERE id = NEW.draft_id;
    report_key := reports_amendable_target(draft.target_id);
    PERFORM 1 FROM reports_amendmentdraft WHERE id = draft.id FOR UPDATE;
    SELECT * INTO previous FROM reports_amendmentrevision
        WHERE draft_id = draft.id ORDER BY revision DESC LIMIT 1;
    IF NEW.saved_by_id <> draft.opened_by_id
        OR NEW.revision <> coalesce(previous.revision, 0) + 1
        OR NEW.source_id IS DISTINCT FROM reports_shared_source(report_key)
        OR NEW.saved_at > statement_timestamp()
        OR NEW.saved_at < greatest(previous.saved_at, draft.opened_at,
            (SELECT max(signed_at) FROM reports_reportversion WHERE report_id = report_key))
        OR NEW.has_identity IS DISTINCT FROM (NEW.amendment_values ?| ARRAY[
            'family_name', 'given_names', 'identifier_scheme', 'identifier_issuer',
            'identifier_value'
        ]) THEN
        RAISE EXCEPTION 'Save the next revision as the opener against the latest corrected fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.revision = 1 THEN
        IF NEW.saved_at <> draft.opened_at OR NEW.amendment_values <> '{}'::jsonb
            OR NEW.collection_zone IS NOT NULL OR NEW.collection_instant IS NOT NULL
            OR NEW.changes <> '[]'::jsonb THEN
            RAISE EXCEPTION 'The opening revision records only the reason and category.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSE
        IF (NEW.source_id, NEW.category_id, NEW.category_revision, NEW.reason, NEW.amendment_values)
            = (previous.source_id, previous.category_id, previous.category_revision,
               previous.reason, previous.amendment_values) THEN
            RAISE EXCEPTION 'This revision changes nothing.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        SELECT content::jsonb INTO source FROM reports_reportversion WHERE id = NEW.source_id;
        PERFORM reports_corrected_fields(source, NEW.amendment_values, NEW.changes,
            NEW.collection_zone, NEW.collection_instant);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_amendment_revision_valid BEFORE INSERT ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION reports_amendment_revision_valid();
"""

ISSUE = r"""
-- 0003 has already taken the case lock and 0008 has checked the sign-off.
-- Only an amendment replaces. An addition keeps the current shared fields
-- even when its direct target is an older addendum.
CREATE OR REPLACE FUNCTION reports_reportversion_supplements() RETURNS trigger AS $$
DECLARE
    document jsonb := NEW.content::jsonb;
    addition jsonb := document -> 'addition';
    explanation text := addition ->> 'text';
    results text := addition ->> 'results';
    changes text[] := ARRAY['Addendum text'];
    target reports_reportversion;
    source reports_reportversion;
    frozen jsonb;
    corrected jsonb;
    draft reports_amendmentdraft;
    head reports_amendmentrevision;
    prior jsonb;
    preserved jsonb;
BEGIN
    IF NEW.kind = 'original' THEN
        IF NEW.supplements_id IS NOT NULL OR NEW.replaces_id IS NOT NULL
            OR document ?| ARRAY['addition', 'amendment'] THEN
            RAISE EXCEPTION 'An original report cannot supplement or replace another version.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO target FROM reports_reportversion
        WHERE id = coalesce(NEW.supplements_id, NEW.replaces_id)
            AND report_id = NEW.report_id AND sequence < NEW.sequence;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM reports_reportversion WHERE replaces_id = target.id) THEN
        RAISE EXCEPTION 'Choose an unreplaced earlier version of the same report.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT * INTO source FROM reports_reportversion WHERE id = reports_shared_source(NEW.report_id);
    frozen := source.content::jsonb;
    IF NOT (NEW.content IS JSON OBJECT WITH UNIQUE KEYS)
        OR jsonb_typeof(document -> 'signature') IS DISTINCT FROM 'object'
        OR jsonb_typeof(document #> '{signature,signer}') IS DISTINCT FROM 'object'
        OR reports_json_keys(NEW.content::json -> 'signature')
            IS DISTINCT FROM ARRAY['meaning', 'signed_at', 'signer']
        OR reports_json_keys(NEW.content::json #> '{signature,signer}')
            IS DISTINCT FROM ARRAY['id', 'name']
        OR NEW.content::json #>> '{version,sequence}' IS DISTINCT FROM NEW.sequence::text
        OR NEW.content::json #>> '{signature,signer,id}' IS DISTINCT FROM NEW.signed_by_id::text THEN
        RAISE EXCEPTION 'Keep exactly the version and signature fields of this issue.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.kind = 'addendum' THEN
        IF results <> '' THEN
            changes := array_append(changes, 'Further-work results');
        END IF;
        IF explanation IS NULL OR length(explanation) > 10000
            OR normalize(explanation, NFKC) !~ '\S'
            OR results IS NULL OR length(results) > 10000
            OR (results <> '' AND normalize(results, NFKC) !~ '\S')
            OR addition IS DISTINCT FROM jsonb_build_object(
                'target', target.number,
                'original', jsonb_build_object(
                    'version', frozen -> 'version', 'signature', frozen -> 'signature'),
                'text', explanation, 'results', results, 'changes', changes
            ) THEN
            RAISE EXCEPTION 'Keep the target, attribution, addendum text and exact change list.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF (document - ARRAY['signature', 'version', 'addition']) IS DISTINCT FROM
            (frozen - ARRAY['signature', 'version', 'amendment']) THEN
            RAISE EXCEPTION 'Keep the original findings and details with any signed corrections.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        RETURN NEW;
    END IF;
    SELECT * INTO draft FROM reports_amendmentdraft
        WHERE target_id = target.id AND opened_by_id = NEW.signed_by_id FOR UPDATE;
    SELECT * INTO head FROM reports_amendmentrevision
        WHERE draft_id = draft.id ORDER BY revision DESC LIMIT 1;
    IF head.id IS NULL OR head.revision < 2 OR head.id IS DISTINCT FROM NEW.amendment_revision_id
        OR head.saved_by_id <> NEW.signed_by_id OR head.saved_at > NEW.signed_at
        OR head.source_id IS DISTINCT FROM source.id THEN
        RAISE EXCEPTION 'Sign your own latest revision against the current shared fields.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM 1 FROM reports_amendmentcategory
        WHERE id = head.category_id AND is_active AND revision = head.category_revision
            AND name = head.category_name AND code = head.category_code FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'The category must still be active and unchanged.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    corrected := reports_corrected_fields(frozen, head.amendment_values, head.changes,
        head.collection_zone, head.collection_instant);
    prior := target.content::jsonb;
    IF target.kind = 'addendum' THEN
        preserved := jsonb_build_object(
            'version', prior -> 'version', 'signature', prior -> 'signature',
            'target', prior #> '{addition,target}', 'text', prior #> '{addition,text}',
            'results', prior #> '{addition,results}'
        );
    ELSIF target.kind = 'amendment' THEN
        preserved := prior #> '{amendment,preserved}';
    END IF;
    IF document -> 'amendment' IS DISTINCT FROM jsonb_build_object(
            'target', target.number, 'source', source.number,
            'category', jsonb_build_object(
                'id', head.category_id, 'revision', head.category_revision,
                'code', head.category_code, 'name', head.category_name
            ),
            'reason', head.reason, 'changes', head.changes, 'preserved', preserved
        )
        OR (document - ARRAY['signature', 'version', 'amendment']) IS DISTINCT FROM corrected
        OR NEW.content::json #>> '{amendment,category,id}' <> head.category_id::text
        OR NEW.content::json #>> '{amendment,category,revision}' <> head.category_revision::text
    THEN
        RAISE EXCEPTION 'Issue exactly the reviewed correction and preserve the targeted addition.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

DROP = """
DROP TRIGGER reports_reportversion_supplements ON reports_reportversion;
DROP FUNCTION reports_reportversion_supplements();
DROP TRIGGER reports_amendment_revision_valid ON reports_amendmentrevision;
DROP FUNCTION reports_amendment_revision_valid();
DROP TRIGGER reports_amendment_has_revision ON reports_amendmentdraft;
DROP FUNCTION reports_amendment_has_revision();
DROP TRIGGER reports_amendment_starts ON reports_amendmentdraft;
DROP FUNCTION reports_amendment_starts();
DROP FUNCTION reports_amendable_target(bigint);
DROP FUNCTION reports_corrected_fields(jsonb, jsonb, jsonb, text, timestamptz);
DROP FUNCTION reports_shared_source(bigint);
"""


class Migration(migrations.Migration):
    dependencies = [("reports", "0009_amendments")]
    operations = [
        migrations.AddField(
            model_name="amendmentrevision",
            name="collection_zone",
            field=models.CharField(editable=False, max_length=64, null=True),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="collection_instant",
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AlterModelOptions(
            name="amendmentrevision",
            options={
                "base_manager_name": "objects",
                "default_permissions": (),
                "ordering": ["draft_id", "revision"],
            },
        ),
        migrations.AlterModelOptions(
            name="reportversion",
            options={
                "base_manager_name": "objects",
                "default_permissions": (),
                "ordering": ["report", "sequence"],
            },
        ),
        migrations.RunPython(install_identifier_rule, remove_identifier_rule),
        migrations.RunSQL(RELEASE + CORRECTIONS + DRAFTS + ISSUE, DROP + ADDITIONS.CREATE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
