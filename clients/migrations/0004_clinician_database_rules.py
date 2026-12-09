"""The database rules of clinicians, their identifiers, their organization links and identifier
schemes.

A clinician keeps its id and is deactivated, never deleted. An identifier keeps its id, stays with
its clinician and keeps its scheme and value as written: a wrong one is deactivated and the right
one added. An organization link keeps its clinician, organization and site, and its site is one of
its organization's sites. A scheme keeps its id, kind and code. None of them is deleted.
clients.clinicians refuses these changes earlier, with a message; the database refuses them
whatever path makes the change (a save, queryset.update, raw SQL). Unapplying it while any of
these records or their history exist is refused.
reset_demo, and the test runner's flush, empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE clients_clinician, clients_clinicianidentifier,
        clients_clinicianaffiliation, clients_identifierscheme IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying clients.0004 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM clients_clinician)
             + (SELECT count(*) FROM clients_clinicianidentifier)
             + (SELECT count(*) FROM clients_clinicianaffiliation)
             + (SELECT count(*) FROM clients_identifierscheme);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN (
        'clients.clinician', 'clients.clinicianidentifier',
        'clients.clinicianaffiliation', 'clients.identifierscheme'
    ));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply clients.0004: % clinicians, identifiers, organization '
            'links or identifier schemes and % audit events of them are recorded. Run '
            'manage.py migrate to keep them.', records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION clients_clinician_identity_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id THEN
        RAISE EXCEPTION 'A clinician keeps its id: its history is recorded under it.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_identity_is_fixed
    BEFORE UPDATE OF id ON clients_clinician
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_identity_is_fixed();

CREATE FUNCTION clients_clinician_identifier_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id THEN
        RAISE EXCEPTION 'An identifier keeps its id: its history is recorded under it.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.clinician_id IS DISTINCT FROM OLD.clinician_id
        OR NEW.scheme_id IS DISTINCT FROM OLD.scheme_id
        OR NEW.value IS DISTINCT FROM OLD.value THEN
        RAISE EXCEPTION 'An identifier keeps its clinician, scheme and value as written.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_identifier_is_fixed
    BEFORE UPDATE OF id, clinician_id, scheme_id, value ON clients_clinicianidentifier
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_identifier_is_fixed();

CREATE FUNCTION clients_clinician_affiliation_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.clinician_id IS DISTINCT FROM OLD.clinician_id
        OR NEW.client_id IS DISTINCT FROM OLD.client_id
        OR NEW.site_id IS DISTINCT FROM OLD.site_id THEN
        RAISE EXCEPTION 'An organization link keeps its id, clinician, organization and site.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_affiliation_is_fixed
    BEFORE UPDATE OF id, clinician_id, client_id, site_id ON clients_clinicianaffiliation
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_affiliation_is_fixed();

CREATE FUNCTION clients_clinician_affiliation_site_of_client() RETURNS trigger AS $$
BEGIN
    IF NEW.site_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Linking a clinician to a site requires READ COMMITTED.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- A concurrent move takes a conflicting row lock on this same site.
    IF (SELECT client_id FROM clients_clientsite WHERE id = NEW.site_id FOR SHARE)
        IS DISTINCT FROM NEW.client_id THEN
        RAISE EXCEPTION 'An organization link''s site is one of its organization''s sites.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_affiliation_site_of_client
    BEFORE INSERT ON clients_clinicianaffiliation
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_affiliation_site_of_client();

CREATE FUNCTION clients_site_keeps_its_organization() RETURNS trigger AS $$
BEGIN
    IF NEW.client_id IS NOT DISTINCT FROM OLD.client_id THEN
        RETURN NEW;
    END IF;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Moving a site to another organization requires READ COMMITTED.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- The site row is locked for update. This read sees links committed before that lock.
    IF EXISTS (SELECT 1 FROM clients_clinicianaffiliation WHERE site_id = NEW.id) THEN
        RAISE EXCEPTION 'A site that clinicians are linked to stays with its organization.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_site_keeps_its_organization
    BEFORE UPDATE OF client_id ON clients_clientsite
    FOR EACH ROW EXECUTE FUNCTION clients_site_keeps_its_organization();

CREATE FUNCTION clients_identifier_scheme_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.kind IS DISTINCT FROM OLD.kind
        OR NEW.code IS DISTINCT FROM OLD.code THEN
        RAISE EXCEPTION 'An identifier scheme keeps its id, kind and code.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_identifier_scheme_is_fixed
    BEFORE UPDATE OF id, kind, code ON clients_identifierscheme
    FOR EACH ROW EXECUTE FUNCTION clients_identifier_scheme_is_fixed();

CREATE FUNCTION clients_clinician_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Clinicians, their identifiers and organization links, and identifier '
        'schemes are deactivated, never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER clients_clinician_is_kept
    BEFORE DELETE ON clients_clinician
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_record_is_kept();
CREATE TRIGGER clients_clinician_identifier_is_kept
    BEFORE DELETE ON clients_clinicianidentifier
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_record_is_kept();
CREATE TRIGGER clients_clinician_affiliation_is_kept
    BEFORE DELETE ON clients_clinicianaffiliation
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_record_is_kept();
CREATE TRIGGER clients_identifier_scheme_is_kept
    BEFORE DELETE ON clients_identifierscheme
    FOR EACH ROW EXECUTE FUNCTION clients_clinician_record_is_kept();
"""
DROP = """
DROP TRIGGER IF EXISTS clients_identifier_scheme_is_kept ON clients_identifierscheme;
DROP TRIGGER IF EXISTS clients_clinician_affiliation_is_kept ON clients_clinicianaffiliation;
DROP TRIGGER IF EXISTS clients_clinician_identifier_is_kept ON clients_clinicianidentifier;
DROP TRIGGER IF EXISTS clients_clinician_is_kept ON clients_clinician;
DROP FUNCTION IF EXISTS clients_clinician_record_is_kept();
DROP TRIGGER IF EXISTS clients_identifier_scheme_is_fixed ON clients_identifierscheme;
DROP FUNCTION IF EXISTS clients_identifier_scheme_is_fixed();
DROP TRIGGER IF EXISTS clients_site_keeps_its_organization ON clients_clientsite;
DROP FUNCTION IF EXISTS clients_site_keeps_its_organization();
DROP TRIGGER IF EXISTS clients_clinician_affiliation_site_of_client ON clients_clinicianaffiliation;
DROP FUNCTION IF EXISTS clients_clinician_affiliation_site_of_client();
DROP TRIGGER IF EXISTS clients_clinician_affiliation_is_fixed ON clients_clinicianaffiliation;
DROP FUNCTION IF EXISTS clients_clinician_affiliation_is_fixed();
DROP TRIGGER IF EXISTS clients_clinician_identifier_is_fixed ON clients_clinicianidentifier;
DROP FUNCTION IF EXISTS clients_clinician_identifier_is_fixed();
DROP TRIGGER IF EXISTS clients_clinician_identity_is_fixed ON clients_clinician;
DROP FUNCTION IF EXISTS clients_clinician_identity_is_fixed();
"""


class Migration(migrations.Migration):
    dependencies = [("clients", "0003_clinicians_and_identifier_schemes")]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        # Unapplying refuses while clinicians or their history exist, before any rule is dropped.
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
