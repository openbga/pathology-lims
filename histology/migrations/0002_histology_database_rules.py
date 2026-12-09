"""The database rules of grossing records and blocks.

A grossing record keeps its id, its part and who grossed it when. A block keeps its id, its part,
its number and who created it when; its number is the next of its part when it is saved (one more
than the part's highest, so the numbers of a part run 1, 2, 3 without a gap or a repeat); once
withdrawn it stays withdrawn, with who, when and why. Nothing is deleted.

histology.services refuses these changes earlier, with a message; the database refuses them
whatever path makes the change (a save, queryset.update, raw SQL). It does not decide workflow:
that a part is grossed before blocks are added, or a block has no slide when it is withdrawn, is
the service's rule. Unapplying this migration while any grossing record, block or their history
exists is refused. reset_demo, and the test runner's flush, empty the tables with TRUNCATE, which
fires no trigger.
"""

from django.db import migrations

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE histology_grossing, histology_block IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying histology.0002 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM histology_grossing)
             + (SELECT count(*) FROM histology_block);
    events := (SELECT count(*) FROM core_auditevent
                WHERE object_type IN ('histology.grossing', 'histology.block'))
            + (SELECT count(*) FROM core_accessrecord
                WHERE object_type IN ('histology.grossing', 'histology.block'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply histology.0002: % grossing records or blocks and % audit '
            'events or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION histology_grossing_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.part_id IS DISTINCT FROM OLD.part_id
        OR NEW.grossed_at IS DISTINCT FROM OLD.grossed_at
        OR NEW.grossed_by_id IS DISTINCT FROM OLD.grossed_by_id THEN
        RAISE EXCEPTION 'A grossing record keeps its id, its part and who grossed it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_grossing_is_fixed
    BEFORE UPDATE OF id, part_id, grossed_at, grossed_by_id ON histology_grossing
    FOR EACH ROW EXECUTE FUNCTION histology_grossing_is_fixed();

CREATE FUNCTION histology_block_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.part_id IS DISTINCT FROM OLD.part_id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A block keeps its id, its part, its number and who created it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.withdrawn_at IS NOT NULL AND (
        NEW.withdrawn_at IS DISTINCT FROM OLD.withdrawn_at
        OR NEW.withdrawn_by_id IS DISTINCT FROM OLD.withdrawn_by_id
        OR NEW.withdrawn_reason IS DISTINCT FROM OLD.withdrawn_reason
    ) THEN
        RAISE EXCEPTION 'A withdrawn block stays withdrawn, with who withdrew it, when and why.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_block_is_fixed
    BEFORE UPDATE ON histology_block
    FOR EACH ROW EXECUTE FUNCTION histology_block_is_fixed();

CREATE FUNCTION histology_block_number_next() RETURNS trigger AS $$
BEGIN
    IF NEW.number IS DISTINCT FROM (
        SELECT coalesce(max(number), 0) + 1 FROM histology_block WHERE part_id = NEW.part_id
    ) THEN
        RAISE EXCEPTION 'A block''s number is the next of its part.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_block_number_next
    BEFORE INSERT ON histology_block
    FOR EACH ROW EXECUTE FUNCTION histology_block_number_next();

CREATE FUNCTION histology_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Grossing records and blocks are never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER histology_grossing_is_kept
    BEFORE DELETE ON histology_grossing
    FOR EACH ROW EXECUTE FUNCTION histology_record_is_kept();
CREATE TRIGGER histology_block_is_kept
    BEFORE DELETE ON histology_block
    FOR EACH ROW EXECUTE FUNCTION histology_record_is_kept();
"""

DROP = """
DROP TRIGGER IF EXISTS histology_block_is_kept ON histology_block;
DROP TRIGGER IF EXISTS histology_grossing_is_kept ON histology_grossing;
DROP FUNCTION IF EXISTS histology_record_is_kept();
DROP TRIGGER IF EXISTS histology_block_number_next ON histology_block;
DROP FUNCTION IF EXISTS histology_block_number_next();
DROP TRIGGER IF EXISTS histology_block_is_fixed ON histology_block;
DROP FUNCTION IF EXISTS histology_block_is_fixed();
DROP TRIGGER IF EXISTS histology_grossing_is_fixed ON histology_grossing;
DROP FUNCTION IF EXISTS histology_grossing_is_fixed();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("histology", "0001_initial"),
        ("core", "0002_database_rules"),  # core_accessrecord, which the reverse guard reads
    ]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        # Unapplying refuses while grossing records, blocks or their history exist, before any
        # rule is dropped.
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
