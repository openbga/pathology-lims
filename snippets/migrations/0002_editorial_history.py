"""Keep each snippet and all its revisions, including retirement.

Create the first revision in the identity's transaction. Future revisions take the next
number under the identity lock. No writer can update a revision or revive a retired snippet.
The test runner and demonstration reset use TRUNCATE, which fires none of these row triggers.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION snippets_record_is_fixed() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Text snippet identities and revisions cannot be changed or deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER snippets_identity_is_fixed
    BEFORE UPDATE OR DELETE ON snippets_snippet
    FOR EACH ROW EXECUTE FUNCTION snippets_record_is_fixed();
CREATE TRIGGER snippets_revision_is_fixed
    BEFORE UPDATE OR DELETE ON snippets_snippetrevision
    FOR EACH ROW EXECUTE FUNCTION snippets_record_is_fixed();

CREATE FUNCTION snippets_revision_follows() RETURNS trigger AS $$
DECLARE
    owner bigint;
    previous snippets_snippetrevision%ROWTYPE;
BEGIN
    SELECT owner_id INTO owner FROM snippets_snippet WHERE id = NEW.snippet_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'A text snippet revision must name an existing snippet.'
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    IF owner IS NOT NULL AND NEW.recorded_by_id <> owner THEN
        RAISE EXCEPTION 'A personal text snippet revision is recorded by its owner.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO previous FROM snippets_snippetrevision
        WHERE snippet_id = NEW.snippet_id ORDER BY sequence DESC LIMIT 1;
    IF NEW.sequence <> COALESCE(previous.sequence, 0) + 1 OR previous.retired THEN
        RAISE EXCEPTION 'Use the next revision number for an active text snippet.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.retired AND NEW.text IS DISTINCT FROM previous.text)
        OR (NOT NEW.retired AND NEW.text IS NOT DISTINCT FROM previous.text)
    THEN
        RAISE EXCEPTION 'An edit changes the text; a retirement retains it.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER snippets_revision_follows
    BEFORE INSERT ON snippets_snippetrevision
    FOR EACH ROW EXECUTE FUNCTION snippets_revision_follows();

CREATE FUNCTION snippets_first_revision_is_present() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM snippets_snippetrevision WHERE snippet_id = NEW.id AND sequence = 1
    ) THEN
        RAISE EXCEPTION 'Create a text snippet and its first revision together.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER snippets_first_revision_is_present
    AFTER INSERT ON snippets_snippet DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION snippets_first_revision_is_present();
"""

DROP = """
DROP TRIGGER snippets_first_revision_is_present ON snippets_snippet;
DROP FUNCTION snippets_first_revision_is_present();
DROP TRIGGER snippets_revision_follows ON snippets_snippetrevision;
DROP FUNCTION snippets_revision_follows();
DROP TRIGGER snippets_revision_is_fixed ON snippets_snippetrevision;
DROP TRIGGER snippets_identity_is_fixed ON snippets_snippet;
DROP FUNCTION snippets_record_is_fixed();
"""

REFUSE_WHILE_KEPT = """
DO $$
BEGIN
    LOCK TABLE snippets_snippet, snippets_snippetrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM snippets_snippet)
        OR EXISTS (SELECT 1 FROM snippets_snippetrevision)
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE object_type = 'snippets.snippet')
    THEN
        RAISE EXCEPTION 'Text snippet history exists. Leave the snippets migrations applied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("snippets", "0001_initial")]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REFUSE_WHILE_KEPT),
    ]
