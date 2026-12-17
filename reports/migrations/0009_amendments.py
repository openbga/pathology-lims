"""Keep the laboratory's category selections and protect issued versions and draft history."""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

CREATE = r"""
CREATE FUNCTION reports_keep_category_revision() RETURNS trigger AS $$
BEGIN
    IF (TG_OP = 'INSERT' AND NEW.revision <> 1) OR
       (TG_OP = 'UPDATE' AND (
           NEW.id <> OLD.id OR NEW.code <> OLD.code OR NEW.revision <> OLD.revision + 1
           OR (NEW.name, NEW.is_active) = (OLD.name, OLD.is_active)
       )) OR normalize(NEW.name, NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Keep the category code and number each change to its wording or status.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    INSERT INTO reports_amendmentcategoryrevision(category_id, revision, code, name, is_active)
        VALUES (NEW.id, NEW.revision, NEW.code, NEW.name, NEW.is_active);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_keep_category_revision AFTER INSERT OR UPDATE ON reports_amendmentcategory
    FOR EACH ROW EXECUTE FUNCTION reports_keep_category_revision();
CREATE FUNCTION reports_category_revision_matches() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM reports_amendmentcategory
        WHERE id = NEW.category_id AND revision = NEW.revision AND code = NEW.code
            AND name = NEW.name AND is_active = NEW.is_active
    ) THEN
        RAISE EXCEPTION 'Only a category change creates a revision.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER reports_category_revision_matches BEFORE INSERT ON reports_amendmentcategoryrevision
    FOR EACH ROW EXECUTE FUNCTION reports_category_revision_matches();
CREATE TRIGGER reports_category_kept BEFORE DELETE ON reports_amendmentcategory
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER reports_category_history BEFORE UPDATE OR DELETE ON reports_amendmentcategoryrevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER reports_draft_history BEFORE UPDATE OR DELETE ON reports_amendmentdraft
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER reports_revision_history BEFORE UPDATE OR DELETE ON reports_amendmentrevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

DROP = """
DROP TRIGGER reports_revision_history ON reports_amendmentrevision;
DROP TRIGGER reports_draft_history ON reports_amendmentdraft;
DROP TRIGGER reports_category_history ON reports_amendmentcategoryrevision;
DROP TRIGGER reports_category_kept ON reports_amendmentcategory;
DROP TRIGGER reports_category_revision_matches ON reports_amendmentcategoryrevision;
DROP FUNCTION reports_category_revision_matches();
DROP TRIGGER reports_keep_category_revision ON reports_amendmentcategory;
DROP FUNCTION reports_keep_category_revision();
"""

REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE core_signoff, reports_reportversion, reports_amendmentcategory,
        reports_amendmentcategoryrevision, reports_amendmentdraft, reports_amendmentrevision
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying reports.0009 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM reports_amendmentcategory)
        OR EXISTS (SELECT 1 FROM reports_amendmentcategoryrevision)
        OR EXISTS (SELECT 1 FROM reports_amendmentdraft)
        OR EXISTS (SELECT 1 FROM reports_amendmentrevision)
        OR EXISTS (SELECT 1 FROM reports_reportversion WHERE kind = 'amendment')
        OR EXISTS (SELECT 1 FROM core_signoff WHERE meaning = 'amendment_signed')
        OR EXISTS (SELECT 1 FROM core_auditevent WHERE starts_with(object_type, 'reports.amendment')
            OR action IN ('report.amendment_opened', 'report.amendment_saved',
                          'report.amendment_signed'))
        OR EXISTS (SELECT 1 FROM core_accessrecord WHERE starts_with(object_type, 'reports.amendment'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply reports.0009 while amendment history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0013_amendment_signed"),
        ("reports", "0008_report_addenda"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="AmendmentCategory",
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
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved.",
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
                        help_text="Clients can see this wording. Leave out names and identifying details.",
                        max_length=120,
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
            },
        ),
        migrations.CreateModel(
            name="AmendmentCategoryRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=120)),
                ("is_active", models.BooleanField()),
            ],
            options={
                "ordering": ["category_id", "revision"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="AmendmentDraft",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("opened_at", models.DateTimeField()),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="AmendmentRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("saved_at", models.DateTimeField()),
                ("category_revision", models.PositiveIntegerField()),
                ("category_code", models.CharField(max_length=20)),
                ("category_name", models.CharField(max_length=120)),
                ("reason", models.TextField(max_length=2000)),
                ("amendment_values", models.JSONField(editable=False)),
                ("changes", models.JSONField(editable=False)),
                ("has_identity", models.BooleanField(editable=False)),
            ],
            options={
                "ordering": ["draft_id", "revision"],
                "default_permissions": (),
            },
        ),
        migrations.RemoveConstraint(
            model_name="reportversion",
            name="report_version_kind",
        ),
        migrations.AddField(
            model_name="reportversion",
            name="replaces",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="replaced_by",
                to="reports.reportversion",
            ),
        ),
        migrations.AlterField(
            model_name="reportversion",
            name="kind",
            field=models.CharField(
                choices=[
                    ("original", "Original"),
                    ("addendum", "Addendum"),
                    ("amendment", "Amended report"),
                ],
                editable=False,
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentcategory",
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower("name"),
                condition=models.Q(("is_active", True)),
                name="amendment_category_active_name",
                violation_error_message="An active amendment category already has this name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentcategory",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                name="amendment_category_code",
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentcategory",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="amendment_category_name"
            ),
        ),
        migrations.AddField(
            model_name="amendmentcategoryrevision",
            name="category",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="revisions",
                to="reports.amendmentcategory",
            ),
        ),
        migrations.AddField(
            model_name="amendmentdraft",
            name="opened_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="amendmentdraft",
            name="target",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="amendment_drafts",
                to="reports.reportversion",
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="category",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="reports.amendmentcategory",
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="draft",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="revisions",
                to="reports.amendmentdraft",
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="saved_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="amendmentrevision",
            name="source",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="reports.reportversion",
            ),
        ),
        migrations.AddField(
            model_name="reportversion",
            name="amendment_revision",
            field=models.OneToOneField(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="issued_version",
                to="reports.amendmentrevision",
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["original", "addendum", "amendment"])),
                name="report_version_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("amendment_revision__isnull", False),
                        ("kind", "amendment"),
                        ("replaces__isnull", False),
                        ("supplements__isnull", True),
                    ),
                    models.Q(
                        ("amendment_revision__isnull", True),
                        ("replaces__isnull", True),
                        models.Q(
                            models.Q(("kind", "original"), ("supplements__isnull", True)),
                            models.Q(("kind", "addendum"), ("supplements__isnull", False)),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="report_version_links",
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentcategoryrevision",
            constraint=models.UniqueConstraint(
                fields=("category", "revision"), name="amendment_category_revision_once"
            ),
        ),
        migrations.AddIndex(
            model_name="amendmentdraft",
            index=models.Index(fields=["opened_by", "opened_at"], name="amendment_work_by_author"),
        ),
        migrations.AddConstraint(
            model_name="amendmentdraft",
            constraint=models.UniqueConstraint(
                fields=("target", "opened_by"), name="amendment_target_author_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentrevision",
            constraint=models.UniqueConstraint(
                fields=("draft", "revision"), name="amendment_revision_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="amendmentrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason__regex", "\\S")), name="amendment_reason"
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
