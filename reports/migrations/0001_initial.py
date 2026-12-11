"""A case's report, its signed versions and their PDFs (reports.models). Unapplying it while any
report, version or file, or any audit event or access record of one, is recorded is refused."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE reports_report, reports_reportversion, reports_reportfile
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying reports.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM reports_report)
             + (SELECT count(*) FROM reports_reportversion)
             + (SELECT count(*) FROM reports_reportfile);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'))
            + (SELECT count(*) FROM core_accessrecord WHERE object_type IN
                  ('reports.report', 'reports.reportversion', 'reports.reportfile'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply reports.0001: % reports, versions or files and % audit events '
            'or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cases", "0002_case_database_rules"),
        ("core", "0005_signed_out_meaning"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Report",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "case",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="report",
                        to="cases.case",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReportVersion",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField(editable=False)),
                (
                    "number",
                    models.CharField(
                        editable=False, max_length=30, unique=True, verbose_name="Version"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("original", "Original")], editable=False, max_length=20
                    ),
                ),
                ("content", models.TextField(editable=False)),
                (
                    "content_sha256",
                    models.CharField(editable=False, max_length=64, verbose_name="Content SHA-256"),
                ),
                ("signed_at", models.DateTimeField(editable=False, verbose_name="Signed")),
                (
                    "report",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="versions",
                        to="reports.report",
                    ),
                ),
                (
                    "signed_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="signed by",
                    ),
                ),
                (
                    "signoff",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.signoff",
                    ),
                ),
            ],
            options={
                "ordering": ["report", "sequence"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReportFile",
            fields=[
                (
                    "version",
                    models.OneToOneField(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="file",
                        serialize=False,
                        to="reports.reportversion",
                    ),
                ),
                ("pdf", models.BinaryField()),
                (
                    "pdf_sha256",
                    models.CharField(editable=False, max_length=64, verbose_name="PDF SHA-256"),
                ),
                ("size", models.PositiveIntegerField(editable=False)),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("size__gte", 1), ("size__lte", 10485760)),
                        name="report_file_size",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("pdf_sha256__regex", "^[0-9a-f]{64}$")),
                        name="report_file_sha256",
                    ),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.UniqueConstraint(
                fields=("report", "sequence"), name="report_version_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)), name="report_version_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["original"])), name="report_version_kind"
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("kind", "original"), ("sequence", 1)),
                    models.Q(("sequence__gt", 1), models.Q(("kind", "original"), _negated=True)),
                    _connector="OR",
                ),
                name="report_version_original_first",
                violation_error_message="A report's first version is its original, and only "
                "the first.",
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("number__regex", "^[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*$")
                ),
                name="report_version_number_format",
            ),
        ),
        migrations.AddConstraint(
            model_name="reportversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("content_sha256__regex", "^[0-9a-f]{64}$")),
                name="report_version_content_sha256",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
