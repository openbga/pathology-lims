"""Bind the exact independent review and decision to the original release.

The link, Report and original version guards in 0020 all call the same
currency check. Later versions keep 0021's frozen correction chain.
"""

from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models

RELEASE = import_module("reports.migrations.0020_gynecology_release")


def previous(sql, suffix):
    """Reuse only the named 0020 function, with its original signature and trigger."""
    start = sql.index(f"CREATE FUNCTION reports_gynecology_{suffix}(")
    end = sql.index("$$;", start) + 3
    return sql[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1) + "\n"


OLD_CURRENT = previous(RELEASE.GATES, "current")
OLD_LINK = previous(RELEASE.GATES, "link")
OLD_TIME = previous(RELEASE.PROJECTION, "recorded_at")
OLD_PROJECTION = previous(RELEASE.PROJECTION, "projection")

CURRENT = """
CREATE OR REPLACE FUNCTION reports_gynecology_current(link reports_gynecologyrelease)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM cytology_rescreen_state(link.case_id) s
        WHERE s.covered AND s.stage = 'clear' AND s.primary_id = link.screen_id
          AND s.route = link.route
          AND s.result_id IS NOT DISTINCT FROM link.result_id
          AND s.decision_id IS NOT DISTINCT FROM link.decision_id
          AND s.effective_interpretation_id = link.effective_interpretation_id
          AND link.authority_id IS NOT DISTINCT FROM (
              SELECT id FROM catalog_gynecologyauthority WHERE user_id = s.primary_author_id
              ORDER BY sequence DESC LIMIT 1
          )
    );
$$;
"""

# A decision can confirm either of the two choices. Hold both sets of
# parents together in ID order before the patient, then the case. That
# case lock also orders release against a late mark on another case.
LINK = OLD_LINK.replace(
    "WHERE r.id = screen.interpretation_id",
    """WHERE r.id = screen.interpretation_id
        OR r.id = (SELECT interpretation_id FROM cytology_rescreenresult WHERE id = NEW.result_id)""",
)

TIME = OLD_TIME.replace(
    "s.recorded_at, h.recorded_at,",
    """s.recorded_at, h.recorded_at,
        (SELECT greatest(r.recorded_at, i.created_at)
            FROM cytology_rescreen_state(s.case_id) r
            LEFT JOIN catalog_gynecologychoicerevision i ON i.id = r.result_effective_id),""",
)

# Preserve the original screen and all roster checks. Only the final
# interpretation is printed. Its selected revision can predate a compatible
# catalog edit, whose effective revision is retained in the release link.
PROJECTION = OLD_PROJECTION.replace(
    "reports_gynecology_choice(s.interpretation_id)",
    """reports_gynecology_choice(coalesce(
            (SELECT interpretation_id FROM cytology_rescreendecision WHERE id = link.decision_id),
            s.interpretation_id
        ))""",
)

if LINK == OLD_LINK or TIME == OLD_TIME or PROJECTION == OLD_PROJECTION:
    raise RuntimeError("Expected the 0020 choice locks, time floor and interpretation.")

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_gynecologyrelease, reports_report, reports_reportversion
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_gynecologyrelease
               WHERE result_id IS NOT NULL OR decision_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0022 with linked rescreening records.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cytology", "0008_rescreen"),
        ("reports", "0021_gynecology_amendments"),
    ]

    operations = [
        migrations.AddField(
            model_name="gynecologyrelease",
            name="result",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cytology.rescreenresult",
            ),
        ),
        migrations.AddField(
            model_name="gynecologyrelease",
            name="decision",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cytology.rescreendecision",
            ),
        ),
        migrations.RunSQL(
            CURRENT + LINK + TIME + PROJECTION,
            OLD_CURRENT + OLD_LINK + OLD_TIME + OLD_PROJECTION,
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
