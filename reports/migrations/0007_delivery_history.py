"""Keep exact, append-only delivery records. Existing releases stay untouched.

At sign-out the new version must cover every designation still in force. A withdrawal
after issue ends only portal access. Each manual record belongs to one issued print
or fax instruction. Unique roots and successors keep each history a single chain.
"""

from django.db import migrations

TABLES = ("copyrecipient", "copywithdrawal", "reportdestination", "manualdelivery")
IMMUTABLE = "".join(
    f"""
CREATE TRIGGER reports_{table}_immutable BEFORE UPDATE OR DELETE ON reports_{table}
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
    for table in TABLES
)

CREATE = """
-- Selection and release name the parties exactly as they stand at each event.
CREATE FUNCTION reports_copy_matches(
    link bigint, revision_at_selection integer, organization bigint, office bigint,
    person bigint, organization_name text, office_name text, person_name text
) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT 1 FROM clients_clinicianaffiliation a
        JOIN clients_client c ON c.id = a.client_id
        JOIN clients_clinician p ON p.id = a.clinician_id
        LEFT JOIN clients_clientsite s ON s.id = a.site_id
        WHERE a.id = link AND a.revision = revision_at_selection AND a.is_active
            AND a.client_id = organization AND c.is_active AND c.name = organization_name
            AND a.site_id IS NOT DISTINCT FROM office
            AND (office IS NULL OR (s.is_active AND s.client_id = organization))
            AND coalesce(s.name, '') = office_name
            AND a.clinician_id = person AND p.is_active
            AND concat_ws(' ', nullif(p.given_names, ''), p.family_name)
                || CASE WHEN p.credentials = '' THEN '' ELSE ', ' || p.credentials END = person_name
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION reports_copy_valid() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM 1 FROM cases_case WHERE id = NEW.case_id AND patient_id = NEW.patient_id
        AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR EXISTS (SELECT 1 FROM reports_report WHERE case_id = NEW.case_id)
       OR EXISTS (
            SELECT 1 FROM reports_copyrecipient r
            WHERE r.case_id = NEW.case_id AND r.affiliation_id = NEW.affiliation_id
                AND r.method = NEW.method
                AND NOT EXISTS (SELECT 1 FROM reports_copywithdrawal WHERE recipient_id = r.id)
       ) OR NOT reports_copy_matches(
            NEW.affiliation_id, NEW.affiliation_revision, NEW.client_id, NEW.site_id,
            NEW.clinician_id, NEW.client_name, NEW.site_name, NEW.clinician_name
       ) THEN
        RAISE EXCEPTION 'A new copy needs an open case and a distinct active destination.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_copy_valid BEFORE INSERT ON reports_copyrecipient
    FOR EACH ROW EXECUTE FUNCTION reports_copy_valid();

CREATE FUNCTION reports_withdrawal_valid() RETURNS trigger AS $$
DECLARE
    selection reports_copyrecipient;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT * INTO selection FROM reports_copyrecipient WHERE id = NEW.recipient_id;
    PERFORM 1 FROM cases_case WHERE id = selection.case_id FOR UPDATE;
    IF NOT FOUND OR NEW.withdrawn_at < selection.added_at OR EXISTS (
        SELECT 1 FROM reports_report r JOIN reports_reportversion v ON v.report_id = r.id
        WHERE r.case_id = selection.case_id AND
            (selection.method <> 'portal' OR NEW.withdrawn_at < v.signed_at)
    ) THEN
        RAISE EXCEPTION 'Only portal access may be withdrawn after issue.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_withdrawal_valid BEFORE INSERT ON reports_copywithdrawal
    FOR EACH ROW EXECUTE FUNCTION reports_withdrawal_valid();

CREATE FUNCTION reports_destination_valid() RETURNS trigger AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF NOT EXISTS (
        SELECT 1 FROM reports_reportversion v
        JOIN reports_report r ON r.id = v.report_id
        JOIN cases_case c ON c.id = r.case_id
        JOIN reports_copyrecipient p ON p.case_id = c.id AND p.patient_id = c.patient_id
        WHERE v.id = NEW.version_id AND p.id = NEW.recipient_id AND p.method = NEW.method
            AND p.client_id = NEW.client_id AND p.site_id IS NOT DISTINCT FROM NEW.site_id
            AND p.clinician_id = NEW.clinician_id
            AND NOT EXISTS (SELECT 1 FROM reports_copywithdrawal WHERE recipient_id = p.id)
            AND reports_copy_matches(
                p.affiliation_id, p.affiliation_revision, NEW.client_id, NEW.site_id,
                NEW.clinician_id, NEW.client_name, NEW.site_name, NEW.clinician_name
            )
    ) THEN
        RAISE EXCEPTION 'A destination must match a current selection for this version.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_destination_valid BEFORE INSERT ON reports_reportdestination
    FOR EACH ROW EXECUTE FUNCTION reports_destination_valid();

CREATE FUNCTION reports_version_has_destinations() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM reports_report r JOIN reports_copyrecipient p ON p.case_id = r.case_id
        WHERE r.id = NEW.report_id
            AND NOT EXISTS (SELECT 1 FROM reports_copywithdrawal WHERE recipient_id = p.id)
            AND NOT EXISTS (SELECT 1 FROM reports_reportdestination
                            WHERE version_id = NEW.id AND recipient_id = p.id)
    ) THEN
        RAISE EXCEPTION 'A signed version must keep all its destinations.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER reports_version_has_destinations AFTER INSERT ON reports_reportversion
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION reports_version_has_destinations();

CREATE FUNCTION reports_manual_delivery_valid() RETURNS trigger AS $$
BEGIN
    IF NEW.recorded_at > clock_timestamp() OR NOT EXISTS (
        SELECT 1 FROM reports_reportdestination d
        JOIN reports_reportversion v ON v.id = d.version_id
        WHERE d.id = NEW.destination_id AND d.method IN ('print', 'fax')
            AND coalesce(NEW.sent_at, NEW.recorded_at) >= v.signed_at
    ) OR (NEW.supersedes_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM reports_manualdelivery prior
        WHERE prior.id = NEW.supersedes_id AND prior.destination_id = NEW.destination_id
            AND prior.recorded_at <= NEW.recorded_at AND NOT (prior.voided AND NEW.voided)
            AND prior.id < NEW.id
    )) THEN
        RAISE EXCEPTION 'Record delivery of this version to its own print or fax recipient.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_manual_delivery_valid BEFORE INSERT ON reports_manualdelivery
    FOR EACH ROW EXECUTE FUNCTION reports_manual_delivery_valid();
"""

DROP = """
DO $$
BEGIN
    LOCK TABLE reports_copyrecipient, reports_copywithdrawal,
        reports_reportdestination, reports_manualdelivery IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted')
        OR EXISTS (SELECT 1 FROM reports_copyrecipient) THEN
        RAISE EXCEPTION 'Keep the delivery history of recorded copy recipients.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER reports_manual_delivery_valid ON reports_manualdelivery;
DROP FUNCTION reports_manual_delivery_valid();
DROP TRIGGER reports_version_has_destinations ON reports_reportversion;
DROP FUNCTION reports_version_has_destinations();
DROP TRIGGER reports_destination_valid ON reports_reportdestination;
DROP FUNCTION reports_destination_valid();
DROP TRIGGER reports_withdrawal_valid ON reports_copywithdrawal;
DROP FUNCTION reports_withdrawal_valid();
DROP TRIGGER reports_copy_valid ON reports_copyrecipient;
DROP FUNCTION reports_copy_valid();
DROP FUNCTION reports_copy_matches(bigint, integer, bigint, bigint, bigint, text, text, text);
""" + "".join(f"DROP TRIGGER reports_{table}_immutable ON reports_{table};\n" for table in TABLES)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_database_rules"),
        ("reports", "0006_report_delivery"),
    ]

    operations = [migrations.RunSQL(IMMUTABLE + CREATE, DROP)]
