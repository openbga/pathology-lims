"""Diagnosis drafts by part (signout.models). Unapplying it while any draft or its history is
recorded is refused."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE signout_diagnosis, signout_diagnosispart, signout_diagnosisrevision
        IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0003 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM signout_diagnosis)
             + (SELECT count(*) FROM signout_diagnosispart)
             + (SELECT count(*) FROM signout_diagnosisrevision);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'signout.diagnosis')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'signout.diagnosis');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply signout.0003: % diagnosis drafts, links or revisions and % audit '
            'events or access records of them are recorded. Run manage.py migrate to keep them.',
            records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0002_case_database_rules"),
        ("signout", "0002_assignment_database_rules"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Diagnosis",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "text",
                    models.TextField(
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                        verbose_name="Diagnosis",
                    ),
                ),
                (
                    "microscopic",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=10000,
                        verbose_name="Microscopic description",
                    ),
                ),
                (
                    "comment",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the draft's history. Do not repeat the patient's name or identifiers here.",
                        max_length=4000,
                        verbose_name="Comment",
                    ),
                ),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("removed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "case",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="diagnoses",
                        to="cases.case",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "removed_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "updated_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name_plural": "diagnoses",
                "ordering": ["case", "pk"],
            },
        ),
        migrations.CreateModel(
            name="DiagnosisPart",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "linked_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                ("released_at", models.DateTimeField(blank=True, null=True)),
                (
                    "diagnosis",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="links",
                        to="signout.diagnosis",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="diagnosis_links",
                        to="cases.part",
                    ),
                ),
            ],
            options={
                "ordering": ["diagnosis", "part"],
            },
        ),
        migrations.CreateModel(
            name="DiagnosisRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("number", models.PositiveIntegerField(editable=False)),
                ("text", models.TextField(editable=False)),
                ("microscopic", models.TextField(blank=True, editable=False)),
                ("comment", models.TextField(blank=True, editable=False)),
                ("parts", models.CharField(editable=False, max_length=2200)),
                ("removed", models.BooleanField(default=False, editable=False)),
                (
                    "saved_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "diagnosis",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="signout.diagnosis",
                    ),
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
                "ordering": ["diagnosis", "number"],
            },
        ),
        migrations.AddConstraint(
            model_name="diagnosis",
            constraint=models.CheckConstraint(
                condition=models.Q(("text__regex", "\\S")), name="diagnosis_has_text"
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosis",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="diagnosis_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosis",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("removed_at__isnull", True), ("removed_by__isnull", True)),
                    models.Q(("removed_at__isnull", False), ("removed_by__isnull", False)),
                    _connector="OR",
                ),
                name="diagnosis_removed_whole",
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosispart",
            constraint=models.UniqueConstraint(
                condition=models.Q(("released_at__isnull", True)),
                fields=("part",),
                name="diagnosis_part_once",
                violation_error_message="Another diagnosis covers this part.",
            ),
        ),
        migrations.AddConstraint(
            model_name="diagnosisrevision",
            constraint=models.UniqueConstraint(
                fields=("diagnosis", "number"), name="diagnosis_revision_once"
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
