"""The database rule of a result value, now that a field can have no result (clinical.models).

It is migration 0004's rule with two more cases: a number field can hold a limit in place of the
number, with no more decimal places than the field reports, and a field of any kind can hold the
reason its result cannot be given. The table's own constraints (migration 0007) keep a comparator
with its limit, and nothing beside a limit or a reason. Unapplying is refused while either is
recorded, here and in migration 0007, which drops the columns.
"""

from importlib import import_module

from django.db import migrations

EARLIER = import_module("clinical.migrations.0004_result_rules").CREATE
NAME = "FUNCTION clinical_value_is_kept()"
FUNCTION = (
    f"CREATE OR REPLACE {NAME}" + EARLIER.split(f"CREATE {NAME}")[1].split("CREATE TRIGGER")[0]
)

CREATE = """
CREATE OR REPLACE FUNCTION clinical_value_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    line jsonb;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'A clinical result never changes; a correction is recorded after it.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT entry INTO line
    FROM jsonb_array_elements(clinical_result_fields(NEW.result_id)) entry
    WHERE (entry ->> 'id')::bigint = NEW.field_id;
    IF line IS NULL OR NOT coalesce(NEW.not_given <> '' OR CASE line ->> 'kind'
        WHEN 'numeric' THEN coalesce(NEW.bound, NEW.number) <> 'NaN'
            AND coalesce(NEW.bound, NEW.number)
                = round(coalesce(NEW.bound, NEW.number), (line ->> 'decimals')::integer)
        WHEN 'choice' THEN coalesce(NEW.bound, NEW.number) IS NULL AND line -> 'choices' ? NEW.text
        WHEN 'text' THEN coalesce(NEW.bound, NEW.number) IS NULL
    END, false) THEN
        RAISE EXCEPTION 'A result value is of a field of the test as ordered, and of its kind.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""
REVERSE = import_module("clinical.migrations.0007_limits_and_reasons").GUARD + FUNCTION


class Migration(migrations.Migration):
    dependencies = [("clinical", "0007_limits_and_reasons")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
