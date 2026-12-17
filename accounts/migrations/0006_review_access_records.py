"""The capability Can review access records (accounts.roles.CAPABILITIES, review_access_records): its permission
on accounts.User, created by Django once the migration has run. No role receives it."""

from django.db import migrations


def remove_capability(apps, schema_editor):
    """Reversed: the capability goes with its grants, to people and to groups, so that applying the
    migration again gives it to nobody (Django creates the permission after a forward migration and
    never removes one)."""
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename="review_access_records",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_sign_out_cases"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="user",
            options={
                "permissions": [
                    ("view_patient_information", "Can view patient information"),
                    ("use_emergency_access", "Can use emergency access"),
                    ("sign_out_cases", "Can sign out cases"),
                    ("review_access_records", "Can review access records"),
                ],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_capability),
    ]
