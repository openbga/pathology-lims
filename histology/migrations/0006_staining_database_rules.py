"""The database rules of staining, checking, rejecting and sending a case back.

A slide is cut first: it is saved with no step recorded. Each step is then recorded once and kept
as recorded, with who and when: stained, checked, rejected with its reason and whether it is to be
cut again. A rejected slide is not stained or checked afterwards. A slide cut again names the
rejected slide it replaces when it is saved, from the same block (or the same part, for a
preparation), and keeps it.

A case sent back to histology keeps its case, who sent it back, when and why; it is saved open and,
once marked ready again, stays so with who and when. Nothing is deleted.

histology.checking and histology.microtomy refuse these changes earlier, with a message; the
database refuses them whatever path makes the change. It does not decide workflow: who may record
a step, that the case is ready before it is sent back, that its slides are complete before it is
marked ready again, is the services' rule. Unapplying this migration while any step or send-back
or their history is recorded is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE histology_slide, histology_sendback IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying histology.0006 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM histology_slide
                 WHERE stained_at IS NOT NULL OR checked_at IS NOT NULL
                    OR rejected_at IS NOT NULL OR replaces_id IS NOT NULL)
             + (SELECT count(*) FROM histology_sendback);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'histology.sendback')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'histology.sendback')
            + (SELECT count(*) FROM core_auditevent
                WHERE object_type = 'histology.slide'
                  AND action IN ('slide.stained', 'slide.checked', 'slide.rejected',
                                 'slide.cut_again'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply histology.0006: % slides stained, checked, rejected or cut again '
            'or cases sent back, and % audit events or access records of them, are recorded. '
            'Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION histology_slide_starts_cut() RETURNS trigger AS $$
DECLARE
    replaced record;
BEGIN
    IF NEW.stained_at IS NOT NULL OR NEW.stained_by_id IS NOT NULL
        OR NEW.checked_at IS NOT NULL OR NEW.checked_by_id IS NOT NULL
        OR NEW.rejected_at IS NOT NULL OR NEW.rejected_by_id IS NOT NULL THEN
        RAISE EXCEPTION 'A slide is saved as cut; staining, checking and rejecting follow.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.replaces_id IS NOT NULL THEN
        SELECT part_id, block_id, rejected_at, to_cut_again INTO replaced
            FROM histology_slide WHERE id = NEW.replaces_id;
        IF NOT FOUND OR replaced.rejected_at IS NULL OR NOT replaced.to_cut_again THEN
            RAISE EXCEPTION 'A slide is cut again only in place of a rejected slide to cut again.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF replaced.part_id IS DISTINCT FROM NEW.part_id
            OR replaced.block_id IS DISTINCT FROM NEW.block_id THEN
            RAISE EXCEPTION 'A slide cut again comes from the block or part of the slide it '
                'replaces.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_slide_starts_cut
    BEFORE INSERT ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_slide_starts_cut();

CREATE FUNCTION histology_slide_steps_kept() RETURNS trigger AS $$
BEGIN
    IF NEW.replaces_id IS DISTINCT FROM OLD.replaces_id THEN
        RAISE EXCEPTION 'A slide cut again keeps the slide it replaces.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.stained_at IS NOT NULL AND (NEW.stained_at IS DISTINCT FROM OLD.stained_at
        OR NEW.stained_by_id IS DISTINCT FROM OLD.stained_by_id) THEN
        RAISE EXCEPTION 'A slide stays stained as recorded, with who and when.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.checked_at IS NOT NULL AND (NEW.checked_at IS DISTINCT FROM OLD.checked_at
        OR NEW.checked_by_id IS DISTINCT FROM OLD.checked_by_id) THEN
        RAISE EXCEPTION 'A slide stays checked as recorded, with who and when.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at
        OR NEW.rejected_by_id IS DISTINCT FROM OLD.rejected_by_id
        OR NEW.rejected_reason IS DISTINCT FROM OLD.rejected_reason
        OR NEW.to_cut_again IS DISTINCT FROM OLD.to_cut_again) THEN
        RAISE EXCEPTION 'A slide stays rejected as recorded, with who, when and why.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.rejected_at IS NOT NULL AND (NEW.stained_at IS DISTINCT FROM OLD.stained_at
        OR NEW.checked_at IS DISTINCT FROM OLD.checked_at) THEN
        RAISE EXCEPTION 'A rejected slide is not stained or checked afterwards.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_slide_steps_kept
    BEFORE UPDATE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_slide_steps_kept();

CREATE FUNCTION histology_sendback_starts_open() RETURNS trigger AS $$
BEGIN
    IF NEW.resolved_at IS NOT NULL OR NEW.resolved_by_id IS NOT NULL THEN
        RAISE EXCEPTION 'A case is sent back open; it is marked ready again later.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_sendback_starts_open
    BEFORE INSERT ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION histology_sendback_starts_open();

CREATE FUNCTION histology_sendback_is_kept() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.sent_at IS DISTINCT FROM OLD.sent_at
        OR NEW.sent_by_id IS DISTINCT FROM OLD.sent_by_id
        OR NEW.reason IS DISTINCT FROM OLD.reason THEN
        RAISE EXCEPTION 'A case sent back keeps its case, who sent it back, when and why.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.resolved_at IS NOT NULL AND (NEW.resolved_at IS DISTINCT FROM OLD.resolved_at
        OR NEW.resolved_by_id IS DISTINCT FROM OLD.resolved_by_id) THEN
        RAISE EXCEPTION 'A case marked ready again stays so, with who and when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_sendback_is_kept
    BEFORE UPDATE ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION histology_sendback_is_kept();

CREATE FUNCTION histology_sendback_is_not_deleted() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'A case sent back is never deleted.' USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_sendback_is_not_deleted
    BEFORE DELETE ON histology_sendback
    FOR EACH ROW EXECUTE FUNCTION histology_sendback_is_not_deleted();
"""

DROP = """
DROP TRIGGER IF EXISTS histology_sendback_is_not_deleted ON histology_sendback;
DROP FUNCTION IF EXISTS histology_sendback_is_not_deleted();
DROP TRIGGER IF EXISTS histology_sendback_is_kept ON histology_sendback;
DROP FUNCTION IF EXISTS histology_sendback_is_kept();
DROP TRIGGER IF EXISTS histology_sendback_starts_open ON histology_sendback;
DROP FUNCTION IF EXISTS histology_sendback_starts_open();
DROP TRIGGER IF EXISTS histology_slide_steps_kept ON histology_slide;
DROP FUNCTION IF EXISTS histology_slide_steps_kept();
DROP TRIGGER IF EXISTS histology_slide_starts_cut ON histology_slide;
DROP FUNCTION IF EXISTS histology_slide_starts_cut();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("histology", "0005_slide_staining"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
