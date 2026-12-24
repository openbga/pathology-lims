"""The laboratory's code for each section of a report version's data copy, as sets kept for good.

A set applies to the versions signed after it was saved. Every signature shares the laboratory row
from before it takes its version's id (reports.content.hold_sources), so holding that row alone,
then reading the newest id, leaves no version in between whatever path adds the set.
"""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

RULES = """
CREATE FUNCTION reports_sectioncodes_is_next() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    PERFORM FROM core_lab WHERE id = 1 FOR UPDATE;
    IF NOT FOUND
        OR NEW.revision <> (SELECT coalesce(max(revision), 0) + 1 FROM reports_sectioncodes)
        OR NEW.after_version <> (SELECT coalesce(max(id), 0) FROM reports_reportversion) THEN
        RAISE EXCEPTION 'Number each set of section codes, and start it after the newest report.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF jsonb_typeof(NEW.codes) <> 'object' THEN
        RAISE EXCEPTION 'Give each section one code.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    IF EXISTS (SELECT FROM jsonb_each(NEW.codes) AS c(section, code)
        WHERE jsonb_typeof(code) <> 'string' OR (code #>> '{}') !~ '^\\S{1,100}$') THEN
        RAISE EXCEPTION 'Give each section one code.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reports_sectioncodes_is_next BEFORE INSERT ON reports_sectioncodes
    FOR EACH ROW EXECUTE FUNCTION reports_sectioncodes_is_next();

CREATE FUNCTION reports_sectioncodes_is_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'A set of section codes is kept as saved.'
        USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
END;
$$;
CREATE TRIGGER reports_sectioncodes_is_kept BEFORE UPDATE OR DELETE ON reports_sectioncodes
    FOR EACH ROW EXECUTE FUNCTION reports_sectioncodes_is_kept();
"""

DROP = """
DROP TRIGGER reports_sectioncodes_is_kept ON reports_sectioncodes;
DROP FUNCTION reports_sectioncodes_is_kept();
DROP TRIGGER reports_sectioncodes_is_next ON reports_sectioncodes;
DROP FUNCTION reports_sectioncodes_is_next();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE reports_sectioncodes IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM reports_sectioncodes) THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0027 while section codes are recorded.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0026_remote_sites"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SectionCodes",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField(editable=False, unique=True)),
                ("system", models.CharField(blank=True, editable=False, max_length=255)),
                ("codes", models.JSONField(editable=False)),
                ("after_version", models.PositiveBigIntegerField(editable=False)),
                ("reason", models.TextField(editable=False, max_length=1000)),
                (
                    "saved_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "saved_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["revision"],
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="section_codes_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")), name="section_codes_reason"
                    ),
                ],
            },
        ),
        migrations.RunSQL(RULES, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
