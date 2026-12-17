"""The database rules of the working calendar and the turnaround targets.

As for the reference lists (0003, whose catalog_record_is_kept function these triggers reuse):
neither is ever deleted. A target is retired instead, and the calendar's one row is changed, so the
audit events recorded under each keep naming it. A target's id, case type and priority never
change once saved: a target that covered another case type or priority would read, in its
history, as the target it replaced. catalog.turnaround refuses those changes earlier; the
database refuses them whatever path makes the change. reset_demo and the test runner's flush
empty the tables with TRUNCATE, which fires no trigger.
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER catalog_workingcalendar_is_kept
    BEFORE DELETE ON catalog_workingcalendar
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('working calendar');
CREATE TRIGGER catalog_turnaroundtarget_is_kept
    BEFORE DELETE ON catalog_turnaroundtarget
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('turnaround target');

CREATE FUNCTION catalog_turnaroundtarget_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.case_type_id IS DISTINCT FROM OLD.case_type_id
        OR NEW.priority_id IS DISTINCT FROM OLD.priority_id THEN
        RAISE EXCEPTION 'A turnaround target keeps its case type and priority: retire it and '
            'add another instead.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_turnaroundtarget_is_fixed
    BEFORE UPDATE OF id, case_type_id, priority_id ON catalog_turnaroundtarget
    FOR EACH ROW EXECUTE FUNCTION catalog_turnaroundtarget_is_fixed();
"""
DROP = """
DROP TRIGGER IF EXISTS catalog_turnaroundtarget_is_fixed ON catalog_turnaroundtarget;
DROP FUNCTION IF EXISTS catalog_turnaroundtarget_is_fixed();
DROP TRIGGER IF EXISTS catalog_turnaroundtarget_is_kept ON catalog_turnaroundtarget;
DROP TRIGGER IF EXISTS catalog_workingcalendar_is_kept ON catalog_workingcalendar;
"""


class Migration(migrations.Migration):
    dependencies = [("catalog", "0006_turnaround")]

    operations = [migrations.RunSQL(CREATE, DROP)]
