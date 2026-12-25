"""The database rules of export targets and outbound messages (outbound.models).

Neither is ever deleted. What a message carries, to where and why stays as queued, and once it is
settled (sent, failed or not sent) nothing about it changes. A resend repeats a settled message for
the same target and version. outbound's own code never does otherwise; the database refuses it
whatever path makes the change. reset_demo and the test runner's flush empty the tables with
TRUNCATE, which fires no trigger. Unapplying is refused while a message is recorded.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION outbound_record_is_kept() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'An export target is retired and an outbound message kept, never deleted.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outbound_target_is_kept BEFORE DELETE ON outbound_exporttarget
    FOR EACH ROW EXECUTE FUNCTION outbound_record_is_kept();
CREATE TRIGGER outbound_message_is_kept BEFORE DELETE ON outbound_outboundmessage
    FOR EACH ROW EXECUTE FUNCTION outbound_record_is_kept();

CREATE FUNCTION outbound_message_moves_on() RETURNS trigger AS $$
DECLARE
    delivery text[] := ARRAY['status', 'not_sent_reason', 'attempts', 'next_attempt_at',
        'first_attempt_at', 'last_attempt_at', 'last_error', 'settled_at'];
BEGIN
    IF OLD.status <> 'waiting' OR (to_jsonb(NEW) - delivery) IS DISTINCT FROM (to_jsonb(OLD) - delivery)
    THEN
        RAISE EXCEPTION 'An outbound message stays as queued, and as settled.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outbound_message_moves_on BEFORE UPDATE ON outbound_outboundmessage
    FOR EACH ROW EXECUTE FUNCTION outbound_message_moves_on();

CREATE FUNCTION outbound_message_repeats_its_own() RETURNS trigger AS $$
BEGIN
    IF NEW.resends_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM outbound_outboundmessage earlier
        WHERE earlier.id = NEW.resends_id AND earlier.status <> 'waiting'
            AND earlier.target_id = NEW.target_id AND earlier.version_id = NEW.version_id)
    THEN
        RAISE EXCEPTION 'A resend repeats a settled message for the same target and report.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER outbound_message_repeats_its_own BEFORE INSERT ON outbound_outboundmessage
    FOR EACH ROW EXECUTE FUNCTION outbound_message_repeats_its_own();
"""
REVERSE = """
DO $$
BEGIN
    LOCK TABLE outbound_outboundmessage IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM outbound_outboundmessage) THEN
        RAISE EXCEPTION 'Refusing to unapply outbound.0002: outbound messages are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER outbound_message_repeats_its_own ON outbound_outboundmessage;
DROP FUNCTION outbound_message_repeats_its_own();
DROP TRIGGER outbound_message_moves_on ON outbound_outboundmessage;
DROP FUNCTION outbound_message_moves_on();
DROP TRIGGER outbound_message_is_kept ON outbound_outboundmessage;
DROP TRIGGER outbound_target_is_kept ON outbound_exporttarget;
DROP FUNCTION outbound_record_is_kept();
"""


class Migration(migrations.Migration):
    dependencies = [("outbound", "0001_initial")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
