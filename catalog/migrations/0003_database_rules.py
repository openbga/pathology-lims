"""The database rules of the reference lists.

A record's code never changes once saved, its id never changes, and no record is ever deleted: it
is retired instead, so its id and the history recorded under it keep naming it. catalog.services
refuses a code change earlier, with a message, and nothing in the application changes an id or
deletes; the database refuses all three whatever path makes the change (a save, queryset.update,
raw SQL, MERGE), so a code a case, a part or a patient points at keeps meaning the same record and
a record's page keeps finding its audit events. The record's kind is the trigger's argument.
reset_demo, and the test runner's flush, empty the tables with TRUNCATE, which fires no trigger.

Unapplying this migration is refused on the same condition as unapplying 0002 (see there): each
migration is its own transaction, so if this one went down first, a refused 0002 would leave the
database without these rules until `migrate` ran again. An empty database reverses both cleanly.
"""

from django.db import migrations

TABLES = (
    ("catalog_sexvalue", "sex value"),
    ("catalog_casetype", "case type"),
    ("catalog_procedure", "procedure"),
    ("catalog_fixative", "fixative"),
    ("catalog_priority", "priority"),
)

FUNCTIONS = """
CREATE FUNCTION catalog_identity_is_fixed() RETURNS trigger AS $$
BEGIN
    -- The audit events of a record name it by its id (core_auditevent.object_id), as do the
    -- records that point at it: an id changed would part the record from its history.
    IF NEW.id IS DISTINCT FROM OLD.id THEN
        RAISE EXCEPTION 'The id of a % never changes.', TG_ARGV[0]
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.code IS DISTINCT FROM OLD.code THEN
        RAISE EXCEPTION 'A % code never changes once saved.', TG_ARGV[0]
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A % is retired, never deleted.', TG_ARGV[0]
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
"""
TRIGGERS = "".join(
    f"""
CREATE TRIGGER {table}_identity_is_fixed
    BEFORE UPDATE OF id, code ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('{kind}');
CREATE TRIGGER {table}_is_kept
    BEFORE DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('{kind}');
"""
    for table, kind in TABLES
)
DROP = (
    "".join(
        f"""
DROP TRIGGER IF EXISTS {table}_is_kept ON {table};
DROP TRIGGER IF EXISTS {table}_identity_is_fixed ON {table};
"""
        for table, kind in TABLES
    )
    + """
DROP FUNCTION IF EXISTS catalog_record_is_kept();
DROP FUNCTION IF EXISTS catalog_identity_is_fixed();
"""
)


# The same condition as 0002's, written out again so that neither migration imports the other.
# The last operation, so on the reverse it runs first, before any trigger is dropped.
REFUSE_WHILE_KEPT = """
DO $$
BEGIN
    LOCK TABLE catalog_sexvalue, catalog_casetype, catalog_procedure, catalog_fixative,
        catalog_priority IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM catalog_sexvalue)
        OR EXISTS (SELECT 1 FROM catalog_casetype)
        OR EXISTS (SELECT 1 FROM catalog_procedure)
        OR EXISTS (SELECT 1 FROM catalog_fixative)
        OR EXISTS (SELECT 1 FROM catalog_priority)
        OR EXISTS (
            SELECT 1 FROM core_auditevent
            WHERE object_type IN ('catalog.sexvalue', 'catalog.casetype', 'catalog.procedure',
                'catalog.fixative', 'catalog.priority')
        )
    THEN
        RAISE EXCEPTION 'catalog.0003_database_rules stays applied: the database holds '
            'reference list records, or the recorded history of one, so '
            'catalog.0002_reference_lists cannot be unapplied and these rules stay with them. Run '
            '"manage.py migrate catalog" if a migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_reference_lists")]

    operations = [
        migrations.RunSQL(FUNCTIONS + TRIGGERS, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REFUSE_WHILE_KEPT),
    ]
