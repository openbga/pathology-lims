"""The rules that tie a diagnosis draft, its revisions and its part links together.

0004 keeps each row as written. This migration makes the rows agree with one another, whatever
path writes them (signout.models.Diagnosis states the rules once). The order of a draft's changes
is their revision numbers, and the order of a case's draft history its revisions' case sequence:
never their times, which only must not go backwards and may tie (one clock reading per change,
signout.diagnosis).

- A draft starts at revision 1; each change takes the next number, at or after the time of the
  one before it (`updated_at` never decreases; a tie is accepted). Checked as the row is written.
- Revision 1 is the draft's creation: `created_at` and `created_by` are its time and author (a
  check constraint on the draft, with the check below that a change and its revision agree).
- Every change (insert, update, removal) is saved with the revision of its new number in the same
  transaction. Checked by DEFERRABLE INITIALLY DEFERRED constraint triggers, once the whole
  transaction is written, for each change on its own (NEW is the row as that change left it, so a
  correct last revision cannot hide a wrong earlier one): the revision holds the row's texts, who
  saved it (`updated_by`), when (`updated_at`), whether it removed the draft, and the parts its
  links cover just after the change, as their letters in letter order (cases_part.sequence). The
  links covering a part at revision N are those linked by a change numbered N or lower and not
  released by one numbered N or lower (`linked_in`, `released_in`). A draft in force covers at
  least one part. signout.diagnosis runs these checks before each change returns (SET CONSTRAINTS
  naming these triggers IMMEDIATE, then DEFERRED again, leaving the caller's other constraints as
  they were) so that a refusal reaches the person as a message; other writers meet them at commit.
- The draft's revisions are exactly 1 to its number: none missing, none saved before its change.
- A part link is made and released by changes of its draft: `linked_in` and `released_in` name
  them (the release a later one, a check constraint), and `linked_at` and `released_at` are their
  times. `linked_in` never changes; a link is released once (0004), its number and time together.
  A change that keeps a part neither releases nor links it again. A link made or released has the
  revisions it names checked again, so a link changed without the change of its draft disagrees
  with a revision and is refused.
- Removal is the last change: its time and author are the draft's (a check constraint), it leaves
  no link in force, its revision names the parts of the revision before it, and no revision and
  no change follows it (0004 keeps a removed draft as it is).
- Each revision belongs to its draft's case and takes the next number of the case's draft history
  (`case_sequence`, unique per case), at or after the time of every revision of the case before
  it (a tie is accepted). A revision saved without them (a direct write) is given its draft's case
  and that next number; a revision is saved after the one before it in its draft.
- A part's links follow one another in the case's draft history: a link is made by a revision
  later in it (a higher `case_sequence`) than the revision that released the part's link before
  it, whichever draft held that one, so two links of one part never cover it at once (each link
  spans the case sequences from the revision that made it to the one that released it, and those
  spans do not meet). Checked by the link's deferred trigger when a link is made or released, on
  the part's links as the whole transaction leaves them, so whatever order its rows were written
  in: a revision takes its case sequence as it is saved, and a writer that saves the receiving
  draft's revision before the release's is refused.
- The revision's parts hold every part of a case (a text column; "A, ..., ZZ" is 2,780
  characters).

These checks read other rows, so they decide only at READ COMMITTED (as signout.diagnosis does,
and cases_require_read_committed for cases). signout.diagnosis keeps the same rules and says why it
refuses; the database refuses whatever else writes the rows. Workflow (who drafts, on which case)
stays the service's. A refusal by a trigger here that checks a row as it is written names that
trigger (the error's constraint name), as a constraint's refusal names the constraint, so that a
log can name the rule without repeating its message.

This migration runs on tables created in the same `migrate`: 0003 to 0005 reach every
installation together, and none of them is on `main`. Its numbering of rows already written
(number_existing_rows) serves only the development databases of this pull request. A database
that applied an earlier text of this migration must be recreated: Django records 0005 as applied
and does not run it again, so such a database keeps the columns and rules of that text.

The numbering: each revision takes its draft's case and its place in the case's history in the
order the revisions were written (their ids, each draft's revisions in number order), whatever
their times; each link takes the numbers of the revisions that made and released it, read from
the parts the revisions name. Rows that do not agree with one another that way are refused,
naming the draft, and nothing is migrated. Rows written before are not checked again otherwise
(the order of a part's links in the case's history included). reset_demo and the test runner's flush empty the tables with TRUNCATE, which fires no trigger.
Unapplying this migration while any draft or its history is recorded is refused.
"""

import heapq
from collections import defaultdict

import django.db.models.deletion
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


class Disagreeing(Exception):
    pass


def _number_draft(draft, revisions, links):
    """(link id, linked_in, released_in) for each link of one draft, from the parts its revisions
    name: each run of revisions covering a part is one link, in the order the links were made."""
    numbers = [row["number"] for row in revisions]
    if numbers != list(range(1, draft["revision"] + 1)):
        raise Disagreeing("its revisions are not numbered 1 to its revision")
    if revisions[-1]["removed"] != (draft["removed_at"] is not None):
        raise Disagreeing("its last revision and its removal disagree")
    runs = defaultdict(list)  # letter: [[linked_in, released_in or None], ...]
    covered = set()
    for row in revisions:
        letters = set() if row["removed"] else {s for s in row["parts"].split(", ") if s}
        for letter in covered - letters:
            runs[letter][-1][1] = row["number"]
        for letter in letters - covered:
            runs[letter].append([row["number"], None])
        covered = letters
    times = {row["number"]: row["saved_at"] for row in revisions}
    by_letter = defaultdict(list)
    for link in links:  # in the order they were made (id)
        by_letter[link["designator"]].append(link)
    if set(by_letter) != set(runs):
        raise Disagreeing("its links and the parts its revisions name disagree")
    numbered = []
    for letter, made in by_letter.items():
        if len(made) != len(runs[letter]):
            raise Disagreeing(f"part {letter} has links its revisions do not name")
        for link, (linked_in, released_in) in zip(made, runs[letter], strict=True):
            if link["linked_at"] != times[linked_in] or (
                (released_in is None) != (link["released_at"] is None)
                or (released_in is not None and link["released_at"] != times[released_in])
            ):
                raise Disagreeing(f"a link of part {letter} disagrees with its revisions' times")
            numbered.append((linked_in, released_in, link["id"]))
    return numbered


def _rows(cursor, sql):
    cursor.execute(sql)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def number_existing_rows(apps, schema_editor):
    """Give the rows already written their case, case sequence and link numbers (see above)."""
    with schema_editor.connection.cursor() as cursor:
        drafts = {row["id"]: row for row in _rows(cursor, "SELECT * FROM signout_diagnosis")}
        cursor.execute("SELECT count(*) FROM signout_diagnosispart")
        if not drafts and not cursor.fetchone()[0]:
            return
        revisions = defaultdict(list)
        for row in _rows(
            cursor,
            "SELECT id, diagnosis_id, number, parts, removed, saved_at "
            "FROM signout_diagnosisrevision ORDER BY diagnosis_id, number",
        ):
            revisions[row["diagnosis_id"]].append(row)
        links = defaultdict(list)
        for row in _rows(
            cursor,
            "SELECT l.id, l.diagnosis_id, p.designator, l.linked_at, l.released_at "
            "FROM signout_diagnosispart l JOIN cases_part p ON p.id = l.part_id ORDER BY l.id",
        ):
            links[row["diagnosis_id"]].append(row)
        numbered_links = []
        by_case = defaultdict(list)
        for pk in sorted(set(drafts) | set(revisions) | set(links)):
            draft = drafts.get(pk)
            try:
                if draft is None or not revisions[pk]:
                    raise Disagreeing("it has no revision")
                numbered_links += _number_draft(draft, revisions[pk], links[pk])
            except Disagreeing as exc:
                raise RuntimeError(
                    f"signout.0005 cannot number diagnosis draft {pk}: {exc}. It was not written "
                    "by signout.diagnosis; nothing was migrated."
                ) from None
            by_case[draft["case_id"]].append(revisions[pk])
        # The case's history: its drafts' revisions in the order they were written (ids), each
        # draft's in number order.
        numbered_revisions = []
        for case_id, histories in by_case.items():
            heads = [(history[0]["id"], n, 0) for n, history in enumerate(histories)]
            heapq.heapify(heads)
            sequence = 0
            while heads:
                _id, n, at = heapq.heappop(heads)
                sequence += 1
                numbered_revisions.append((case_id, sequence, histories[n][at]["id"]))
                if at + 1 < len(histories[n]):
                    heapq.heappush(heads, (histories[n][at + 1]["id"], n, at + 1))
        # 0004 keeps a released link and every revision as written; these columns are new.
        cursor.execute(
            "ALTER TABLE signout_diagnosispart DISABLE TRIGGER signout_diagnosispart_is_kept"
        )
        cursor.execute(
            "ALTER TABLE signout_diagnosisrevision DISABLE TRIGGER signout_diagnosisrevision_is_kept"
        )
        cursor.executemany(
            "UPDATE signout_diagnosispart SET linked_in = %s, released_in = %s WHERE id = %s",
            numbered_links,
        )
        cursor.executemany(
            "UPDATE signout_diagnosisrevision SET case_id = %s, case_sequence = %s WHERE id = %s",
            numbered_revisions,
        )
        cursor.execute(
            "ALTER TABLE signout_diagnosispart ENABLE TRIGGER signout_diagnosispart_is_kept"
        )
        cursor.execute(
            "ALTER TABLE signout_diagnosisrevision ENABLE TRIGGER signout_diagnosisrevision_is_kept"
        )


CREATE = """
CREATE FUNCTION signout_diagnosis_steps_by_one() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.revision <> 1 THEN
        RAISE EXCEPTION 'A diagnosis draft starts at revision 1.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft takes the next revision number.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.updated_at < OLD.updated_at THEN
        RAISE EXCEPTION 'Each change of a diagnosis draft is recorded at or after the time of the '
            'one before it.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
-- After signout_diagnosis_is_kept and signout_diagnosis_starts_open (0004): triggers of one event
-- fire in name order, so 0004's messages come first.
CREATE TRIGGER signout_diagnosis_steps_by_one
    BEFORE INSERT OR UPDATE ON signout_diagnosis
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosis_steps_by_one();

-- A revision is of its draft's case and takes the next number of the case's draft history, at or
-- after the time of the case's revisions before it, after the revision before it in its draft.
-- Given no case or number, it takes them.
CREATE FUNCTION signout_diagnosisrevision_in_case_order() RETURNS trigger AS $$
DECLARE
    draft_case bigint;
    latest_sequence integer;
    latest_at timestamptz;
BEGIN
    SELECT case_id INTO draft_case FROM signout_diagnosis WHERE id = NEW.diagnosis_id;
    IF NOT FOUND THEN
        RETURN NEW;  -- a revision of no draft: its foreign key refuses it
    END IF;
    IF NEW.case_id IS NULL THEN
        NEW.case_id := draft_case;
    ELSIF NEW.case_id <> draft_case THEN
        RAISE EXCEPTION 'A revision of a diagnosis draft is of its draft''s case.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.number > 1 AND NOT EXISTS (
        SELECT 1 FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.diagnosis_id AND number = NEW.number - 1
    ) THEN
        RAISE EXCEPTION 'A revision of a diagnosis draft is saved after the one before it.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    SELECT max(case_sequence), max(saved_at) INTO latest_sequence, latest_at
        FROM signout_diagnosisrevision WHERE case_id = NEW.case_id;
    IF NEW.case_sequence IS NULL THEN
        NEW.case_sequence := coalesce(latest_sequence, 0) + 1;
    ELSIF NEW.case_sequence <> coalesce(latest_sequence, 0) + 1 THEN
        RAISE EXCEPTION 'A revision takes the next number of its case''s draft history.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF NEW.saved_at < latest_at THEN
        RAISE EXCEPTION 'A case''s draft history is recorded in time order: a revision is saved '
            'at or after the time of the case''s latest.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosisrevision_in_case_order
    BEFORE INSERT ON signout_diagnosisrevision
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosisrevision_in_case_order();

-- After signout_diagnosispart_is_kept (0004), which keeps the rest of a link and releases it once.
CREATE FUNCTION signout_diagnosispart_keeps_its_change() RETURNS trigger AS $$
BEGIN
    IF NEW.linked_in IS DISTINCT FROM OLD.linked_in THEN
        RAISE EXCEPTION 'A part link keeps the change of its draft that made it.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER signout_diagnosispart_keeps_its_change
    BEFORE UPDATE ON signout_diagnosispart
    FOR EACH ROW EXECUTE FUNCTION signout_diagnosispart_keeps_its_change();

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

-- Revision `number` names the parts its draft's links cover just after that change: the links
-- made by a change numbered `number` or lower and not released by one, as their letters in letter
-- order. A removal leaves none and names the parts of the revision before it.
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
        WHERE l.diagnosis_id = draft_id AND l.linked_in <= revision_number
            AND (l.released_in IS NULL OR l.released_in > revision_number);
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

-- A link is made and released by changes of its draft: by the revisions it names, at their times.
-- Those revisions are checked again: a link made or released changes the parts covered from the
-- revision that made or released it on, so one changed without that change disagrees with it.
-- The links of one part, of any draft of the case, follow one another in the case's draft history:
-- a link spans the case sequences from the revision that made it to the one that released it (no
-- end while in force), and two links of a part never meet, so a part is linked again only by a
-- revision later than the one that released it. Read from the part's links as the transaction
-- leaves them (NEW may be an earlier version of this link: made here and released later in the
-- same transaction), once the transaction is written, so whatever order its rows were written in.
CREATE FUNCTION signout_diagnosispart_follows_change() RETURNS trigger AS $$
BEGIN
    PERFORM signout_diagnosis_require_read_committed();
    IF NOT EXISTS (
        SELECT 1 FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.diagnosis_id AND number = NEW.linked_in
            AND saved_at = NEW.linked_at
    ) THEN
        RAISE EXCEPTION 'A part is linked by a change of its draft: its revision number and time.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.released_in IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM signout_diagnosisrevision
        WHERE diagnosis_id = NEW.diagnosis_id AND number = NEW.released_in
            AND saved_at = NEW.released_at
    ) THEN
        RAISE EXCEPTION 'A part is released by a later change of its draft: its revision number '
            'and time.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT 1 FROM signout_diagnosispart other
        WHERE other.diagnosis_id = NEW.diagnosis_id AND other.part_id = NEW.part_id
            AND other.id <> NEW.id
            AND (other.released_in = NEW.linked_in OR other.linked_in = NEW.released_in)
    ) THEN
        RAISE EXCEPTION 'A part stays linked while its draft covers it: a change that keeps the '
            'part neither releases nor links it again.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (
        SELECT 1 FROM signout_diagnosispart this
        JOIN signout_diagnosisrevision this_made
            ON this_made.diagnosis_id = this.diagnosis_id AND this_made.number = this.linked_in
        LEFT JOIN signout_diagnosisrevision this_released
            ON this_released.diagnosis_id = this.diagnosis_id
                AND this_released.number = this.released_in
        JOIN signout_diagnosispart other ON other.part_id = this.part_id AND other.id <> this.id
        JOIN signout_diagnosisrevision other_made
            ON other_made.diagnosis_id = other.diagnosis_id AND other_made.number = other.linked_in
        LEFT JOIN signout_diagnosisrevision other_released
            ON other_released.diagnosis_id = other.diagnosis_id
                AND other_released.number = other.released_in
        WHERE this.id = NEW.id
            AND (this.released_in IS NULL
                OR other_made.case_sequence <= this_released.case_sequence)
            AND (other.released_in IS NULL
                OR this_made.case_sequence <= other_released.case_sequence)
    ) THEN
        RAISE EXCEPTION 'In the case''s draft history a part is linked again only after the change '
            'that released it: two links of one part never cover it at once.'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM signout_diagnosis_revision_covers(NEW.diagnosis_id, NEW.linked_in);
    IF NEW.released_in IS NOT NULL THEN
        PERFORM signout_diagnosis_revision_covers(NEW.diagnosis_id, NEW.released_in);
    END IF;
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
DROP TRIGGER IF EXISTS signout_diagnosispart_keeps_its_change ON signout_diagnosispart;
DROP FUNCTION IF EXISTS signout_diagnosispart_keeps_its_change();
DROP TRIGGER IF EXISTS signout_diagnosisrevision_in_case_order ON signout_diagnosisrevision;
DROP FUNCTION IF EXISTS signout_diagnosisrevision_in_case_order();
DROP TRIGGER IF EXISTS signout_diagnosis_steps_by_one ON signout_diagnosis;
DROP FUNCTION IF EXISTS signout_diagnosis_steps_by_one();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0002_case_database_rules"),
        ("signout", "0004_diagnosis_database_rules"),
    ]

    operations = [
        migrations.AlterField(
            model_name="diagnosisrevision",
            name="parts",
            field=models.TextField(editable=False),
        ),
        migrations.AddField(
            model_name="diagnosispart",
            name="linked_in",
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name="diagnosispart",
            name="released_in",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="diagnosisrevision",
            name="case",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cases.case",
            ),
        ),
        migrations.AddField(
            model_name="diagnosisrevision",
            name="case_sequence",
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.RunPython(number_existing_rows, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="diagnosispart",
            name="linked_in",
            field=models.PositiveIntegerField(editable=False),
        ),
        migrations.AlterField(
            model_name="diagnosisrevision",
            name="case",
            field=models.ForeignKey(
                editable=False,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cases.case",
            ),
        ),
        migrations.AlterField(
            model_name="diagnosisrevision",
            name="case_sequence",
            field=models.PositiveIntegerField(editable=False),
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
            model_name="diagnosis",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("revision__gt", 1),
                    models.Q(
                        ("created_at", models.F("updated_at")),
                        ("created_by", models.F("updated_by")),
                    ),
                    _connector="OR",
                ),
                name="diagnosis_created_by_its_first_save",
                violation_error_message="A draft's creation is its first revision: who saved it "
                "and when.",
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosispart",
            constraint=models.CheckConstraint(
                condition=models.Q(("linked_in__gte", 1)), name="diagnosis_part_linked_in"
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosispart",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("released_at__isnull", True), ("released_in__isnull", True)),
                    models.Q(
                        ("released_at__isnull", False),
                        ("released_in__gt", models.F("linked_in")),
                        ("released_in__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="diagnosis_part_released_whole",
                violation_error_message="A part is released by a later change of its draft: "
                "its number and time.",
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosisrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("number__gte", 1)), name="diagnosis_revision_number"
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosisrevision",
            constraint=models.UniqueConstraint(
                fields=("case", "case_sequence"), name="diagnosis_revision_case_order"
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosisrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("case_sequence__gte", 1)),
                name="diagnosis_revision_case_sequence",
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
