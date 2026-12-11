"""The rules that tie a diagnosis draft, its revisions and its part links together.

0004 keeps each row as written. This migration makes the rows agree with one another, whatever
path writes them (signout.models.Diagnosis states the rules once):

- A draft starts at revision 1; each change takes the next number and is recorded after the one
  before it (`updated_at` grows). Checked as the row is written.
- Every change (insert, update, removal) is saved with the revision of its new number in the same
  transaction. Checked at commit by DEFERRABLE INITIALLY DEFERRED constraint triggers, once the
  whole transaction is written, for each change on its own (NEW is the row as that change left
  it, so a correct last revision cannot hide a wrong earlier one): the revision holds the row's
  texts, who saved it (`updated_by`), when (`updated_at`), whether it removed the draft, and the
  parts its links cover just after the change, as their letters in letter order
  (cases_part.sequence). The links covering a part just after a change are those made at or
  before its time and not released by then. A draft in force covers at least one part.
- The draft's revisions are exactly 1 to its number: none missing, none saved before its change.
- A part link is made and released by changes of its draft, at their times: `linked_at` and
  `released_at` are the times of revisions of that draft, the release the later one, and a change
  that keeps a part neither releases nor links it again. Each link made or released has every
  revision from its making on checked again, so a link changed without the change of its draft
  disagrees with a revision and is refused at commit.
- Removal is the last change: its time and author are the draft's (a check constraint), it leaves
  no link in force, its revision names the parts of the revision before it, and no revision and
  no change follows it (0004 keeps a removed draft as it is).
- The revision's parts hold every part of a case (a text column; "A, ..., ZZ" is 2,780
  characters).

These checks read other rows, so they decide only at READ COMMITTED (as signout.diagnosis does,
and cases_require_read_committed for cases). signout.diagnosis keeps the same rules and says why it
refuses; the database refuses whatever else writes the rows. Workflow (who drafts, on which case)
stays the service's. Rows written before this migration were written by signout.diagnosis and are
not checked again. reset_demo and the test runner's flush empty the tables with TRUNCATE, which
fires no trigger. Unapplying this migration while any draft or its history is recorded is refused.
"""

from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE signout_diagnosis, signout_diagnosispart, signout_diagnosisrevision
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0005 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM signout_diagnosis)
             + (SELECT count(*) FROM signout_diagnosispart)
             + (SELECT count(*) FROM signout_diagnosisrevision);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'signout.diagnosis')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'signout.diagnosis');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply signout.0005: % diagnosis drafts, links or revisions and % audit '
            'events or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""

CREATE = """
CREATE FUNCTION signout_diagnosis_steps_by_one() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.revision <> 1 THEN
        RAISE EXCEPTION 'A diagnosis draft starts at revision 1.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft takes the next revision number.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.updated_at <= OLD.updated_at THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft is recorded after the one before it.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
-- After signout_diagnosis_is_kept and signout_diagnosis_starts_open (0004): triggers of one event
-- fire in name order, so 0004's messages come first.
CREATE TRIGGER signout_diagnosis_steps_by_one
    BEFORE INSERT OR UPDATE ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosis_steps_by_one();

CREATE FUNCTION signout_diagnosis_require_read_committed() RETURNS void AS $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Diagnosis drafts are changed only at READ COMMITTED isolation.'
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$ LANGUAGE plpgsql;

-- The draft's revisions are exactly 1 to the draft's number: none missing, none saved before its
-- change (after a removal included).
CREATE FUNCTION signout_diagnosis_history_is_whole(draft_id bigint) RETURNS void AS $$
DECLARE
    now_revision integer;
    kept bigint;
    highest bigint;
BEGIN
    SELECT revision INTO now_revision FROM signout_diagnosis WHERE id = draft_id;
    IF NOT FOUND THEN
        RETURN;  -- a revision of no draft: its foreign key refuses it
    END IF;
    SELECT count(*), max(number) INTO kept, highest
        FROM signout_diagnosisrevision WHERE diagnosis_id = draft_id;
    IF highest > now_revision THEN
        RAISE EXCEPTION 'A revision of a diagnosis draft is saved with the change it records, '
            'never before it, and nothing follows a removal.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF kept <> now_revision THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft is saved with its revision, in the same '
            'transaction: its revisions run from 1 with no gap.'
            USING ERRCODE = 'check_violation';
    END IF;
END;
$$ LANGUAGE plpgsql;

-- Revision `number` names the parts its draft's links cover just after that change: the links made
-- at or before its time and not released by then, as their letters in letter order. A removal
-- leaves none and names the parts of the revision before it.
CREATE FUNCTION signout_diagnosis_revision_covers(draft_id bigint, revision_number integer)
RETURNS void AS $$
DECLARE
    r signout_diagnosisrevision%ROWTYPE;
    covered text;
    before text;
BEGIN
    SELECT * INTO r FROM signout_diagnosisrevision
        WHERE diagnosis_id = draft_id AND number = revision_number;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft is saved with its revision, in the same '
            'transaction: its revisions run from 1 with no gap.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT string_agg(p.designator, ', ' ORDER BY p.sequence) INTO covered
        FROM signout_diagnosispart l JOIN cases_part p ON p.id = l.part_id
        WHERE l.diagnosis_id = draft_id AND l.linked_at <= r.saved_at
            AND (l.released_at IS NULL OR l.released_at > r.saved_at);
    IF NOT r.removed THEN
        IF covered IS NULL THEN
            RAISE EXCEPTION 'A diagnosis draft in force covers at least one part.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF r.parts IS DISTINCT FROM covered THEN
            RAISE EXCEPTION 'A revision names the parts its draft covers after the change, in '
                'letter order.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        IF covered IS NOT NULL THEN
            RAISE EXCEPTION 'The removal of a diagnosis draft releases every part.'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT parts INTO before FROM signout_diagnosisrevision
            WHERE diagnosis_id = draft_id AND number = revision_number - 1;
        IF r.parts IS DISTINCT FROM before THEN
            RAISE EXCEPTION 'The removal of a diagnosis draft names the parts it covered until then.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- Each change of a draft (NEW: the row as that change left it, a change before the last one of a
-- transaction included) and the revision of its number agree.
CREATE FUNCTION signout_diagnosis_change_is_saved() RETURNS trigger AS $$
DECLARE
    r signout_diagnosisrevision%ROWTYPE;
BEGIN
    PERFORM signout_diagnosis_require_read_committed();
    SELECT * INTO r FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.id AND number = NEW.revision;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft is saved with its revision, in the same '
            'transaction: its revisions run from 1 with no gap.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF r.text IS DISTINCT FROM NEW.text
        OR r.microscopic IS DISTINCT FROM NEW.microscopic
        OR r.comment IS DISTINCT FROM NEW.comment
        OR r.saved_by_id IS DISTINCT FROM NEW.updated_by_id
        OR r.saved_at IS DISTINCT FROM NEW.updated_at
        OR r.removed IS DISTINCT FROM (NEW.removed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'A revision holds the draft as its change left it: the diagnosis, '
            'microscopic description and comment, who saved it, when, and whether it removed '
            'the draft.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM signout_diagnosis_revision_covers(NEW.id, NEW.revision);
    PERFORM signout_diagnosis_history_is_whole(NEW.id);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER signout_diagnosis_change_is_saved
    AFTER INSERT OR UPDATE ON signout_diagnosis
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosis_change_is_saved();

CREATE FUNCTION signout_diagnosisrevision_follows_change() RETURNS trigger AS $$
BEGIN
    PERFORM signout_diagnosis_require_read_committed();
    PERFORM signout_diagnosis_history_is_whole(NEW.diagnosis_id);
    PERFORM signout_diagnosis_revision_covers(NEW.diagnosis_id, NEW.number);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER signout_diagnosisrevision_follows_change
    AFTER INSERT ON signout_diagnosisrevision
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosisrevision_follows_change();

-- A link is made and released by changes of its draft: at the time of one of its revisions, and
-- released by a later one. Every revision from the one that made it on is checked again, so a
-- link made or released without its change disagrees with the revision that names the parts.
CREATE FUNCTION signout_diagnosispart_follows_change() RETURNS trigger AS $$
DECLARE
    revision_number integer;
BEGIN
    PERFORM signout_diagnosis_require_read_committed();
    IF NOT EXISTS (
        SELECT 1 FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.diagnosis_id AND saved_at = NEW.linked_at
    ) THEN
        RAISE EXCEPTION 'A part is linked by a change of its draft, at that change''s time.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.released_at IS NOT NULL AND (
        NEW.released_at <= NEW.linked_at OR NOT EXISTS (
            SELECT 1 FROM signout_diagnosisrevision
            WHERE diagnosis_id = NEW.diagnosis_id AND saved_at = NEW.released_at
        )
    ) THEN
        RAISE EXCEPTION 'A part is released by a later change of its draft, at that change''s time.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT 1 FROM signout_diagnosispart other
        WHERE other.diagnosis_id = NEW.diagnosis_id AND other.part_id = NEW.part_id
            AND other.id <> NEW.id
            AND (other.released_at = NEW.linked_at OR other.linked_at = NEW.released_at)
    ) THEN
        RAISE EXCEPTION 'A part stays linked while its draft covers it: a change that keeps the '
            'part neither releases nor links it again.'
            USING ERRCODE = 'check_violation';
    END IF;
    FOR revision_number IN
        SELECT number FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.diagnosis_id AND saved_at >= NEW.linked_at
        ORDER BY number
    LOOP
        PERFORM signout_diagnosis_revision_covers(NEW.diagnosis_id, revision_number);
    END LOOP;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER signout_diagnosispart_follows_change
    AFTER INSERT OR UPDATE ON signout_diagnosispart
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosispart_follows_change();
"""

DROP = """
DROP TRIGGER IF EXISTS signout_diagnosispart_follows_change ON signout_diagnosispart;
DROP FUNCTION IF EXISTS signout_diagnosispart_follows_change();
DROP TRIGGER IF EXISTS signout_diagnosisrevision_follows_change ON signout_diagnosisrevision;
DROP FUNCTION IF EXISTS signout_diagnosisrevision_follows_change();
DROP TRIGGER IF EXISTS signout_diagnosis_change_is_saved ON signout_diagnosis;
DROP FUNCTION IF EXISTS signout_diagnosis_change_is_saved();
DROP FUNCTION IF EXISTS signout_diagnosis_revision_covers(bigint, integer);
DROP FUNCTION IF EXISTS signout_diagnosis_history_is_whole(bigint);
DROP FUNCTION IF EXISTS signout_diagnosis_require_read_committed();
DROP TRIGGER IF EXISTS signout_diagnosis_steps_by_one ON signout_diagnosis;
DROP FUNCTION IF EXISTS signout_diagnosis_steps_by_one();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("signout", "0004_diagnosis_database_rules"),
    ]

    operations = [
        migrations.AlterField(
            model_name="diagnosisrevision",
            name="parts",
            field=models.TextField(editable=False),
        ),
        migrations.AddConstraint(
            model_name="diagnosis",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("removed_at__isnull", True),
                    models.Q(
                        ("removed_at", models.F("updated_at")),
                        ("removed_by", models.F("updated_by")),
                    ),
                    _connector="OR",
                ),
                name="diagnosis_removed_by_its_change",
                violation_error_message="A removal is the draft's last change: its time and "
                "author.",
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosisrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("number__gte", 1)), name="diagnosis_revision_number"
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
