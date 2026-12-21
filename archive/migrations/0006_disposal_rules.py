"""The database rules of disposals and the blocks and slides they cover.

A disposal is never deleted. Its method, who authorized it and when never change; its record of
who carried it out and on which day, and its cancellation, are each written once. A disposal item
is never deleted; what it covers, its batch and its retain-until date never change, and it is
released once, when its batch is cancelled. archive.disposals refuses these changes earlier; the
database refuses them whatever path makes the change. reset_demo and the test runner's flush empty
the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER archive_disposal_is_kept
    BEFORE DELETE ON archive_disposal
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('disposal');
CREATE TRIGGER archive_disposalitem_is_kept
    BEFORE DELETE ON archive_disposalitem
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('disposal item');

CREATE FUNCTION archive_disposal_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.method IS DISTINCT FROM OLD.method
        OR NEW.authorized_by_id IS DISTINCT FROM OLD.authorized_by_id
        OR NEW.authorized_at IS DISTINCT FROM OLD.authorized_at
        OR (OLD.recorded_at IS NOT NULL AND (
            NEW.disposed_by_id IS DISTINCT FROM OLD.disposed_by_id
            OR NEW.disposed_on IS DISTINCT FROM OLD.disposed_on
            OR NEW.recorded_at IS DISTINCT FROM OLD.recorded_at))
        OR (OLD.cancelled_at IS NOT NULL AND (
            NEW.cancelled_by_id IS DISTINCT FROM OLD.cancelled_by_id
            OR NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at
            OR NEW.cancel_reason IS DISTINCT FROM OLD.cancel_reason)) THEN
        RAISE EXCEPTION 'A disposal keeps its authorization, and its record and cancellation are written once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_disposal_is_fixed
    BEFORE UPDATE ON archive_disposal
    FOR EACH ROW EXECUTE FUNCTION archive_disposal_is_fixed();

CREATE FUNCTION archive_disposalitem_is_fixed() RETURNS trigger AS $$
BEGIN
    IF OLD.released
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.disposal_id IS DISTINCT FROM OLD.disposal_id
        OR NEW.block_id IS DISTINCT FROM OLD.block_id
        OR NEW.slide_id IS DISTINCT FROM OLD.slide_id
        OR NEW.retain_until IS DISTINCT FROM OLD.retain_until
        OR (NEW.released AND NOT EXISTS (
            SELECT 1 FROM archive_disposal
            WHERE id = NEW.disposal_id AND cancelled_at IS NOT NULL)) THEN
        RAISE EXCEPTION 'A disposal item keeps what it covers, and is released once with its cancelled batch.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_disposalitem_is_fixed
    BEFORE UPDATE ON archive_disposalitem
    FOR EACH ROW EXECUTE FUNCTION archive_disposalitem_is_fixed();
"""
DROP = """
DROP TRIGGER IF EXISTS archive_disposalitem_is_fixed ON archive_disposalitem;
DROP FUNCTION IF EXISTS archive_disposalitem_is_fixed();
DROP TRIGGER IF EXISTS archive_disposal_is_fixed ON archive_disposal;
DROP FUNCTION IF EXISTS archive_disposal_is_fixed();
DROP TRIGGER IF EXISTS archive_disposalitem_is_kept ON archive_disposalitem;
DROP TRIGGER IF EXISTS archive_disposal_is_kept ON archive_disposal;
"""


class Migration(migrations.Migration):
    dependencies = [("archive", "0005_disposals")]

    operations = [migrations.RunSQL(CREATE, DROP)]
