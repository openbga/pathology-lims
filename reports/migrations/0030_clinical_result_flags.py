"""Flag a clinical result that needs a call, and record the call (reports.calls).

A flag can name one recorded clinical result. Staff who hold Can record clinical results or Can
review clinical results, and pathologists who hold Can sign out cases, add and retract such a flag
at any stage of a clinical case, and record, correct and void its communications. The result is
the latest of an open order on a specimen that is not rejected, with no other current flag, and
the flag's text is the test and the specimen, so it never holds a value. Flags in words, and every
other kind of case, keep the rules of 0012.

Unapplying is refused while a clinical result is flagged.
"""

from importlib import import_module

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

REMOTE = import_module("reports.migrations.0026_remote_sites")

STAFF = """
-- The service holds the account, its groups and grants. A direct grant can have ended.
CREATE FUNCTION reports_call_clinical_staff(subject bigint, person bigint, shown text)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM cases_case c JOIN catalog_casetype t ON t.id = c.case_type_id
        WHERE c.id = subject AND t.kind = 'clinical'
    ) AND reports_call_staff(person, shown,
        ARRAY['admin','supervisor','pathologist','pathologists_assistant',
              'histotechnologist','cytotechnologist','client_services','billing'])
    AND (further_work_staff(person, false, true) OR EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts'
          AND p.codename IN ('record_clinical_results', 'review_clinical_results') AND (
            EXISTS (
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
            )
        )
    ));
$$;

-- Fires after reports_call_valid, which holds the case at READ COMMITTED. The services hold it
-- too when they correct a result, cancel an order or reject a specimen.
CREATE FUNCTION reports_call_valid_result() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM clinical_clinicalresult r
        JOIN clinical_clinicalorder o ON o.id = r.order_id AND o.cancelled_at IS NULL
        JOIN catalog_clinicaltestversion v ON v.id = o.test_version_id
        JOIN cases_part p ON p.id = o.part_id AND p.case_id = NEW.case_id
        WHERE r.id = NEW.clinical_result_id
          AND NEW.description = (v.data #>> '{test,name}') || ' (' || (v.data #>> '{test,code}')
              || '), specimen ' || p.designator
          AND NOT EXISTS (SELECT FROM requisitions_rejectedpart j WHERE j.part_id = p.id)
          AND NOT EXISTS (SELECT FROM clinical_clinicalresult l
                          WHERE l.order_id = o.id AND l.sequence > r.sequence)
    ) OR EXISTS (
        SELECT FROM reports_callentry f
        WHERE f.case_id = NEW.case_id AND f.clinical_result_id = NEW.clinical_result_id
          AND NOT EXISTS (SELECT FROM reports_callentry n WHERE n.supersedes_id = f.id)
    ) THEN
        RAISE EXCEPTION 'Flag the latest result of an open order on this case once, by its test.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_call_valid_result BEFORE INSERT ON reports_callentry
    FOR EACH ROW WHEN (NEW.clinical_result_id IS NOT NULL)
    EXECUTE FUNCTION reports_call_valid_result();
"""

DROP = """
DROP TRIGGER reports_call_valid_result ON reports_callentry;
DROP FUNCTION reports_call_valid_result();
DROP FUNCTION reports_call_clinical_staff(bigint, bigint, text);
"""

GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_callentry IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_callentry WHERE clinical_result_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0030 with a flagged clinical result.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

WHO = """       OR (flag AND issue IS NULL AND NEW.recorded_by_id IS DISTINCT FROM owner_id)
       OR NOT reports_call_staff(NEW.recorded_by_id, NEW.recorded_by_name,
            CASE WHEN flag THEN ARRAY['pathologist']
                 ELSE ARRAY['pathologist','supervisor','admin','client_services'] END)
"""
CHANGES = [
    (
        "reports_call_valid",
        WHO,
        """       OR NOT (CASE
            WHEN flag AND (NEW.clinical_result_id IS NOT NULL OR EXISTS (
                SELECT FROM reports_callentry f
                WHERE f.id = NEW.supersedes_id AND f.clinical_result_id IS NOT NULL
            )) THEN reports_call_clinical_staff(
                NEW.case_id, NEW.recorded_by_id, NEW.recorded_by_name)
            WHEN flag THEN (issue IS NOT NULL OR NEW.recorded_by_id IS NOT DISTINCT FROM owner_id)
                AND reports_call_staff(
                    NEW.recorded_by_id, NEW.recorded_by_name, ARRAY['pathologist'])
            ELSE reports_call_staff(NEW.recorded_by_id, NEW.recorded_by_name,
                    ARRAY['pathologist','supervisor','admin','client_services'])
                OR reports_call_clinical_staff(
                    NEW.case_id, NEW.recorded_by_id, NEW.recorded_by_name)
            END)
""",
    ),
]


def allow_result_flags(apps, schema_editor):
    REMOTE._rewrite(schema_editor, CHANGES)


def refuse_result_flags(apps, schema_editor):
    REMOTE._rewrite(schema_editor, [(name, new, old) for name, old, new in CHANGES])


class Migration(migrations.Migration):
    dependencies = [
        ("clinical", "0008_limit_and_reason_rules"),
        ("reports", "0029_clinical_corrections"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="callentry",
            name="clinical_result",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="clinical.clinicalresult",
            ),
        ),
        migrations.AddConstraint(
            model_name="callentry",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("clinical_result__isnull", True), ("kind", "raised"), _connector="OR"
                ),
                name="call_result_on_finding",
            ),
        ),
        migrations.RunSQL(STAFF, DROP),
        migrations.RunPython(allow_result_flags, refuse_result_flags),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
