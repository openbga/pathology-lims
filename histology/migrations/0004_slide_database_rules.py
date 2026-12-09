"""The database rules of slides.

A slide keeps its id, its part, its block, its number, its kind, its stain revision and who cut it
when. A slide cut
from a block belongs to the block's part. Its number is the next of its block when it is saved, or,
for a part's own preparation (no block), the next among the part's own preparations: the numbers
run 1, 2, 3 without a gap or a repeat. Nothing is deleted.

histology.microtomy refuses these changes earlier, with a message; the database refuses them
whatever path makes the change. It does not decide workflow: that a block is not withdrawn, or that
the person may cut, is the service's rule. Unapplying this migration while any slide or its history
exists is refused.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE histology_slide IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying histology.0004 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM histology_slide);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'histology.slide')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'histology.slide');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply histology.0004: % slides and % audit events or access records '
            'of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION histology_slide_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.part_id IS DISTINCT FROM OLD.part_id
        OR NEW.block_id IS DISTINCT FROM OLD.block_id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.kind IS DISTINCT FROM OLD.kind
        OR NEW.stain_revision_id IS DISTINCT FROM OLD.stain_revision_id
        OR NEW.cut_at IS DISTINCT FROM OLD.cut_at
        OR NEW.cut_by_id IS DISTINCT FROM OLD.cut_by_id THEN
        RAISE EXCEPTION 'A slide keeps its id, its part and block, its number, its kind and stain, '
            'and who cut it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_slide_is_fixed
    BEFORE UPDATE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_slide_is_fixed();

CREATE FUNCTION histology_slide_number_next() RETURNS trigger AS $$
BEGIN
    IF NEW.block_id IS NOT NULL THEN
        IF NEW.part_id IS DISTINCT FROM (
            SELECT part_id FROM histology_block WHERE id = NEW.block_id
        ) THEN
            RAISE EXCEPTION 'A slide cut from a block belongs to the block''s part.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.number IS DISTINCT FROM (
            SELECT coalesce(max(number), 0) + 1 FROM histology_slide
            WHERE block_id = NEW.block_id
        ) THEN
            RAISE EXCEPTION 'A slide''s number is the next of its block.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.number IS DISTINCT FROM (
        SELECT coalesce(max(number), 0) + 1 FROM histology_slide
        WHERE part_id = NEW.part_id AND block_id IS NULL
    ) THEN
        RAISE EXCEPTION 'A preparation''s number is the next of its part.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_slide_number_next
    BEFORE INSERT ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_slide_number_next();

CREATE FUNCTION histology_slide_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Slides are never deleted.' USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_slide_is_kept
    BEFORE DELETE ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_slide_is_kept();
"""

DROP = """
DROP TRIGGER IF EXISTS histology_slide_is_kept ON histology_slide;
DROP FUNCTION IF EXISTS histology_slide_is_kept();
DROP TRIGGER IF EXISTS histology_slide_number_next ON histology_slide;
DROP FUNCTION IF EXISTS histology_slide_number_next();
DROP TRIGGER IF EXISTS histology_slide_is_fixed ON histology_slide;
DROP FUNCTION IF EXISTS histology_slide_is_fixed();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("histology", "0003_slide"),
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
