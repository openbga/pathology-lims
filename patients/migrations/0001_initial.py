"""Patients, their identifiers, the details their corrections replaced and the patient number
counter.

Unapplying this migration drops the four tables. It refuses while any of their rows, or any audit
event or access record of a patient, an identifier or a correction, exists: the events and records
would otherwise stay behind under the ids that the next patients take again. Empty tables are
dropped as usual.
"""

import django.db.models.deletion
import django.db.models.functions.text
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    records bigint;
    events bigint;
BEGIN
    LOCK TABLE patients_patient, patients_patientidentifier, patients_patientnumbercounter,
        patients_patientcorrection IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying patients.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM patients_patient)
             + (SELECT count(*) FROM patients_patientidentifier)
             + (SELECT count(*) FROM patients_patientnumbercounter)
             + (SELECT count(*) FROM patients_patientcorrection);
    events := (SELECT count(*) FROM core_auditevent
                WHERE object_type IN ('patients.patient', 'patients.patientidentifier',
                                      'patients.patientcorrection'))
            + (SELECT count(*) FROM core_accessrecord
                WHERE object_type IN ('patients.patient', 'patients.patientidentifier',
                                      'patients.patientcorrection'));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply patients.0001: % patients, identifiers, corrections or number '
            'counters and % audit events or access records of them are recorded. Run '
            'manage.py migrate to keep them.', records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("catalog", "0001_initial"),
        ("clients", "0005_patient_identifier_schemes"),
        # core_auditevent and core_accessrecord, which the reverse guard reads
        ("core", "0003_patient_access_kinds"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PatientNumberCounter",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("key", models.CharField(max_length=40, unique=True)),
                ("last", models.PositiveBigIntegerField(default=0)),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="Patient",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "number",
                    models.CharField(
                        editable=False, max_length=20, unique=True, verbose_name="Patient number"
                    ),
                ),
                (
                    "family_name",
                    models.CharField(
                        blank=True,
                        help_text="Leave blank only for a patient recorded by an identifier alone.",
                        max_length=80,
                        verbose_name="Family name",
                    ),
                ),
                (
                    "given_names",
                    models.CharField(blank=True, max_length=120, verbose_name="Given names"),
                ),
                (
                    "other_names",
                    models.CharField(
                        blank=True,
                        help_text="A former name, another spelling or the name the patient uses.",
                        max_length=200,
                        verbose_name="Other names",
                    ),
                ),
                (
                    "birth_date",
                    models.DateField(blank=True, null=True, verbose_name="Date of birth"),
                ),
                (
                    "birth_date_estimated",
                    models.BooleanField(
                        default=False,
                        help_text="The date was worked out from an age, not given.",
                        verbose_name="Date of birth estimated",
                    ),
                ),
                (
                    "address_line1",
                    models.CharField(blank=True, max_length=160, verbose_name="Street address"),
                ),
                (
                    "address_line2",
                    models.CharField(
                        blank=True, max_length=160, verbose_name="Apartment, building or PO box"
                    ),
                ),
                ("city", models.CharField(blank=True, max_length=80, verbose_name="City or town")),
                (
                    "region",
                    models.CharField(
                        blank=True, max_length=80, verbose_name="State, province or region"
                    ),
                ),
                (
                    "postal_code",
                    models.CharField(blank=True, max_length=20, verbose_name="Postal code"),
                ),
                ("country", models.CharField(blank=True, max_length=80)),
                ("phone", models.CharField(blank=True, max_length=40)),
                (
                    "is_demonstration",
                    models.BooleanField(
                        default=False, editable=False, verbose_name="Demonstration record"
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "sex",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.sexvalue",
                        verbose_name="sex",
                    ),
                ),
            ],
            options={
                "ordering": ["-pk"],
            },
        ),
        migrations.CreateModel(
            name="PatientCorrection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                (
                    "changed",
                    models.JSONField(
                        default=list, help_text="Names of the fields the correction changed."
                    ),
                ),
                ("family_name", models.CharField(blank=True, max_length=80)),
                ("given_names", models.CharField(blank=True, max_length=120)),
                ("other_names", models.CharField(blank=True, max_length=200)),
                ("birth_date", models.DateField(blank=True, null=True)),
                ("birth_date_estimated", models.BooleanField(default=False)),
                ("sex_name", models.CharField(blank=True, max_length=60)),
                ("address_line1", models.CharField(blank=True, max_length=160)),
                ("address_line2", models.CharField(blank=True, max_length=160)),
                ("city", models.CharField(blank=True, max_length=80)),
                ("region", models.CharField(blank=True, max_length=80)),
                ("postal_code", models.CharField(blank=True, max_length=20)),
                ("country", models.CharField(blank=True, max_length=80)),
                ("phone", models.CharField(blank=True, max_length=40)),
                (
                    "corrected_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "corrected_by",
                    models.ForeignKey(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="corrections",
                        to="patients.patient",
                    ),
                ),
                (
                    "sex",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.sexvalue",
                    ),
                ),
            ],
            options={
                "ordering": ["patient", "revision"],
            },
        ),
        migrations.CreateModel(
            name="PatientIdentifier",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "issuer",
                    models.CharField(
                        blank=True,
                        help_text="Who gave the identifier, such as the hospital whose record number it is.",
                        max_length=120,
                    ),
                ),
                (
                    "value",
                    models.CharField(
                        help_text="Exactly as written, apart from spaces before or after it. Compared by its letters and digits only.",
                        max_length=60,
                        verbose_name="Identifier",
                    ),
                ),
                ("value_key", models.CharField(db_index=True, editable=False, max_length=240)),
                ("issuer_key", models.CharField(blank=True, editable=False, max_length=240)),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identifiers",
                        to="patients.patient",
                    ),
                ),
                (
                    "scheme",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="clients.identifierscheme",
                    ),
                ),
            ],
            options={
                "ordering": ["-is_active", "pk"],
            },
        ),
        migrations.AddConstraint(
            model_name="patient",
            constraint=models.CheckConstraint(
                condition=models.Q(("number__regex", "^PT-[0-9]{6,}$")),
                name="patient_number_format",
                violation_error_message="A patient number is PT- and at least six digits.",
            ),
        ),
        migrations.AddConstraint(
            model_name="patient",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("birth_date_estimated", False), ("birth_date__isnull", False), _connector="OR"
                ),
                name="patient_estimate_has_date",
                violation_error_message="An estimated date of birth needs the date.",
            ),
        ),
        migrations.AddConstraint(
            model_name="patientcorrection",
            constraint=models.UniqueConstraint(
                fields=("patient", "revision"), name="patient_correction_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="patientidentifier",
            constraint=models.UniqueConstraint(
                condition=models.Q(("is_active", True)),
                fields=("patient", "scheme", "issuer_key", "value_key"),
                name="patient_identifier_active",
                violation_error_message="This patient already has this identifier from this issuer.",
            ),
        ),
        migrations.AddConstraint(
            model_name="patientidentifier",
            constraint=models.CheckConstraint(
                condition=models.Q(("value_key", ""), _negated=True),
                name="patient_identifier_value",
                violation_error_message="An identifier needs at least one letter or digit.",
            ),
        ),
        migrations.AddConstraint(
            model_name="patientidentifier",
            constraint=models.CheckConstraint(
                condition=models.Q(("value", django.db.models.functions.text.Trim("value"))),
                name="patient_identifier_trimmed",
                violation_error_message="Write the identifier without spaces before or after it.",
            ),
        ),
        migrations.AddConstraint(
            model_name="patientidentifier",
            constraint=models.CheckConstraint(
                condition=models.Q(("issuer", django.db.models.functions.text.Trim("issuer"))),
                name="patient_identifier_issuer_trimmed",
                violation_error_message="Write the issuer without spaces before or after it.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
