"""The database rules of accounts, beside the tables of 0001 and 0002.

Sign-in history: the database writes each session's sign-in and sign-out to the history
(accounts_signinevent) and refuses UPDATE and DELETE on it, so entries are append-only.
Deactivation records refuse UPDATE and DELETE too. reset_demo empties both with TRUNCATE, which row
triggers do not see.
"""

from django.db import migrations

SIGN_IN_HISTORY = """
CREATE FUNCTION accounts_sign_in_event_guard() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'Sign-in history cannot be changed or deleted';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER accounts_sign_in_event_immutable BEFORE UPDATE OR DELETE
ON accounts_signinevent FOR EACH ROW EXECUTE FUNCTION accounts_sign_in_event_guard();

CREATE FUNCTION accounts_session_history() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO accounts_signinevent
      (user_id, occurred_at, kind, factor, ending, session, user_agent, address)
    VALUES (NEW.user_id, NEW.started_at,
            CASE WHEN NEW.ended_at IS NULL THEN 'signed_in' ELSE 'refused' END,
            NEW.factor, NEW.ending, NEW.id, NEW.user_agent, NEW.address);
  ELSE
    INSERT INTO accounts_signinevent
      (user_id, occurred_at, kind, factor, ending, session, user_agent, address)
    VALUES (NEW.user_id, NEW.ended_at, 'signed_out', '', NEW.ending, NEW.id, NEW.user_agent,
            NEW.address);
  END IF;
  RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER accounts_session_started AFTER INSERT ON accounts_accountsession
FOR EACH ROW EXECUTE FUNCTION accounts_session_history();
CREATE TRIGGER accounts_session_ended AFTER UPDATE OF ended_at ON accounts_accountsession
FOR EACH ROW WHEN (OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL)
EXECUTE FUNCTION accounts_session_history();
"""
SIGN_IN_HISTORY_REVERSE = """
DROP TRIGGER accounts_session_ended ON accounts_accountsession;
DROP TRIGGER accounts_session_started ON accounts_accountsession;
DROP FUNCTION accounts_session_history();
DROP TRIGGER accounts_sign_in_event_immutable ON accounts_signinevent;
DROP FUNCTION accounts_sign_in_event_guard();
"""

DEACTIVATION = """
CREATE FUNCTION accounts_deactivation_guard() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'A deactivation record cannot be changed or deleted';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER accounts_deactivation_immutable BEFORE UPDATE OR DELETE
ON accounts_deactivation FOR EACH ROW EXECUTE FUNCTION accounts_deactivation_guard();
"""
DEACTIVATION_REVERSE = """
DROP TRIGGER accounts_deactivation_immutable ON accounts_deactivation;
DROP FUNCTION accounts_deactivation_guard();
"""


class Migration(migrations.Migration):
    dependencies = [("accounts", "0002_initial")]

    operations = [
        migrations.RunSQL(SIGN_IN_HISTORY, SIGN_IN_HISTORY_REVERSE),
        migrations.RunSQL(DEACTIVATION, DEACTIVATION_REVERSE),
    ]
