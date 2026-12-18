"""Declare an explicit supervision permission. No account or group receives it."""

from django.db import migrations


def remove_capability(apps, schema_editor):
    """Reapplying the migration must start with no grants, including through groups."""
    apps.get_model("auth", "Permission").objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename="supervise_cytology",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [("accounts", "0006_review_access_records")]

    operations = [
        migrations.AlterModelOptions(
            name="user",
            options={
                "permissions": [
                    ("view_patient_information", "Can view patient information"),
                    ("use_emergency_access", "Can use emergency access"),
                    ("sign_out_cases", "Can sign out cases"),
                    ("review_access_records", "Can review access records"),
                    ("supervise_cytology", "Can supervise cytology"),
                ],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_capability),
    ]
