"""The database rules of emergency access (emergency.models).

Each use, its early end and its review are history: the database refuses to change or delete a
row (core 0002's prevent_record_mutation), whatever path asks. An early end is refused unless it
falls within the use (after its start, before its time limit) and not ahead of the clock; a review
is refused when its reviewer is the person who used the access, when it is dated ahead of the clock,
or when the use had not ended by the review's own time (neither past its time limit nor ended
early by then). Both rules read other rows and refuse to run at an isolation stricter than READ
COMMITTED, where those reads could be stale. emergency.services refuses all of these
earlier, with a message. reset_demo, and the test runner's flush, empty the tables with TRUNCATE,
which fires no trigger.

Unapplying this migration, like 0001, is refused while any use, end, review or settings row, or the
recorded history of one, exists (GUARD, this migration's last operation, so it runs first when
going down). An empty database reverses cleanly.
"""

from django.db import migrations

TABLES = (
    "emergency_emergencyuse",
    "emergency_emergencyuseend",
    "emergency_emergencyreview",
    "emergency_emergencysettings",
)

RULES = """
CREATE TRIGGER emergency_use_immutable BEFORE UPDATE OR DELETE ON emergency_emergencyuse
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER emergency_use_end_immutable BEFORE UPDATE OR DELETE ON emergency_emergencyuseend
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER emergency_review_immutable BEFORE UPDATE OR DELETE ON emergency_emergencyreview
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION emergency_require_read_committed() RETURNS void AS $$
BEGIN
  IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
    RAISE EXCEPTION 'Emergency access is recorded at READ COMMITTED isolation.'
      USING ERRCODE = 'check_violation';
  END IF;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION emergency_end_allowed() RETURNS trigger AS $$
BEGIN
  PERFORM emergency_require_read_committed();
  IF NEW.ended_at > clock_timestamp() OR NOT EXISTS (
    SELECT 1 FROM emergency_emergencyuse used
    WHERE used.id = NEW.use_id
      AND used.started_at <= NEW.ended_at
      AND used.ends_at > NEW.ended_at
  ) THEN
    RAISE EXCEPTION 'An emergency access use is ended early only while it is in force'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER emergency_end_allowed BEFORE INSERT ON emergency_emergencyuseend
FOR EACH ROW EXECUTE FUNCTION emergency_end_allowed();

CREATE FUNCTION emergency_review_allowed() RETURNS trigger AS $$
BEGIN
  PERFORM emergency_require_read_committed();
  -- One clock names the moment: the review's own time, which comes at or after the end it
  -- reviews (its time limit, or an early end recorded before it) and never ahead of the clock.
  IF NEW.reviewed_at > clock_timestamp() OR NOT EXISTS (
    SELECT 1 FROM emergency_emergencyuse used
    WHERE used.id = NEW.use_id
      AND used.user_id <> NEW.reviewed_by_id
      AND (
        used.ends_at <= NEW.reviewed_at
        OR EXISTS (
          SELECT 1 FROM emergency_emergencyuseend ended
          WHERE ended.use_id = used.id AND ended.ended_at <= NEW.reviewed_at
        )
      )
  ) THEN
    RAISE EXCEPTION 'An emergency access use is reviewed once it has ended, by someone other than the person who used it'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER emergency_review_allowed BEFORE INSERT ON emergency_emergencyreview
FOR EACH ROW EXECUTE FUNCTION emergency_review_allowed();
"""

RULES_REVERSE = """
DROP TRIGGER emergency_review_allowed ON emergency_emergencyreview;
DROP FUNCTION emergency_review_allowed();
DROP TRIGGER emergency_end_allowed ON emergency_emergencyuseend;
DROP FUNCTION emergency_end_allowed();
DROP FUNCTION emergency_require_read_committed();
DROP TRIGGER emergency_review_immutable ON emergency_emergencyreview;
DROP TRIGGER emergency_use_end_immutable ON emergency_emergencyuseend;
DROP TRIGGER emergency_use_immutable ON emergency_emergencyuse;
"""


def guard(migration):
    """A plain-SQL refusal to unapply `migration` while emergency access holds anything."""
    return f"""
DO $$
BEGIN
    -- The count below must see what committed while this waited for the lock: READ COMMITTED.
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying emergency.{migration} requires READ COMMITTED isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- Wait for any transaction writing to these tables, then count what it committed; the
    -- migration's transaction keeps the lock until it ends, so nothing is written between this
    -- check and the drop.
    LOCK TABLE {", ".join(TABLES)} IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM emergency_emergencyuse)
        OR EXISTS (SELECT 1 FROM emergency_emergencyuseend)
        OR EXISTS (SELECT 1 FROM emergency_emergencyreview)
        OR EXISTS (SELECT 1 FROM emergency_emergencysettings)
        OR EXISTS (
            SELECT 1 FROM core_auditevent
            WHERE object_type IN ('emergency.emergencyuse', 'emergency.emergencysettings')
        )
    THEN
        RAISE EXCEPTION 'emergency.{migration} stays applied: the database holds emergency '
            'access records or settings, or the recorded history of one. Run '
            '"manage.py migrate emergency" if a migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_database_rules"),
        ("emergency", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(RULES, RULES_REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, guard("0002_database_rules")),
    ]
