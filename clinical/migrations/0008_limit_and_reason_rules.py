"""The database rule of a result value, now that a field can have no result (clinical.models).

It is migration 0004's rule with one more case: a field of any kind can hold the reason its result
cannot be given in place of a value. The table's own constraints (migration 0007) keep a comparator
beside a number only, and nothing beside a reason. Unapplying is refused while a result has a limit
or a reason: the rows would read as plain numbers and empty texts without them.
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
        WHEN 'numeric' THEN NEW.number <> 'NaN'
            AND NEW.number = round(NEW.number, (line ->> 'decimals')::integer)
        WHEN 'choice' THEN NEW.number IS NULL AND line -> 'choices' ? NEW.text
        WHEN 'text' THEN NEW.number IS NULL
    END, false) THEN
        RAISE EXCEPTION 'A result value is of a field of the test as ordered, and of its kind.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""
REVERSE = (
    """
DO $$
BEGIN
    LOCK TABLE clinical_clinicalresultvalue IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM clinical_clinicalresultvalue WHERE comparator <> '' OR not_given <> ''
    ) THEN
        RAISE EXCEPTION 'Refusing to unapply clinical.0008: limits or reasons are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""
    + FUNCTION
)


class Migration(migrations.Migration):
    dependencies = [("clinical", "0007_limits_and_reasons")]

    operations = [migrations.RunSQL(CREATE, REVERSE)]
