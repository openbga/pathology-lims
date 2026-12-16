"""The database rules of the code systems.

A code system and a concept are never deleted: a code system is retired, and a concept a later
load leaves out is retired and kept, so a code that a record names keeps naming the same concept.
A concept's id, code and code system never change. A load and a concept change are append-only:
once written they never change and are never deleted, so the record of what each load did, who
made it and from which file, stays as it was written. codes.services never does any of these; the
database refuses them whatever path makes the change. reset_demo and the test runner's flush empty
the tables with TRUNCATE, which fires no trigger.

Unapplying is refused while the database holds a code system or the recorded history of one: the
rules stay with the records they protect. An empty database reverses cleanly.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION codes_row_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '%', TG_ARGV[0] USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION codes_concept_identity_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.code IS DISTINCT FROM OLD.code
        OR NEW.system_id IS DISTINCT FROM OLD.system_id THEN
        RAISE EXCEPTION 'A concept''s code and code system never change.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION codes_system_id_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id THEN
        RAISE EXCEPTION 'The id of a code system never changes.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER codes_codesystem_is_kept BEFORE DELETE ON codes_codesystem
    FOR EACH ROW EXECUTE FUNCTION codes_row_is_kept('A code system is retired, never deleted.');
CREATE TRIGGER codes_codesystem_id_is_fixed BEFORE UPDATE OF id ON codes_codesystem
    FOR EACH ROW EXECUTE FUNCTION codes_system_id_is_fixed();
CREATE TRIGGER codes_concept_is_kept BEFORE DELETE ON codes_concept
    FOR EACH ROW EXECUTE FUNCTION codes_row_is_kept('A concept is retired, never deleted.');
CREATE TRIGGER codes_concept_identity_is_fixed BEFORE UPDATE OF id, code, system_id ON codes_concept
    FOR EACH ROW EXECUTE FUNCTION codes_concept_identity_is_fixed();
CREATE TRIGGER codes_conceptload_is_fixed BEFORE UPDATE OR DELETE ON codes_conceptload
    FOR EACH ROW EXECUTE FUNCTION codes_row_is_kept(
        'A load of concepts never changes and is never deleted.');
CREATE TRIGGER codes_conceptchange_is_fixed BEFORE UPDATE OR DELETE ON codes_conceptchange
    FOR EACH ROW EXECUTE FUNCTION codes_row_is_kept(
        'A concept change never changes and is never deleted.');
"""

DROP = """
DROP TRIGGER IF EXISTS codes_conceptchange_is_fixed ON codes_conceptchange;
DROP TRIGGER IF EXISTS codes_conceptload_is_fixed ON codes_conceptload;
DROP TRIGGER IF EXISTS codes_concept_identity_is_fixed ON codes_concept;
DROP TRIGGER IF EXISTS codes_concept_is_kept ON codes_concept;
DROP TRIGGER IF EXISTS codes_codesystem_id_is_fixed ON codes_codesystem;
DROP TRIGGER IF EXISTS codes_codesystem_is_kept ON codes_codesystem;
DROP FUNCTION IF EXISTS codes_system_id_is_fixed();
DROP FUNCTION IF EXISTS codes_concept_identity_is_fixed();
DROP FUNCTION IF EXISTS codes_row_is_kept();
"""

# The last operation, so on the reverse it runs first, before any trigger is dropped.
REFUSE_WHILE_KEPT = """
DO $$
BEGIN
    LOCK TABLE codes_codesystem IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM codes_codesystem)
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type = 'codes.codesystem')
    THEN
        RAISE EXCEPTION 'codes.0002_database_rules stays applied: the database holds code '
            'systems, or the recorded history of one.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("codes", "0001_code_systems"), ("core", "0001_initial")]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REFUSE_WHILE_KEPT),
    ]
