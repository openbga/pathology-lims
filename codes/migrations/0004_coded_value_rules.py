"""The database rules of coded part sites and diagnoses (codes.models.CodedValue).

A coded value is never deleted. Once written, its only change is its removal: who removed it,
when and why, written once on a value still in force; nothing else of the row ever changes, so
what was chosen, by whom and when, and the code system, version, code and display text it kept
stay as written. A coded value names a part or a diagnosis draft of its own case. codes.coding
never does otherwise; the database refuses it whatever path makes the change. reset_demo and the
test runner's flush empty the table with TRUNCATE, which fires no trigger.

Unapplying is refused while the database holds a coded value: the rules stay with the records
they protect. An empty database reverses cleanly.
"""

from django.db import migrations

CREATE = """
CREATE FUNCTION codes_codedvalue_is_kept() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A coded value is removed with a reason, never deleted.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
        OR (to_jsonb(NEW) - 'removed_at' - 'removed_by_id' - 'removal_reason')
            IS DISTINCT FROM (to_jsonb(OLD) - 'removed_at' - 'removed_by_id' - 'removal_reason')
    THEN
        RAISE EXCEPTION 'A coded value never changes; it is removed once, with a reason.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION codes_codedvalue_names_its_case() RETURNS trigger AS $$
BEGIN
    IF (NEW.part_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM cases_part WHERE id = NEW.part_id AND case_id = NEW.case_id))
        OR (NEW.diagnosis_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM signout_diagnosis WHERE id = NEW.diagnosis_id AND case_id = NEW.case_id))
        OR NOT EXISTS (
            SELECT 1 FROM codes_concept c JOIN codes_codesystem s ON s.id = c.system_id
            WHERE c.id = NEW.concept_id AND c.code = NEW.code AND s.address = NEW.system_address)
    THEN
        RAISE EXCEPTION 'A coded value names a part or draft of its case, and its concept''s code.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER codes_codedvalue_is_kept BEFORE UPDATE OR DELETE ON codes_codedvalue
    FOR EACH ROW EXECUTE FUNCTION codes_codedvalue_is_kept();
CREATE TRIGGER codes_codedvalue_names_its_case BEFORE INSERT ON codes_codedvalue
    FOR EACH ROW EXECUTE FUNCTION codes_codedvalue_names_its_case();
"""

DROP = """
DROP TRIGGER IF EXISTS codes_codedvalue_names_its_case ON codes_codedvalue;
DROP TRIGGER IF EXISTS codes_codedvalue_is_kept ON codes_codedvalue;
DROP FUNCTION IF EXISTS codes_codedvalue_names_its_case();
DROP FUNCTION IF EXISTS codes_codedvalue_is_kept();
"""

# The last operation, so on the reverse it runs first, before any trigger is dropped.
REFUSE_WHILE_KEPT = """
DO $$
BEGIN
    LOCK TABLE codes_codedvalue IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM codes_codedvalue) THEN
        RAISE EXCEPTION 'codes.0004_coded_value_rules stays applied: the database holds coded '
            'values.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("codes", "0003_coded_values")]

    operations = [
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REFUSE_WHILE_KEPT),
    ]
