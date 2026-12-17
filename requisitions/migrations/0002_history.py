"""Preserve intake history and cross-record links.

The reason list uses the catalog's rules. All other rows are append-only. Under the case
lock, the decision's letters must be precisely the parts still affected. The rejection
links and any terminal cancellation must agree with it by commit. Do not remove these
rules or the tables beneath them while the laboratory has records of this work.
"""

from django.db import migrations

HISTORY = ("deficiency", "decision", "contact", "rejectedpart", "oralrequest")
IMMUTABLE = "".join(
    f"""
CREATE TRIGGER requisitions_{name}_immutable BEFORE UPDATE OR DELETE ON requisitions_{name}
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
    for name in HISTORY
)

CREATE = r"""
CREATE TRIGGER requisitions_reason_identity BEFORE UPDATE OF id, code
    ON requisitions_deficiencyreason
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('deficiency reason');
CREATE TRIGGER requisitions_reason_kept BEFORE DELETE ON requisitions_deficiencyreason
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('deficiency reason');

CREATE FUNCTION requisitions_deficiency_valid() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM 1 FROM requisitions_deficiencyreason
        WHERE id = NEW.reason_id AND is_active AND name = NEW.reason_name
            AND revision = NEW.reason_revision FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'The selected reason must be active and its wording current.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    PERFORM 1 FROM cases_case WHERE id = NEW.case_id AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR (NEW.part_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM cases_part p WHERE p.id = NEW.part_id AND p.case_id = NEW.case_id
          AND NOT EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = p.id)
    )) THEN
        RAISE EXCEPTION 'A deficiency names its own case or one of its remaining parts.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION requisitions_contact_valid() RETURNS trigger AS $$
DECLARE
    subject bigint;
    started timestamptz;
BEGIN
    PERFORM cases_require_read_committed();
    IF NEW.deficiency_id IS NOT NULL THEN
        SELECT case_id, raised_at INTO subject, started FROM requisitions_deficiency
            WHERE id = NEW.deficiency_id AND (holding OR NEW.result <> 'confirmed');
    ELSE
        SELECT case_id, requested_at INTO subject, started FROM requisitions_oralrequest
            WHERE id = NEW.oral_request_id;
    END IF;
    PERFORM 1 FROM cases_case WHERE id = subject AND cancelled_at IS NULL
        AND revision = NEW.case_revision FOR UPDATE;
    IF NOT FOUND OR NEW.occurred_at < started OR EXISTS (
        SELECT 1 FROM requisitions_decision WHERE deficiency_id = NEW.deficiency_id
    ) THEN
        RAISE EXCEPTION 'A contact belongs to its open issue or oral request.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.result = 'confirmed' AND (
        NEW.parts_revision IS DISTINCT FROM (SELECT sum(revision) FROM cases_part
                                             WHERE case_id = subject)
        OR EXISTS (SELECT 1 FROM cases_casecorrection
                   WHERE case_id = subject AND recorded_at > NEW.occurred_at)
    ) THEN
        RAISE EXCEPTION 'The client must confirm the current case and parts.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.client_contact_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM clients_clientcontact c
        JOIN cases_case k ON k.id = subject AND k.client_id = c.client_id
        WHERE c.id = NEW.client_contact_id AND c.is_active AND c.name = NEW.client_name
          AND c.revision = NEW.contact_revision
          AND (NOT EXISTS (SELECT 1 FROM clients_clientcontact_sites WHERE clientcontact_id = c.id)
            OR EXISTS (SELECT 1 FROM clients_clientcontact_sites
                       WHERE clientcontact_id = c.id AND clientsite_id = k.site_id))
    ) THEN
        RAISE EXCEPTION 'The participant must serve the ordering organization and site.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION requisitions_decision_valid() RETURNS trigger AS $$
DECLARE
    issue requisitions_deficiency;
    affected varchar[];
    report boolean;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO issue FROM requisitions_deficiency WHERE id = NEW.deficiency_id;
    PERFORM 1 FROM cases_case WHERE id = issue.case_id AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR NEW.decided_at < issue.raised_at
       OR (NOT issue.holding AND NEW.outcome <> 'accept') THEN
        RAISE EXCEPTION 'Invalid decision for this deficiency.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.outcome = 'relabel' AND NOT EXISTS (
        SELECT 1 FROM requisitions_contact c
        JOIN cases_case k ON k.id = issue.case_id AND k.revision = c.case_revision
        JOIN clients_clientcontact p ON p.id = c.client_contact_id AND p.is_active
            AND p.revision = c.contact_revision
        WHERE c.id = NEW.confirmation_id AND c.deficiency_id = issue.id
          AND c.result = 'confirmed' AND c.occurred_at >= issue.raised_at
          AND c.recorded_at <= NEW.decided_at
          AND c.parts_revision = (SELECT sum(revision) FROM cases_part WHERE case_id = k.id)
          AND NOT EXISTS (SELECT 1 FROM cases_casecorrection
                          WHERE case_id = k.id AND recorded_at > c.occurred_at)
    ) THEN
        RAISE EXCEPTION 'Relabelling needs this issue''s client confirmation.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    report := issue.specimen_failure OR NEW.outcome = 'reject';
    IF (report AND (NEW.condition !~ '\S' OR NEW.disposition !~ '\S'))
       OR (NOT report AND (NEW.condition <> '' OR NEW.disposition <> '')) THEN
        RAISE EXCEPTION 'A failed or rejected specimen has a condition and disposition.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT array_agg(p.designator ORDER BY p.sequence) INTO affected FROM cases_part p
        WHERE p.case_id = issue.case_id AND (issue.part_id IS NULL OR issue.part_id = p.id)
          AND NOT EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = p.id);
    IF affected IS DISTINCT FROM NEW.parts THEN
        RAISE EXCEPTION 'The decision names the affected parts in letter order.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION requisitions_rejectedpart_valid() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NOT EXISTS (
        SELECT 1 FROM requisitions_decision d
        JOIN requisitions_deficiency i ON i.id = d.deficiency_id
        JOIN cases_part p ON p.id = NEW.part_id AND p.case_id = i.case_id
        WHERE d.id = NEW.decision_id AND d.outcome = 'reject' AND p.designator = ANY(d.parts)
    ) THEN
        RAISE EXCEPTION 'Reject only the affected part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION requisitions_rejection_complete() RETURNS trigger AS $$
DECLARE
    subject bigint;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT case_id INTO subject FROM requisitions_deficiency WHERE id = NEW.deficiency_id;
    IF cardinality(NEW.parts) <> (SELECT count(*) FROM requisitions_rejectedpart
                                   WHERE decision_id = NEW.id)
       OR (NOT EXISTS (SELECT 1 FROM cases_part p WHERE p.case_id = subject AND NOT EXISTS
                        (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = p.id))
           AND EXISTS (SELECT 1 FROM cases_case WHERE id = subject AND cancelled_at IS NULL))
    THEN
        RAISE EXCEPTION 'Keep all rejection links and cancel a case with no remaining parts.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER requisitions_rejection_complete AFTER INSERT ON requisitions_decision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.outcome = 'reject')
    EXECUTE FUNCTION requisitions_rejection_complete();
"""

VALIDATED = ("deficiency", "contact", "decision", "rejectedpart")
CHECKS = "".join(
    f"""
CREATE TRIGGER requisitions_{name}_valid BEFORE INSERT ON requisitions_{name}
    FOR EACH ROW EXECUTE FUNCTION requisitions_{name}_valid();
"""
    for name in VALIDATED
)
DROP = (
    """
DROP TRIGGER requisitions_rejection_complete ON requisitions_decision;
DROP FUNCTION requisitions_rejection_complete();
DROP TRIGGER requisitions_reason_identity ON requisitions_deficiencyreason;
DROP TRIGGER requisitions_reason_kept ON requisitions_deficiencyreason;
"""
    + "".join(
        f"DROP TRIGGER requisitions_{name}_immutable ON requisitions_{name};\n" for name in HISTORY
    )
    + "".join(
        f"DROP TRIGGER requisitions_{name}_valid ON requisitions_{name};\n"
        f"DROP FUNCTION requisitions_{name}_valid();\n"
        for name in VALIDATED
    )
)

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE requisitions_deficiencyreason, requisitions_deficiency, requisitions_contact,
        requisitions_oralrequest, requisitions_decision, requisitions_rejectedpart
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying requisitions.0002 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM requisitions_deficiencyreason)
        OR EXISTS (SELECT 1 FROM requisitions_deficiency)
        OR EXISTS (SELECT 1 FROM requisitions_oralrequest)
        OR EXISTS (SELECT 1 FROM attachments_attachment WHERE owner_type = 'requisitions.oralrequest')
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type LIKE 'requisitions.%')
        OR EXISTS (SELECT 1 FROM core_accessrecord WHERE object_type LIKE 'requisitions.%')
    THEN
        RAISE EXCEPTION 'Refusing to unapply requisitions.0002: intake records or history exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("requisitions", "0001_initial"),
        ("catalog", "0003_database_rules"),
        ("core", "0002_database_rules"),
        ("attachments", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(IMMUTABLE + CREATE + CHECKS, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
