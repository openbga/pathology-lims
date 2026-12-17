"""The database rules of diagnosis drafts.

A draft keeps its case and who started it and when; its revision only grows; once removed it stays
removed and is not changed again. A draft is never deleted. A part link names a part of the
draft's own case, is made only for a draft that is not removed, keeps its draft, part and time,
and is released once (never deleted). A revision of a draft is kept as saved: never changed or
deleted.

signout.diagnosis refuses these changes earlier, with a message; the database refuses them
whatever path makes the change. It does not decide workflow: that the writer is the case's
pathologist and the case is open are the service's rules. Unapplying this migration while any
draft or its history is recorded is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE signout_diagnosis, signout_diagnosispart, signout_diagnosisrevision
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0004 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM signout_diagnosis)
             + (SELECT count(*) FROM signout_diagnosispart)
             + (SELECT count(*) FROM signout_diagnosisrevision);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'signout.diagnosis')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'signout.diagnosis');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply signout.0004: % diagnosis drafts, links or revisions and % audit '
            'events or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION signout_diagnosis_is_kept() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A diagnosis draft is never deleted: remove it instead.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A diagnosis draft keeps its case and who started it and when.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.revision <= OLD.revision THEN
        RAISE EXCEPTION 'A diagnosis draft''s revision only grows.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.removed_at IS NOT NULL THEN
        RAISE EXCEPTION 'A removed diagnosis draft is not changed again.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosis_is_kept
    BEFORE UPDATE OR DELETE ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosis_is_kept();

CREATE FUNCTION signout_diagnosis_starts_open() RETURNS trigger AS $$
BEGIN
    IF NEW.removed_at IS NOT NULL OR NEW.removed_by_id IS NOT NULL THEN
        RAISE EXCEPTION 'A diagnosis draft is saved before it is removed.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosis_starts_open
    BEFORE INSERT ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosis_starts_open();

CREATE FUNCTION signout_diagnosispart_links_own_case() RETURNS trigger AS $$
DECLARE
    draft record;
BEGIN
    SELECT case_id, removed_at INTO draft FROM signout_diagnosis WHERE id = NEW.diagnosis_id;
    IF NOT FOUND OR draft.removed_at IS NOT NULL THEN
        RAISE EXCEPTION 'A part is linked only to a diagnosis draft in force.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cases_part WHERE id = NEW.part_id AND case_id = draft.case_id)
    THEN
        RAISE EXCEPTION 'A diagnosis covers parts of its own case only.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'A part link is made in force; it is released later.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosispart_links_own_case
    BEFORE INSERT ON signout_diagnosispart
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosispart_links_own_case();

CREATE FUNCTION signout_diagnosispart_is_kept() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A part link is never deleted: it is released.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.diagnosis_id IS DISTINCT FROM OLD.diagnosis_id
        OR NEW.part_id IS DISTINCT FROM OLD.part_id
        OR NEW.linked_at IS DISTINCT FROM OLD.linked_at
        OR OLD.released_at IS NOT NULL THEN
        RAISE EXCEPTION 'A part link keeps its draft, part and time, and is released once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosispart_is_kept
    BEFORE UPDATE OR DELETE ON signout_diagnosispart
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosispart_is_kept();

CREATE FUNCTION signout_diagnosisrevision_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A revision of a diagnosis draft is kept as saved: never changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosisrevision_is_kept
    BEFORE UPDATE OR DELETE ON signout_diagnosisrevision
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosisrevision_is_kept();
"""

DROP = """
DROP TRIGGER IF EXISTS signout_diagnosisrevision_is_kept ON signout_diagnosisrevision;
DROP FUNCTION IF EXISTS signout_diagnosisrevision_is_kept();
DROP TRIGGER IF EXISTS signout_diagnosispart_is_kept ON signout_diagnosispart;
DROP FUNCTION IF EXISTS signout_diagnosispart_is_kept();
DROP TRIGGER IF EXISTS signout_diagnosispart_links_own_case ON signout_diagnosispart;
DROP FUNCTION IF EXISTS signout_diagnosispart_links_own_case();
DROP TRIGGER IF EXISTS signout_diagnosis_starts_open ON signout_diagnosis;
DROP FUNCTION IF EXISTS signout_diagnosis_starts_open();
DROP TRIGGER IF EXISTS signout_diagnosis_is_kept ON signout_diagnosis;
DROP FUNCTION IF EXISTS signout_diagnosis_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("signout", "0003_diagnosis"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
