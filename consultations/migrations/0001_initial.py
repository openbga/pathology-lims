"""Add empty intake tables. Only the accession trigger in 0002 can open a consultation."""

import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

import cases.models

RULES = """
CREATE FUNCTION consultations_only_at_accession() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF pg_trigger_depth() < 2 OR NEW.transaction_id <> txid_current()
       OR EXISTS (SELECT FROM cases_part WHERE case_id = NEW.case_id) THEN
        RAISE EXCEPTION 'Only a new accession can open a consultation.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER consultations_only_at_accession BEFORE INSERT ON consultations_consultation
    FOR EACH ROW EXECUTE FUNCTION consultations_only_at_accession();
CREATE TRIGGER consultations_keep_route BEFORE UPDATE OR DELETE ON consultations_consultation
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER consultations_keep_source BEFORE UPDATE OR DELETE ON consultations_sourcerevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER consultations_keep_line BEFORE UPDATE OR DELETE ON consultations_receiptline
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER consultations_keep_revision BEFORE UPDATE OR DELETE ON consultations_receiptrevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE consultations_consultation IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent, core_accessrecord IN SHARE MODE;
    IF EXISTS (SELECT FROM consultations_consultation)
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type LIKE 'consultations.%')
       OR EXISTS (SELECT FROM core_accessrecord WHERE object_type LIKE 'consultations.%') THEN
        RAISE EXCEPTION 'Refusing to unapply consultations.0001 while consultation history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER consultations_only_at_accession ON consultations_consultation;
DROP FUNCTION consultations_only_at_accession();
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("clients", "0006_report_notices"),
        ("custody", "0001_initial"),
        ("histology", "0007_slide_period_indexes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Consultation",
            fields=[
                (
                    "case",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="consultation",
                        serialize=False,
                        to="cases.case",
                    ),
                ),
                (
                    "transaction_id",
                    models.BigIntegerField(db_default=cases.models.TransactionId(), editable=False),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReceiptLine",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("tissue", "Tissue container"),
                            ("block", "Block"),
                            ("slide", "Slide"),
                        ],
                        max_length=6,
                    ),
                ),
                ("received_at", models.DateTimeField()),
                (
                    "recorded_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), editable=False
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "block",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="receipt_line",
                        to="histology.block",
                    ),
                ),
                (
                    "consultation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="lines",
                        to="consultations.consultation",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="receipt_lines",
                        to="cases.part",
                    ),
                ),
                (
                    "placement",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.custodyevent",
                    ),
                ),
                (
                    "received_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "slide",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="receipt_line",
                        to="histology.slide",
                    ),
                ),
            ],
            options={
                "ordering": ("consultation", "sequence"),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ReceiptRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("designation", models.CharField(blank=True, max_length=120)),
                ("marking", models.CharField(blank=True, max_length=120)),
                ("description", models.CharField(blank=True, max_length=1000)),
                ("unmarked", models.BooleanField()),
                (
                    "recorded_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), editable=False
                    ),
                ),
                (
                    "reason",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "line",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="consultations.receiptline",
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="consultations.receiptrevision",
                    ),
                ),
            ],
            options={
                "ordering": ("line", "sequence"),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SourceRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("client_revision", models.PositiveIntegerField()),
                ("site_revision", models.PositiveIntegerField(null=True)),
                ("clinician_revision", models.PositiveIntegerField()),
                ("affiliation_revision", models.PositiveIntegerField()),
                ("reference", models.CharField(max_length=60)),
                (
                    "diagnosis",
                    models.TextField(
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=10000,
                    ),
                ),
                (
                    "recorded_at",
                    models.DateTimeField(
                        db_default=django.db.models.functions.datetime.Now(), editable=False
                    ),
                ),
                (
                    "reason",
                    models.TextField(
                        blank=True,
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                ("submission_digest", models.CharField(blank=True, editable=False, max_length=64)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "affiliation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clinicianaffiliation",
                    ),
                ),
                (
                    "client",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.client",
                    ),
                ),
                (
                    "clinician",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clinician",
                    ),
                ),
                (
                    "consultation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sources",
                        to="consultations.consultation",
                    ),
                ),
                (
                    "correction",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.casecorrection",
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="consultations.sourcerevision",
                    ),
                ),
                (
                    "site",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.clientsite",
                    ),
                ),
            ],
            options={
                "ordering": ("consultation", "sequence"),
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="receiptline",
            constraint=models.UniqueConstraint(
                fields=("consultation", "sequence"), name="consultation_line_order"
            ),
        ),
        migrations.AddConstraint(
            model_name="receiptline",
            constraint=models.UniqueConstraint(
                condition=models.Q(("kind", "tissue")),
                fields=("part",),
                name="consultation_tissue_once",
            ),
        ),
        migrations.AddConstraint(
            model_name="receiptline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("block", None), ("kind", "tissue"), ("slide", None)),
                    models.Q(("block__isnull", False), ("kind", "block"), ("slide", None)),
                    models.Q(("block", None), ("kind", "slide"), ("slide__isnull", False)),
                    _connector="OR",
                ),
                name="consultation_line_identity",
            ),
        ),
        migrations.AddConstraint(
            model_name="receiptrevision",
            constraint=models.UniqueConstraint(
                fields=("line", "sequence"), name="consultation_revision_order"
            ),
        ),
        migrations.AddConstraint(
            model_name="receiptrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("previous", None), ("reason", ""), ("sequence", 1)),
                    models.Q(
                        ("previous__isnull", False),
                        ("sequence__gt", 1),
                        models.Q(("reason", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="consultation_revision_origin",
            ),
        ),
        migrations.AddConstraint(
            model_name="receiptrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("marking", ""), ("unmarked", True)),
                    models.Q(("unmarked", False), models.Q(("marking", ""), _negated=True)),
                    _connector="OR",
                ),
                name="consultation_marking_explicit",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcerevision",
            constraint=models.UniqueConstraint(
                fields=("consultation", "sequence"), name="consultation_source_order"
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcerevision",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("correction", None),
                        ("previous", None),
                        ("reason", ""),
                        ("sequence", 1),
                        ("submission_digest__regex", "^[a-f0-9]{64}$"),
                    ),
                    models.Q(
                        ("previous__isnull", False),
                        ("sequence__gt", 1),
                        ("submission_digest", ""),
                        models.Q(("reason", ""), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="consultation_source_origin",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
