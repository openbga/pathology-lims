"""Identifier schemes for cases (external_systems): the kind "Cases" beside "Clinicians" and
"Patients". Unapplying it puts the narrower rule back, and refuses while a case scheme exists."""

from django.db import migrations, models

REVERSE_GUARD = """
DO $$
DECLARE
    schemes bigint;
BEGIN
    LOCK TABLE clients_identifierscheme IN ACCESS EXCLUSIVE MODE;
    schemes := (SELECT count(*) FROM clients_identifierscheme WHERE kind = 'case');
    IF schemes > 0 THEN
        RAISE EXCEPTION
            'Refusing to unapply clients.0008: % case identifier schemes are recorded. Run '
            'manage.py migrate to keep them.', schemes
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [("clients", "0007_portal_ordering")]

    operations = [
        migrations.RemoveConstraint(
            model_name="identifierscheme",
            name="identifier_scheme_kind",
        ),
        migrations.AlterField(
            model_name="identifierscheme",
            name="kind",
            field=models.CharField(
                choices=[
                    ("clinician", "Clinicians"),
                    ("patient", "Patients"),
                    ("case", "Cases"),
                ],
                default="clinician",
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="identifierscheme",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["clinician", "patient", "case"])),
                name="identifier_scheme_kind",
                violation_error_message="Choose a kind from the list.",
            ),
        ),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
