"""A send-out has one local addendum. Only its own replacements can correct it.

Require the exact original and dispatch revision on the new issue or correction.
Refer to the immutable source locations in order. Earlier versions, including
the preserved original addition, never depend on today's file eligibility.
"""

from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models

MARKERS = import_module("reports.migrations.0015_marker_results")

PROJECTION = r"""
CREATE FUNCTION reports_referral_section(value jsonb) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN value IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('referral', value) END;
$$;

-- As in further_work_staff, require the actual Pathologist role, its sign-out
-- permission, and the explicit patient permission, including direct grant ends.
CREATE FUNCTION reports_referral_author(person bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT further_work_staff(person, false, true) AND EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts' AND p.codename = 'view_patient_information'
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

-- Both callers already hold the case at READ COMMITTED. Serialize with source
-- intake, patient review and withdrawal, then read the latest evidence afresh.
CREATE FUNCTION reports_referral_projection(
    report_key bigint, source_key bigint, revision_key bigint, withdrawal_key bigint,
    author bigint, at_time timestamptz
) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    request bigint;
    original referrals_source;
    revision referrals_dispatchrevision;
    withdrawal referrals_sourcewithdrawal;
    places jsonb;
BEGIN
    SELECT d.id INTO request FROM referrals_dispatch d
        JOIN referrals_source s ON s.dispatch_id = d.id
        JOIN reports_report r ON r.case_id = d.case_id
        WHERE r.id = report_key AND s.id = source_key FOR UPDATE OF d;
    IF NOT FOUND OR NOT reports_referral_author(author) THEN
        RAISE EXCEPTION 'Review the original for this case with the required permissions.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_referral_projection';
    END IF;
    SELECT * INTO original FROM referrals_source WHERE dispatch_id = request
        ORDER BY sequence DESC LIMIT 1 FOR UPDATE;
    PERFORM FROM attachments_attachment WHERE owner_type = 'referrals.source'
        AND owner_id = original.id::text FOR UPDATE;
    SELECT * INTO revision FROM referrals_dispatchrevision WHERE dispatch_id = request
        ORDER BY sequence DESC LIMIT 1;
    SELECT * INTO withdrawal FROM referrals_sourcewithdrawal WHERE source_id = original.id;
    IF source_key IS DISTINCT FROM original.id OR revision_key IS DISTINCT FROM revision.id
       OR withdrawal_key IS DISTINCT FROM withdrawal.id
       OR at_time < greatest(original.recorded_at, revision.recorded_at, withdrawal.recorded_at,
           (SELECT max(recorded_at) FROM referrals_sourcereview WHERE source_id = source_key))
       OR NOT referrals_source_verified(source_key)
       OR NOT (CASE WHEN withdrawal_key IS NULL THEN referrals_source_ready(source_key)
                    ELSE referrals_source_withdrawn(source_key) END)
    THEN
        RAISE EXCEPTION 'Check the current original, its patient and the send-out test.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_referral_projection';
    END IF;
    SELECT jsonb_agg(jsonb_build_object('name', r.name, 'address', r.address) ORDER BY l.position)
        INTO places FROM referrals_sourcelocation l
        JOIN referrals_laboratoryrevision r ON r.id = l.laboratory_revision_id
        WHERE l.source_id = source_key;
    IF jsonb_array_length(places) IS DISTINCT FROM original.location_count THEN
        RAISE EXCEPTION 'Retain every performing location.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_referral_projection';
    END IF;
    RETURN jsonb_build_object('test', revision.test, 'locations', places);
END;
$$;

CREATE FUNCTION reports_reportversion_referral() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    document jsonb := NEW.content::jsonb;
    copied json;
    current_target bigint;
    original referrals_source;
    projection jsonb;
BEGIN
    IF document ? 'referral' OR (NEW.referral_source_id IS NULL AND (
        NEW.referral_dispatch_revision_id IS NOT NULL
        OR document #> '{addition,referral}' IS NOT NULL
    )) THEN
        RAISE EXCEPTION 'Only a linked send-out summary names an original.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    -- The supplement rules compare the complete attribution as jsonb. That
    -- treats 2.0 and 2e0 as 2, so also inspect the original integer tokens.
    IF NEW.referral_source_id IS NOT NULL THEN
        copied := NEW.content::json #> '{addition,original}';
    ELSIF document #> '{amendment,preserved,referral}' IS NOT NULL THEN
        copied := NEW.content::json #> '{amendment,preserved}';
    END IF;
    IF copied IS NOT NULL AND (
        (copied #> '{version,sequence}')::text !~ '^[1-9][0-9]*$'
        OR (copied #> '{signature,signer,id}')::text !~ '^(0|-?[1-9][0-9]*)$'
    ) THEN
        RAISE EXCEPTION 'Keep the copied version sequence and signer ID as integers.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.referral_source_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.kind <> 'addendum' OR NEW.further_completion_id IS NOT NULL
        OR document #>> '{addition,results}' IS DISTINCT FROM ''
        OR document #>> '{addition,text}' ~ E'\r'
        OR normalize(document #>> '{addition,text}', NFKC) ~ '^\s|\s$' THEN
        RAISE EXCEPTION 'Use the local summary alone for the send-out.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    projection := reports_referral_projection(
        NEW.report_id, NEW.referral_source_id, NEW.referral_dispatch_revision_id,
        NULL, NEW.signed_by_id, NEW.signed_at
    );
    SELECT * INTO original FROM referrals_source WHERE id = NEW.referral_source_id;
    -- The target at receipt (R1 if still unsigned) and its replacements only.
    WITH RECURSIVE chain(id) AS (
        SELECT id FROM reports_reportversion WHERE report_id = NEW.report_id
            AND (id = original.target_id OR (original.target_id IS NULL AND sequence = 1))
        UNION ALL
        SELECT v.id FROM reports_reportversion v JOIN chain ON v.replaces_id = chain.id
        WHERE v.report_id = NEW.report_id
    )
    SELECT id INTO current_target FROM chain
        WHERE NOT EXISTS (SELECT FROM reports_reportversion WHERE replaces_id = chain.id);
    IF current_target IS NULL OR NEW.supplements_id IS DISTINCT FROM current_target
        OR document #> '{addition,referral}' IS DISTINCT FROM projection
        OR EXISTS (
            SELECT FROM reports_reportversion v JOIN referrals_source s ON s.id = v.referral_source_id
            WHERE s.dispatch_id = original.dispatch_id
        ) THEN
        RAISE EXCEPTION 'Issue one reviewed summary against the current send-out target.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_reportversion_referral BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_referral();
"""

CORRECTIONS = r"""
ALTER FUNCTION reports_revision_fields(
    jsonb, bigint, reports_amendmentrevision, boolean, reports_reportversion
) RENAME TO reports_before_referral_fields;

CREATE FUNCTION reports_revision_fields(
    source jsonb, target_key bigint, proposal reports_amendmentrevision, saving boolean,
    issue reports_reportversion DEFAULT NULL
) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    target reports_reportversion;
    prior jsonb;
    correction jsonb;
    original jsonb;
    reviewed record;
    latest record;
    changed boolean;
    summary text := proposal.amendment_values ->> 'referral_summary';
    selected boolean := proposal.referral_source_id IS NOT NULL;
    position integer;
    corrected jsonb;
BEGIN
    SELECT * INTO target FROM reports_reportversion WHERE id = target_key;
    prior := target.content::jsonb;
    correction := prior #> '{amendment,referral}';
    original := coalesce(prior -> 'addition', prior #> '{amendment,preserved}');
    IF selected IS DISTINCT FROM (proposal.amendment_values ? 'referral_summary')
        OR selected IS DISTINCT FROM (proposal.referral_dispatch_revision_id IS NOT NULL)
        OR (NOT selected AND proposal.referral_withdrawal_id IS NOT NULL)
        OR (selected AND NOT coalesce(original ? 'referral', false)) THEN
        RAISE EXCEPTION 'Choose an original only to correct this send-out summary.'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
    END IF;

    IF original ? 'referral' THEN
        -- Follow only the target's replacement lineage. The shared source
        -- might have a different addition or none at all.
        WITH RECURSIVE chain AS (
            SELECT v.* FROM reports_reportversion v WHERE v.id = target_key
            UNION ALL
            SELECT v.* FROM reports_reportversion v JOIN chain c ON c.replaces_id = v.id
            WHERE v.report_id = target.report_id
        )
        SELECT s.dispatch_id, s.id AS source_id, a.referral_withdrawal_id AS withdrawal_id, r.test
            INTO reviewed FROM chain v
            LEFT JOIN reports_amendmentrevision a ON a.id = v.amendment_revision_id
            JOIN referrals_source s ON s.id = coalesce(v.referral_source_id, a.referral_source_id)
            JOIN referrals_dispatchrevision r ON r.id =
                coalesce(v.referral_dispatch_revision_id, a.referral_dispatch_revision_id)
            ORDER BY v.sequence DESC LIMIT 1;
        SELECT s.id AS source_id, w.id AS withdrawal_id, r.test INTO latest
            FROM referrals_source s
            JOIN referrals_dispatchrevision r ON r.dispatch_id = s.dispatch_id
            LEFT JOIN referrals_sourcewithdrawal w ON w.source_id = s.id
            WHERE s.dispatch_id = reviewed.dispatch_id
            ORDER BY s.sequence DESC, r.sequence DESC LIMIT 1;
        changed := (latest.source_id, latest.withdrawal_id, latest.test)
            IS DISTINCT FROM (reviewed.source_id, reviewed.withdrawal_id, reviewed.test);
        IF NOT FOUND OR (changed AND NOT selected) OR (selected AND (
            proposal.referral_source_id IS DISTINCT FROM latest.source_id
            OR proposal.referral_withdrawal_id IS DISTINCT FROM latest.withdrawal_id
        )) THEN
            RAISE EXCEPTION 'Explicitly review the current original or withdrawal for this summary.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
    END IF;

    IF selected THEN
        IF jsonb_typeof(proposal.amendment_values -> 'referral_summary') <> 'string'
            OR length(summary) > 10000 OR summary ~ E'\r'
            OR normalize(summary, NFKC) !~ '\S' OR normalize(summary, NFKC) ~ '^\s|\s$'
            OR (NOT changed AND summary = coalesce(correction ->> 'summary', original ->> 'text'))
        THEN
            RAISE EXCEPTION 'Enter a new local summary for the reviewed send-out.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        correction := reports_referral_projection(
            target.report_id, proposal.referral_source_id, proposal.referral_dispatch_revision_id,
            proposal.referral_withdrawal_id, proposal.saved_by_id, proposal.saved_at
        );
        IF NOT saving THEN
            correction := correction || jsonb_build_object(
                'summary', summary, 'withdrawn', proposal.referral_withdrawal_id IS NOT NULL,
                'corrected_in', issue.number,
                'recorder', issue.content::jsonb #>> '{signature,signer,name}',
                'recorded_at', to_char(issue.signed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')
            );
        END IF;
        -- The summary follows ordinary and marker edits, preceding the optional log.
        position := CASE WHEN proposal.changes ->> -1 = 'Printed call log' THEN -2 ELSE -1 END;
        IF proposal.changes ->> position IS DISTINCT FROM 'Send-out summary' THEN
            RAISE EXCEPTION 'List each changed report section in order.'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
        END IF;
        proposal.changes := proposal.changes - position;
        proposal.amendment_values := proposal.amendment_values - 'referral_summary';
    END IF;

    IF selected AND proposal.changes = '[]'::jsonb AND proposal.amendment_values = '{}'::jsonb
        AND jsonb_typeof(source -> 'diagnoses') = 'array'
        AND jsonb_typeof(source -> 'parts') = 'array'
        AND proposal.collection_zone IS NULL AND proposal.collection_instant IS NULL THEN
        corrected := source - ARRAY['version', 'signature', 'addition', 'amendment', 'call_log'];
    ELSE
        corrected := reports_before_referral_fields(source, target_key, proposal, saving, issue);
    END IF;
    IF NOT saving AND correction IS NOT NULL THEN
        corrected := corrected || jsonb_build_object('amendment',
            coalesce(corrected -> 'amendment', '{}'::jsonb) || reports_referral_section(correction));
    END IF;
    RETURN corrected;
EXCEPTION WHEN data_exception THEN
    RAISE EXCEPTION 'Keep the reviewed changes and their evidence together.'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'reports_revision_fields';
END;
$$;
"""

# The opening records only a reason and category. A later revision can reapply
# the same wording to a newly received original after explicit review.
SAVE = MARKERS.CALLS.SAVE.replace(
    "IF NEW.saved_at <> draft.opened_at",
    """IF NEW.referral_source_id IS NOT NULL OR NEW.referral_dispatch_revision_id IS NOT NULL
            OR NEW.referral_withdrawal_id IS NOT NULL OR NEW.saved_at <> draft.opened_at""",
).replace(
    "previous.amendment_values, previous.changes) THEN",
    """previous.amendment_values, previous.changes)
           AND (NEW.referral_source_id, NEW.referral_dispatch_revision_id, NEW.referral_withdrawal_id)
            IS NOT DISTINCT FROM (previous.referral_source_id, previous.referral_dispatch_revision_id,
                                  previous.referral_withdrawal_id) THEN""",
)

# Retain the exact history, marker, contact, identity and call-log checks in
# the existing release rules. No source evidence belongs to shared findings.
ISSUE = (
    MARKERS.ISSUE.replace(
        "IF explanation IS NULL",
        """IF NEW.referral_source_id IS NOT NULL THEN
            changes := ARRAY['Send-out summary'];
        END IF;
        IF explanation IS NULL""",
    )
    .replace(
        "reports_marker_section(addition -> 'markers') THEN",
        """reports_marker_section(addition -> 'markers')
                || reports_referral_section(addition -> 'referral') THEN""",
    )
    .replace(
        "reports_marker_section(prior #> '{addition,markers}');",
        """reports_marker_section(prior #> '{addition,markers}')
            || reports_referral_section(prior #> '{addition,referral}');""",
    )
    .replace(
        "reports_marker_section(corrected #> '{amendment,markers}')",
        """reports_marker_section(corrected #> '{amendment,markers}')
            || reports_referral_section(corrected #> '{amendment,referral}')""",
    )
)

DROP = """
DROP TRIGGER reports_reportversion_referral ON reports_reportversion;
DROP FUNCTION reports_reportversion_referral();
DROP FUNCTION reports_revision_fields(jsonb, bigint, reports_amendmentrevision, boolean, reports_reportversion);
ALTER FUNCTION reports_before_referral_fields(
    jsonb, bigint, reports_amendmentrevision, boolean, reports_reportversion
) RENAME TO reports_revision_fields;
DROP FUNCTION reports_referral_projection(bigint, bigint, bigint, bigint, bigint, timestamptz);
DROP FUNCTION reports_referral_author(bigint);
DROP FUNCTION reports_referral_section(jsonb);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportversion WHERE referral_source_id IS NOT NULL
              OR content::jsonb #> '{addition,referral}' IS NOT NULL
              OR content::jsonb #> '{amendment,preserved,referral}' IS NOT NULL
              OR content::jsonb #> '{amendment,referral}' IS NOT NULL)
       OR EXISTS (SELECT FROM reports_amendmentrevision WHERE referral_source_id IS NOT NULL
              OR amendment_values ? 'referral_summary') THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0017 with send-out summaries or corrections.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("referrals", "0004_sources"),
        ("reports", "0016_join_marker_results_and_named_collection_times"),
    ]

    operations = [
        migrations.AddField(
            model_name="amendmentrevision",
            name="referral_dispatch_revision",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="referrals.dispatchrevision",
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="referral_source",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="referrals.source",
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="referral_withdrawal",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="referrals.sourcewithdrawal",
            ),
        ),
        migrations.AddField(
            model_name="reportversion",
            name="referral_dispatch_revision",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="referrals.dispatchrevision",
            ),
        ),
        migrations.AddField(
            model_name="reportversion",
            name="referral_source",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="issued_version",
                to="referrals.source",
            ),
        ),
        migrations.RunSQL(
            PROJECTION + CORRECTIONS + SAVE + ISSUE, MARKERS.ISSUE + DROP + MARKERS.CALLS.SAVE
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
