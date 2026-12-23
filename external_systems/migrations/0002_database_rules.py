"""The database rules of external systems and slide image links (external_systems.models).

Neither is ever deleted. An image link's only change is its removal, written once; what was linked,
to which address, by whom and when stay as written. external_systems.services never does otherwise;
the database refuses it whatever path makes the change. reset_demo and the test runner's flush empty
the tables with TRUNCATE, which fires no trigger. Unapplying is refused while a link is recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION external_systems_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'An external system is retired and an image link removed, never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER external_systems_system_is_kept
    BEFORE DELETE ON external_systems_externalsystem
    FOR EACH ROW EXECUTE FUNCTION external_systems_record_is_kept();
CREATE TRIGGER external_systems_image_is_kept
    BEFORE DELETE ON external_systems_slideimage
    FOR EACH ROW EXECUTE FUNCTION external_systems_record_is_kept();

CREATE FUNCTION external_systems_image_is_removed_once() RETURNS trigger AS $$
BEGIN
    IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
        OR (to_jsonb(NEW) - 'removed_at' - 'removed_by_id' - 'removal_reason')
            IS DISTINCT FROM (to_jsonb(OLD) - 'removed_at' - 'removed_by_id' - 'removal_reason')
    THEN
        RAISE EXCEPTION 'An image link never changes; it is removed once, with a reason.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER external_systems_image_is_removed_once
    BEFORE UPDATE ON external_systems_slideimage
    FOR EACH ROW EXECUTE FUNCTION external_systems_image_is_removed_once();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE external_systems_slideimage IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM external_systems_slideimage) THEN
        RAISE EXCEPTION 'Refusing to unapply external_systems.0002: image links are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER IF EXISTS external_systems_image_is_removed_once ON external_systems_slideimage;
DROP FUNCTION IF EXISTS external_systems_image_is_removed_once();
DROP TRIGGER IF EXISTS external_systems_image_is_kept ON external_systems_slideimage;
DROP TRIGGER IF EXISTS external_systems_system_is_kept ON external_systems_externalsystem;
DROP FUNCTION IF EXISTS external_systems_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("external_systems", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
