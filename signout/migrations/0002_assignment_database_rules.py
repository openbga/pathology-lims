"""The database rules of a case's assignments.

An assignment is kept as recorded: its case, pathologist, who assigned it, when, the assignment it
replaces and the reason never change, and it is never deleted. A later assignment replaces the
case's assignment just before it (same case, the sequence before its own) and names another
pathologist. With the constraints of 0001 (one first assignment per case; each replaced at most
once), a case's assignments form one chain, so it has one current assignment or none.

signout.services refuses these changes earlier, with a message; the database refuses them whatever
path makes the change. It does not decide workflow: who may assign, that the pathologist holds the
role and that the case is open are the service's rules. Unapplying this migration while any
assignment or its history is recorded is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE signout_assignment IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0002 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM signout_assignment);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'signout.assignment')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'signout.assignment');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply signout.0002: % assignments and % audit events or access '
            'records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION signout_assignment_follows_chain() RETURNS trigger AS $$
DECLARE
    replaced record;
BEGIN
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT case_id, sequence, pathologist_id INTO replaced
            FROM signout_assignment WHERE id = NEW.replaces_id;
        IF NOT FOUND OR replaced.case_id IS DISTINCT FROM NEW.case_id
            OR replaced.sequence <> NEW.sequence - 1 THEN
            RAISE EXCEPTION 'An assignment replaces the case''s assignment just before it.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF replaced.pathologist_id = NEW.pathologist_id THEN
            RAISE EXCEPTION 'A reassignment names another pathologist.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_assignment_follows_chain
    BEFORE INSERT ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION signout_assignment_follows_chain();

CREATE FUNCTION signout_assignment_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'An assignment is kept as recorded: it is never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_assignment_is_kept
    BEFORE UPDATE OR DELETE ON signout_assignment
    FOR EACH ROW EXECUTE FUNCTION signout_assignment_is_kept();
"""

DROP = """
DROP TRIGGER IF EXISTS signout_assignment_is_kept ON signout_assignment;
DROP FUNCTION IF EXISTS signout_assignment_is_kept();
DROP TRIGGER IF EXISTS signout_assignment_follows_chain ON signout_assignment;
DROP FUNCTION IF EXISTS signout_assignment_follows_chain();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("signout", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
