"""Bind a relabelling confirmation to the received items under the existing case lock."""

from django.db import migrations, models

CREATE = """
-- The BEFORE INSERT history guards check READ COMMITTED and lock the case.
-- A correction takes the same lock. Count only corrections, including any
-- that share the conversation's timestamp but came after the confirmation.
CREATE FUNCTION requisitions_receipt_confirmation() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    conversation timestamptz;
    reviewed bigint;
    corrections bigint;
    latest timestamptz;
BEGIN
    IF TG_TABLE_NAME = 'requisitions_contact' THEN
        conversation := NEW.occurred_at;
        reviewed := NEW.receipt_corrections;
    ELSE
        SELECT occurred_at, receipt_corrections INTO conversation, reviewed
            FROM requisitions_contact WHERE id = NEW.confirmation_id;
    END IF;
    SELECT count(*), max(r.recorded_at) INTO corrections, latest
        FROM requisitions_deficiency i
        JOIN consultations_receiptline l ON l.consultation_id = i.case_id
        JOIN consultations_receiptrevision r ON r.line_id = l.id AND r.sequence > 1
        WHERE i.id = NEW.deficiency_id;
    IF reviewed IS DISTINCT FROM corrections OR conversation < latest THEN
        RAISE EXCEPTION 'Relabelling needs client confirmation of the current received items.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER requisitions_receipt_confirmation AFTER INSERT ON requisitions_contact
    FOR EACH ROW WHEN (NEW.result = 'confirmed')
    EXECUTE FUNCTION requisitions_receipt_confirmation();
CREATE TRIGGER requisitions_receipt_confirmation AFTER INSERT ON requisitions_decision
    FOR EACH ROW WHEN (NEW.outcome = 'relabel')
    EXECUTE FUNCTION requisitions_receipt_confirmation();
"""

DROP = """
DROP TRIGGER requisitions_receipt_confirmation ON requisitions_decision;
DROP TRIGGER requisitions_receipt_confirmation ON requisitions_contact;
DROP FUNCTION requisitions_receipt_confirmation();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE requisitions_contact, requisitions_decision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM requisitions_contact c
        JOIN requisitions_deficiency i ON i.id = c.deficiency_id
        JOIN consultations_consultation w ON w.case_id = i.case_id
        WHERE c.result = 'confirmed'
    ) THEN
        RAISE EXCEPTION 'Refusing to unapply requisitions.0004 while receipt confirmations exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("requisitions", "0003_report_guard"),
        ("consultations", "0002_intake_rules"),
    ]

    operations = [
        migrations.AddField(
            model_name="contact",
            name="receipt_corrections",
            field=models.PositiveBigIntegerField(db_default=0, default=0, editable=False),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
