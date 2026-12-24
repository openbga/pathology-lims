"""The database rules of a case's identifiers from other systems (external_systems.models).

One is recorded under an identifier scheme for cases, is never deleted, and changes only by its
removal, written once; the case, system, scheme, value, and who added it and when stay as written.
external_systems.services never does otherwise; the database refuses it whatever path makes the
change. reset_demo and the test runner's flush empty the table with TRUNCATE, which fires no
trigger. Unapplying is refused while an identifier is recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION external_systems_identifier_scheme_kind() RETURNS trigger AS $$
BEGIN
    -- A scheme's kind never changes (clients.0004), so the kind read here stays true.
    IF (SELECT kind FROM clients_identifierscheme WHERE id = NEW.scheme_id)
        IS DISTINCT FROM 'case' THEN
        RAISE EXCEPTION 'A case''s identifier is recorded under a case identifier scheme.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER external_systems_identifier_scheme_kind
    BEFORE INSERT ON external_systems_caseidentifier
    FOR EACH ROW EXECUTE FUNCTION external_systems_identifier_scheme_kind();

CREATE FUNCTION external_systems_identifier_is_kept() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
        OR (to_jsonb(NEW) - 'removed_at' - 'removed_by_id' - 'removal_reason')
            IS DISTINCT FROM (to_jsonb(OLD) - 'removed_at' - 'removed_by_id' - 'removal_reason')
    THEN
        RAISE EXCEPTION 'A case''s identifier never changes; it is removed once, with a reason.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER external_systems_identifier_is_kept
    BEFORE UPDATE OR DELETE ON external_systems_caseidentifier
    FOR EACH ROW EXECUTE FUNCTION external_systems_identifier_is_kept();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE external_systems_caseidentifier IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM external_systems_caseidentifier) THEN
        RAISE EXCEPTION
            'Refusing to unapply external_systems.0004: case identifiers are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER IF EXISTS external_systems_identifier_is_kept ON external_systems_caseidentifier;
DROP FUNCTION IF EXISTS external_systems_identifier_is_kept();
DROP TRIGGER IF EXISTS external_systems_identifier_scheme_kind ON external_systems_caseidentifier;
DROP FUNCTION IF EXISTS external_systems_identifier_scheme_kind();
"""


class Migration(migrations.Migration):
    dependencies = [("external_systems", "0003_case_identifiers")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
