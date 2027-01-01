"""The database rules of a version's follow-up (reports.opening): it is never changed or deleted,
and it waits from the version's own signing when an account could open it, or, for an amendment,
from the same time as the version it replaces.

Versions signed before this have no follow-up and get none. Unapplying is refused while a version is
followed: when it waits from cannot be worked out again. A row that follows nothing can go.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE reports_reportfollowup IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_reportfollowup WHERE waits_from IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0032: signed versions are followed up.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
CREATE = """
CREATE FUNCTION reports_follow_up_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'What a signature recorded for follow-up is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_follow_up_is_kept
    BEFORE UPDATE OR DELETE ON reports_reportfollowup
    FOR EACH ROW EXECUTE FUNCTION reports_follow_up_is_kept();

CREATE FUNCTION reports_follow_up_is_allowed() RETURNS trigger AS $$
DECLARE
    signed record;
BEGIN
    SELECT v.signed_at, earlier.waits_from AS carried INTO signed
        FROM reports_reportversion v
        LEFT JOIN reports_reportfollowup earlier ON earlier.version_id = v.replaces_id
        WHERE v.id = NEW.version_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- the foreign key refuses it
    END IF;
    IF NEW.waits_from IS NOT NULL
        AND NEW.waits_from IS DISTINCT FROM signed.carried
        AND NOT (NEW.could_open AND NEW.waits_from = signed.signed_at)
    THEN
        RAISE EXCEPTION 'A version waits from its signing, or as the version it replaces did.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_follow_up_is_allowed
    BEFORE INSERT ON reports_reportfollowup
    FOR EACH ROW EXECUTE FUNCTION reports_follow_up_is_allowed();
"""
DROP = """
DROP TRIGGER reports_follow_up_is_allowed ON reports_reportfollowup;
DROP FUNCTION reports_follow_up_is_allowed();
DROP TRIGGER reports_follow_up_is_kept ON reports_reportfollowup;
DROP FUNCTION reports_follow_up_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("reports", "0031_report_follow_up")]

    operations = [migrations.RunSQL(CREATE, REVERSE_GUARD + DROP)]
