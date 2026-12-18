"""Allow a printed part site to be cleared on a signed outside consultation."""

from importlib import import_module

from django.db import migrations

# Both draft and issue use the signed shared source. Only 0023's marked
# consultations carry this section, even when an older case has the same type.
PREVIOUS = import_module("reports.migrations.0021_gynecology_amendments").CORRECTIONS
SITE = "ARRAY['parts', (p.ord - 1)::text, 'site'], 200, true"
if PREVIOUS.count(SITE) != 1:
    raise RuntimeError("Expected one part site in the report amendment field list.")
CORRECTIONS = PREVIOUS.replace(
    SITE,
    "ARRAY['parts', (p.ord - 1)::text, 'site'], 200, NOT (source ? 'consultation')",
)

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_amendmentrevision IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM reports_amendmentrevision a, jsonb_each_text(a.amendment_values) kv
        WHERE kv.key LIKE 'site:%' AND kv.value = ''
    ) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0024 with a cleared consultation site.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("reports", "0023_consultation_release")]
    operations = [
        migrations.RunSQL(CORRECTIONS, PREVIOUS),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
