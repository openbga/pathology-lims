"""Assignments of a case to a pathologist (signout.models). Unapplying it while any assignment or
its history is recorded is refused."""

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
    LOCK TABLE signout_assignment IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying signout.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM signout_assignment);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type = 'signout.assignment')
            + (SELECT count(*) FROM core_accessrecord WHERE object_type = 'signout.assignment');
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply signout.0001: % assignments and % audit events or access '
            'records of them are recorded. Run manage.py migrate to keep them.',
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
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Assignment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField(editable=False)),
                (
                    "assigned_at",
                    models.DateTimeField(
                        default=django.utils.timezone.now, editable=False, verbose_name="Assigned"
                    ),
                ),
                (
                    "reason",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the case's assignment history. Do not repeat the patient's name or identifiers here.",
                        max_length=1000,
                    ),
                ),
                (
                    "assigned_by",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="assigned by",
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assignments",
                        to="cases.case",
                    ),
                ),
                (
                    "pathologist",
                    models.ForeignKey(
                        editable=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "replaces",
                    models.OneToOneField(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="replaced_by",
                        to="signout.assignment",
                    ),
                ),
            ],
            options={
                "ordering": ["case", "sequence"],
                "indexes": [
                    models.Index(fields=["pathologist", "case"], name="assignment_by_pathologist")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("case", "sequence"), name="assignment_sequence_once"
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("replaces__isnull", True)),
                        fields=("case",),
                        name="assignment_one_first",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("sequence", 1), ("replaces__isnull", True), ("reason", "")),
                            models.Q(
                                ("sequence__gt", 1),
                                ("replaces__isnull", False),
                                ("reason__regex", "\\S"),
                            ),
                            _connector="OR",
                        ),
                        name="assignment_chain",
                        violation_error_message="A case's first assignment has no reason; each later one replaces the one before, with a reason.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("replaces", models.F("pk")), _negated=True),
                        name="assignment_not_itself",
                    ),
                ],
            },
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
