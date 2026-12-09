"""The database rules of the stain and procedure catalog.

As for the reference lists (0003, whose two functions these triggers reuse): a stain's code and id
never change and a stain is never deleted, only retired. A stain revision is append-only: once
written it is never changed or deleted, so a slide or an order made against it reads what it was
made against. A revision is written for its own stain, with that stain's id and code in its data,
and takes the next number of that stain's revisions (1 for the first); the database refuses a
revision that does not.

Unapplying this migration is refused on the same condition as unapplying 0004 (see there). reset_demo
and the test runner's flush empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER catalog_stain_identity_is_fixed
    BEFORE UPDATE OF id, code ON catalog_stain
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('stain');
CREATE TRIGGER catalog_stain_is_kept
    BEFORE DELETE ON catalog_stain
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('stain');

CREATE FUNCTION catalog_stain_revision_is_fixed() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A stain revision never changes and is never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_stainrevision_is_fixed
    BEFORE UPDATE OR DELETE ON catalog_stainrevision
    FOR EACH ROW EXECUTE FUNCTION catalog_stain_revision_is_fixed();

CREATE FUNCTION catalog_stain_revision_belongs() RETURNS trigger AS $$
DECLARE
    stain_code text;
    last_sequence integer;
BEGIN
    -- The stain's row is locked, so two revisions of one stain are numbered one after the other.
    SELECT code INTO stain_code FROM catalog_stain WHERE id = NEW.stain_id FOR UPDATE;
    IF (NEW.data -> 'stain' ->> 'id') IS DISTINCT FROM NEW.stain_id::text
        OR (NEW.data -> 'stain' ->> 'code') IS DISTINCT FROM stain_code
    THEN
        RAISE EXCEPTION 'A stain revision holds its own stain''s id and code.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT COALESCE(MAX(sequence), 0) INTO last_sequence
        FROM catalog_stainrevision WHERE stain_id = NEW.stain_id;
    IF NEW.sequence <> last_sequence + 1 THEN
        RAISE EXCEPTION 'A stain revision takes the next number of its stain''s revisions.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_stainrevision_belongs
    BEFORE INSERT ON catalog_stainrevision
    FOR EACH ROW EXECUTE FUNCTION catalog_stain_revision_belongs();
"""
DROP = """
DROP TRIGGER IF EXISTS catalog_stainrevision_belongs ON catalog_stainrevision;
DROP FUNCTION IF EXISTS catalog_stain_revision_belongs();
DROP TRIGGER IF EXISTS catalog_stainrevision_is_fixed ON catalog_stainrevision;
DROP FUNCTION IF EXISTS catalog_stain_revision_is_fixed();
DROP TRIGGER IF EXISTS catalog_stain_is_kept ON catalog_stain;
DROP TRIGGER IF EXISTS catalog_stain_identity_is_fixed ON catalog_stain;
"""

# The same condition as 0004's, written out again so that neither migration imports the other.
REFUSE_WHILE_KEPT = """
DO $$
BEGIN
    LOCK TABLE catalog_stain, catalog_stainrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM catalog_stain)
        OR EXISTS (SELECT 1 FROM catalog_stainrevision)
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type = 'catalog.stain')
    THEN
        RAISE EXCEPTION 'catalog.0005_stain_catalog_rules stays applied: the database holds '
            'stains or their revisions, or the recorded history of one, so '
            'catalog.0004_stain_catalog cannot be unapplied and these rules stay with them. Run '
            '"manage.py migrate catalog" if a migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("catalog", "0004_stain_catalog")]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REFUSE_WHILE_KEPT),
    ]
