"""Check the saved collection instant when PostgreSQL omits a named zone alias.

Replace just the field check shared by saving and signing. Keep the original
shared source, triggers and records in place in both directions.
"""

import json
from importlib import import_module
from importlib.resources import files

from django.db import migrations


def install_local_time(apps, schema_editor):
    """Freeze the IANA links from Python's fallback package, without copying clock rules.

    Some PostgreSQL installations omit legacy files such as CET. Prefer the
    original file when present, as older releases may have distinct history.
    The colon requests a file even if the name is also a fixed abbreviation.
    """
    source = files("tzdata.zoneinfo").joinpath("tzdata.zi")
    links = {}
    for line in source.read_text(encoding="utf-8").splitlines():
        if line.startswith("L "):
            _, target, alias = line.split()
            links[alias] = target
    schema_editor.execute(
        """CREATE FUNCTION reports_local_time(instant timestamptz, zone_name text)
        RETURNS timestamp AS $$
        DECLARE
            target text;
        BEGIN
            RETURN instant AT TIME ZONE (':' || zone_name);
        EXCEPTION WHEN invalid_parameter_value THEN
            target := %s::jsonb ->> zone_name;
            IF target IS NULL THEN
                RAISE;
            END IF;
            RETURN instant AT TIME ZONE (':' || target);
        END;
        $$ LANGUAGE plpgsql STABLE STRICT;""",
        [json.dumps(links, sort_keys=True)],
    )


def remove_local_time(apps, schema_editor):
    schema_editor.execute("DROP FUNCTION reports_local_time(timestamptz, text)")


# Take only reports_corrected_fields from the frozen SQL, excluding reports_shared_source.
CORRECTIONS = import_module("reports.migrations.0010_amendment_rules").CORRECTIONS
START = "CREATE FUNCTION reports_corrected_fields("
END = "$$ LANGUAGE plpgsql;"
LOOKUP = "collection_instant AT TIME ZONE (':' || collection_zone)"
if CORRECTIONS.count(START) != 1:
    raise RuntimeError("Expected one corrected fields function in reports.0010.")
start = CORRECTIONS.index(START)
end = CORRECTIONS.index(END, start) + len(END)
PREVIOUS = CORRECTIONS[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
if PREVIOUS.count(LOOKUP) != 1:
    raise RuntimeError("Expected one collection time check in reports.0010.")
UPDATED = PREVIOUS.replace(LOOKUP, "reports_local_time(collection_instant, collection_zone)", 1)


class Migration(migrations.Migration):
    dependencies = [("reports", "0011_amendment_contacts")]
    operations = [
        migrations.RunPython(install_local_time, remove_local_time),
        migrations.RunSQL(UPDATED, PREVIOUS),
    ]
