"""The database rules of the stain and procedure catalog.

As for the reference lists (0003, whose two functions these triggers reuse): a stain's code and id
never change and a stain is never deleted, only retired. A stain revision is append-only: once
written it is never changed or deleted, so a slide or an order made against it reads what it was
made against.

A revision is written for its own stain and holds what that stain is as its row reads when the
revision is written: exactly the `pl.stain-revision/1` content of catalog.revisions (format, id,
code, name, kind, control slide and note), with the SHA-256 of that content's canonical text as
its checksum. It takes the next number of that stain's revisions (1 for the first). The database
refuses a revision that does not. A change of what a stain is (name, kind, control slide or note)
commits only with the revision that holds it: at commit, the stain's newest revision must hold
what the row says (a deferred constraint trigger), so a plain UPDATE that writes no revision is
refused. Retiring a stain, moving the default mark and the optimistic-lock counter write none.

`catalog_stain_checksum` writes the canonical text as catalog.revisions.canonical does: keys
sorted, no spaces, strings escaped by `to_json` (the same escapes as Python's json with
ensure_ascii=False), UTF-8.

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

CREATE FUNCTION catalog_stain_content(
    stain_id bigint, code text, name text, kind text, needs_control boolean, note text
) RETURNS jsonb AS $$
    SELECT jsonb_build_object(
        'format', 'pl.stain-revision/1',
        'stain', jsonb_build_object(
            'id', stain_id, 'code', code, 'name', name, 'kind', kind,
            'needs_control', needs_control, 'note', note
        )
    )
$$ LANGUAGE sql IMMUTABLE;

CREATE FUNCTION catalog_stain_checksum(
    stain_id bigint, code text, name text, kind text, needs_control boolean, note text
) RETURNS text AS $$
    SELECT encode(sha256(convert_to(format(
        '{"format":%s,"stain":{"code":%s,"id":%s,"kind":%s,"name":%s,"needs_control":%s,"note":%s}}',
        to_json('pl.stain-revision/1'::text), to_json(code), stain_id, to_json(kind),
        to_json(name), CASE WHEN needs_control THEN 'true' ELSE 'false' END, to_json(note)
    ), 'UTF8')), 'hex')
$$ LANGUAGE sql IMMUTABLE;

CREATE FUNCTION catalog_stain_revision_belongs() RETURNS trigger AS $$
DECLARE
    s catalog_stain%ROWTYPE;
    last_sequence integer;
BEGIN
    -- The stain's row is locked, so two revisions of one stain are numbered one after the other
    -- and the row cannot change between this check and the end of the insert.
    SELECT * INTO s FROM catalog_stain WHERE id = NEW.stain_id FOR UPDATE;
    IF NEW.data IS DISTINCT FROM catalog_stain_content(
        s.id, s.code, s.name, s.kind, s.needs_control, s.note
    ) THEN
        RAISE EXCEPTION 'A stain revision holds what its own stain is when it is written: its id, '
            'code, name, kind, control slide and note, in the format pl.stain-revision/1.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.data_sha256 IS DISTINCT FROM catalog_stain_checksum(
        s.id, s.code, s.name, s.kind, s.needs_control, s.note
    ) THEN
        RAISE EXCEPTION 'A stain revision''s checksum is the SHA-256 of its content.'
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

-- Checked at commit, when the change's revision has been written: the stain as it then reads
-- is what its newest revision holds.
CREATE FUNCTION catalog_stain_is_frozen() RETURNS trigger AS $$
DECLARE
    s catalog_stain%ROWTYPE;
    newest jsonb;
BEGIN
    SELECT * INTO s FROM catalog_stain WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    SELECT data INTO newest FROM catalog_stainrevision
        WHERE stain_id = NEW.id ORDER BY sequence DESC LIMIT 1;
    IF newest IS DISTINCT FROM catalog_stain_content(
        s.id, s.code, s.name, s.kind, s.needs_control, s.note
    ) THEN
        RAISE EXCEPTION 'A change of what a stain is (its name, kind, control slide or note) is '
            'saved with its next revision.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER catalog_stain_is_frozen
    AFTER UPDATE OF name, kind, needs_control, note ON catalog_stain
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (
        OLD.name IS DISTINCT FROM NEW.name
        OR OLD.kind IS DISTINCT FROM NEW.kind
        OR OLD.needs_control IS DISTINCT FROM NEW.needs_control
        OR OLD.note IS DISTINCT FROM NEW.note
    )
    EXECUTE FUNCTION catalog_stain_is_frozen();
"""
DROP = """
DROP TRIGGER IF EXISTS catalog_stain_is_frozen ON catalog_stain;
DROP FUNCTION IF EXISTS catalog_stain_is_frozen();
DROP TRIGGER IF EXISTS catalog_stainrevision_belongs ON catalog_stainrevision;
DROP FUNCTION IF EXISTS catalog_stain_revision_belongs();
DROP FUNCTION IF EXISTS catalog_stain_checksum(bigint, text, text, text, boolean, text);
DROP FUNCTION IF EXISTS catalog_stain_content(bigint, text, text, text, boolean, text);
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
