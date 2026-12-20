"""The database rules of archive boxes and filings.

A box is never deleted and keeps its code: the code is its label. A filing is never deleted; where
and what it filed, who filed it and when never change, and its end is written once.
archive.services refuses these changes earlier; the database refuses them whatever path makes the
change. reset_demo and the test runner's flush empty the tables with TRUNCATE, which fires no
trigger.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION archive_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'An archive % is kept, never deleted.', TG_ARGV[0]
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_box_is_kept
    BEFORE DELETE ON archive_box
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('box');
CREATE TRIGGER archive_filing_is_kept
    BEFORE DELETE ON archive_filing
    FOR EACH ROW EXECUTE FUNCTION archive_record_is_kept('filing');

CREATE FUNCTION archive_box_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.code IS DISTINCT FROM OLD.code
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id
        OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'An archive box keeps its code.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_box_is_fixed
    BEFORE UPDATE ON archive_box
    FOR EACH ROW EXECUTE FUNCTION archive_box_is_fixed();

CREATE FUNCTION archive_filing_is_fixed() RETURNS trigger AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL
        OR NEW.id IS DISTINCT FROM OLD.id
        OR NEW.box_id IS DISTINCT FROM OLD.box_id
        OR NEW.block_id IS DISTINCT FROM OLD.block_id
        OR NEW.slide_id IS DISTINCT FROM OLD.slide_id
        OR NEW.previous_id IS DISTINCT FROM OLD.previous_id
        OR NEW.filed_by_id IS DISTINCT FROM OLD.filed_by_id
        OR NEW.filed_at IS DISTINCT FROM OLD.filed_at THEN
        RAISE EXCEPTION 'An archive filing keeps what it filed, and its end is written once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER archive_filing_is_fixed
    BEFORE UPDATE ON archive_filing
    FOR EACH ROW EXECUTE FUNCTION archive_filing_is_fixed();
"""
DROP = """
DROP TRIGGER IF EXISTS archive_filing_is_fixed ON archive_filing;
DROP FUNCTION IF EXISTS archive_filing_is_fixed();
DROP TRIGGER IF EXISTS archive_box_is_fixed ON archive_box;
DROP FUNCTION IF EXISTS archive_box_is_fixed();
DROP TRIGGER IF EXISTS archive_filing_is_kept ON archive_filing;
DROP TRIGGER IF EXISTS archive_box_is_kept ON archive_box;
DROP FUNCTION IF EXISTS archive_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("archive", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, DROP)]
