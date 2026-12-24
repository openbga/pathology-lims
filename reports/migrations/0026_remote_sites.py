"""The laboratory's remote sites, and the site each report version was reviewed at.

A version's document lists its own remote review and those named on the versions it builds on. Like its call log,
that section belongs to the issue: the rules that compare an issue with its source, and those that
list the sections a reviewed original can have, leave it to the check below.
"""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models

RULES = r"""
-- A printed code means one record for good.
CREATE FUNCTION reports_remotesite_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR NEW.id <> OLD.id OR NEW.code <> OLD.code
        OR NEW.revision <> OLD.revision + 1 THEN
        RAISE EXCEPTION 'Keep each remote site and its code, and number each change.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_remotesite_is_kept BEFORE UPDATE OR DELETE ON reports_remotesite
    FOR EACH ROW EXECUTE FUNCTION reports_remotesite_is_kept();

-- An addendum repeats the remote reviews its source lists. An amendment also repeats those of the
-- version it replaces. Each issue adds its own site, if it has one.
-- The case is already held by reports_reportversion_follows_history.
CREATE FUNCTION reports_reportversion_remote_site() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    own jsonb;
    expected jsonb;
BEGIN
    IF NEW.remote_site_id IS NOT NULL THEN
        SELECT jsonb_build_object('version', NEW.number, 'sequence', NEW.sequence, 'code', code)
            INTO own FROM reports_remotesite WHERE id = NEW.remote_site_id AND is_active FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Choose an active remote site.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    END IF;
    SELECT jsonb_agg(entry ORDER BY (entry ->> 'sequence')::integer) INTO expected FROM (
        SELECT DISTINCT e.entry FROM reports_reportversion v,
            jsonb_array_elements(v.content::jsonb -> 'remote_reviews') AS e(entry)
        WHERE NEW.kind <> 'original'
            AND v.id IN (reports_shared_source(NEW.report_id), NEW.replaces_id)
        UNION ALL
        SELECT own WHERE own IS NOT NULL
    ) reviews;
    IF NOT (NEW.content IS JSON OBJECT WITH UNIQUE KEYS)
        OR NEW.content::jsonb -> 'remote_reviews' IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'List this issue''s remote review and those of the versions it builds on.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_reportversion_remote_site BEFORE INSERT ON reports_reportversion
    FOR EACH ROW EXECUTE FUNCTION reports_reportversion_remote_site();
"""

DROP = """
DROP TRIGGER reports_reportversion_remote_site ON reports_reportversion;
DROP FUNCTION reports_reportversion_remote_site();
DROP TRIGGER reports_remotesite_is_kept ON reports_remotesite;
DROP FUNCTION reports_remotesite_is_kept();
"""

# The one changed expression in each rule, by function.
ISSUE_SECTIONS = (
    (
        "reports_reportversion_supplements",
        "NEW.content::jsonb - 'call_log';",
        "NEW.content::jsonb - ARRAY['call_log', 'remote_reviews'];",
    ),
    (
        "reports_reportversion_supplements",
        "source.content::jsonb - 'call_log';",
        "source.content::jsonb - ARRAY['call_log', 'remote_reviews'];",
    ),
    *(
        (
            f"reports_reportversion_reviewed_{workflow}",
            "'call_log']) <> '{}'::jsonb",
            "'call_log', 'remote_reviews']) <> '{}'::jsonb",
        )
        for workflow in ("consultation", "cytology", "gynecology", "intraoperative")
    ),
)


def _rewrite(schema_editor, changes):
    """Change one expression of an installed rule, keeping the rest of it as it stands."""
    with schema_editor.connection.cursor() as cursor:
        for name, old, new in changes:
            cursor.execute("SELECT pg_get_functiondef(%s::regproc)", [name])
            definition = cursor.fetchone()[0]
            if definition.count(old) != 1:
                raise RuntimeError(f"Expected one list of issue sections in {name}.")
            cursor.execute(definition.replace(old, new))


def allow_section(apps, schema_editor):
    _rewrite(schema_editor, ISSUE_SECTIONS)


def refuse_section(apps, schema_editor):
    _rewrite(schema_editor, [(name, new, old) for name, old, new in ISSUE_SECTIONS])


REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_reportversion, reports_remotesite IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_remotesite) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0026 while remote sites are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0025_intraoperative_release"),
    ]

    operations = [
        migrations.CreateModel(
            name="RemoteSite",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. Reports print this code. Leave out names and places.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="People see this name with the code when they sign. Leave out the address.",
                        max_length=120,
                    ),
                ),
                (
                    "location",
                    models.CharField(
                        help_text="The address the code stands for. Only Laboratory supervisors and Administrators see it. Reports never print it.",
                        max_length=500,
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["code"],
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="remote_site_active_name",
                        violation_error_message="An active remote site already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="remote_site_code",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="remote_site_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("location__regex", "\\S")), name="remote_site_location"
                    ),
                ],
            },
        ),
        migrations.AddField(
            model_name="reportversion",
            name="remote_site",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="versions",
                to="reports.remotesite",
            ),
        ),
        migrations.RunSQL(RULES, DROP),
        migrations.RunPython(allow_section, refuse_section),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
