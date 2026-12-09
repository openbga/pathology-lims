"""Ordering clinicians, their identifiers, the organizations they work at and the laboratory's
identifier schemes.

Unapplying this migration drops the four tables. It refuses while any of their rows or any audit
event of one exists: the events would
otherwise stay behind under the ids that the next records take again. Empty tables are dropped as
usual.
"""

import django.core.validators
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
    LOCK TABLE clients_clinician, clients_clinicianidentifier,
        clients_clinicianaffiliation, clients_identifierscheme IN ACCESS EXCLUSIVE MODE;
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying clients.0003 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    records := (SELECT count(*) FROM clients_clinician)
             + (SELECT count(*) FROM clients_clinicianidentifier)
             + (SELECT count(*) FROM clients_clinicianaffiliation)
             + (SELECT count(*) FROM clients_identifierscheme);
    events := (SELECT count(*) FROM core_auditevent WHERE object_type IN (
        'clients.clinician', 'clients.clinicianidentifier',
        'clients.clinicianaffiliation', 'clients.identifierscheme'
    ));
    IF records + events > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply clients.0003: % clinicians, identifiers, organization '
            'links or identifier schemes and % audit events of them are recorded. Run '
            'manage.py migrate to keep them.', records, events
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("clients", "0002_database_rules"),
        ("core", "0001_initial"),  # core_auditevent, which the reverse guard reads
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Clinician",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("family_name", models.CharField(max_length=80)),
                (
                    "given_names",
                    models.CharField(
                        blank=True,
                        help_text="Leave blank for a clinician known by one name.",
                        max_length=120,
                    ),
                ),
                (
                    "credentials",
                    models.CharField(
                        blank=True,
                        help_text="As the clinician writes them after their name, such as MD, DO, MBBS or NP.",
                        max_length=60,
                    ),
                ),
                ("phone", models.CharField(blank=True, max_length=40)),
                ("fax", models.CharField(blank=True, max_length=40)),
                ("email", models.EmailField(blank=True, max_length=254)),
                (
                    "urgent_contact",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("phone", "Phone"),
                            ("fax", "Fax"),
                            ("email", "Email"),
                            ("other", "As the note says"),
                        ],
                        help_text="How the laboratory reaches the clinician first about an urgent finding.",
                        max_length=10,
                        verbose_name="Urgent findings",
                    ),
                ),
                (
                    "urgent_contact_note",
                    models.CharField(
                        blank=True,
                        help_text="When or how to reach them, such as a direct line or the hours to call.",
                        max_length=200,
                        verbose_name="Urgent contact note",
                    ),
                ),
                (
                    "notes",
                    models.TextField(
                        blank=True,
                        help_text="Kept in the history as written. Leave out clinicians' names and contact details and all patient details.",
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
            ],
            options={
                "ordering": ["family_name", "given_names", "pk"],
            },
        ),
        migrations.CreateModel(
            name="ClinicianAffiliation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "client",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="clinician_affiliations",
                        to="clients.client",
                        verbose_name="client organization",
                    ),
                ),
                (
                    "clinician",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="affiliations",
                        to="clients.clinician",
                    ),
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
                    "site",
                    models.ForeignKey(
                        blank=True,
                        help_text="Leave blank when the clinician works for the organization as a whole.",
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="clinician_affiliations",
                        to="clients.clientsite",
                    ),
                ),
            ],
            options={
                "verbose_name": "clinician's organization",
                "ordering": ["-is_active", "client__name", "pk"],
            },
        ),
        migrations.CreateModel(
            name="IdentifierScheme",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("clinician", "Clinicians")], default="clinician", max_length=20
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        help_text="A short code that never changes once saved, such as NPN or REG.",
                        max_length=20,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                ("name", models.CharField(max_length=120)),
                (
                    "description",
                    models.TextField(
                        blank=True,
                        help_text="Who issues it and how it is written, shown to staff who record one.",
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "verbose_name": "identifier scheme",
                "ordering": ["kind", "-is_active", "name", "pk"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("kind", "code"),
                        name="identifier_scheme_code",
                        violation_error_message="Another scheme already uses this code.",
                    ),
                    models.UniqueConstraint(
                        models.F("kind"),
                        django.db.models.functions.text.Lower("name"),
                        name="identifier_scheme_name",
                        violation_error_message="Another scheme already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="identifier_scheme_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ["clinician"])),
                        name="identifier_scheme_kind",
                        violation_error_message="Choose a kind from the list.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name", ""), _negated=True),
                        name="identifier_scheme_named",
                        violation_error_message="Give the scheme a name.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ClinicianIdentifier",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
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
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now, editable=False),
                ),
                (
                    "clinician",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="identifiers",
                        to="clients.clinician",
                    ),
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
            model_name="clinician",
            constraint=models.CheckConstraint(
                condition=models.Q(("family_name", ""), _negated=True),
                name="clinician_family_name",
                violation_error_message="Give the clinician's family name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinician",
            constraint=models.CheckConstraint(
                condition=models.Q(("urgent_contact__in", ["", "phone", "fax", "email", "other"])),
                name="clinician_urgent_contact",
                violation_error_message="Choose how to reach the clinician from the list.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinicianaffiliation",
            constraint=models.UniqueConstraint(
                fields=("clinician", "client", "site"),
                name="clinician_affiliation_once",
                nulls_distinct=False,
                violation_error_message="The clinician is already linked to this organization and site.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinicianidentifier",
            constraint=models.UniqueConstraint(
                condition=models.Q(("is_active", True)),
                fields=("clinician", "scheme", "value_key"),
                name="clinician_identifier_active",
                violation_error_message="This clinician already has this identifier.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinicianidentifier",
            constraint=models.CheckConstraint(
                condition=models.Q(("value_key", ""), _negated=True),
                name="clinician_identifier_value",
                violation_error_message="An identifier needs at least one letter or digit.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinicianidentifier",
            constraint=models.CheckConstraint(
                condition=models.Q(("value", django.db.models.functions.text.Trim("value"))),
                name="clinician_identifier_trimmed",
                violation_error_message="Write the identifier without spaces before or after it.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
