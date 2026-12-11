"""The capability Can sign out cases (accounts.roles.CAPABILITIES, sign_out_cases): its permission
on accounts.User, created by Django once the migration has run. No role receives it."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_database_rules"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="user",
            options={
                "permissions": [
                    ("view_patient_information", "Can view patient information"),
                    ("sign_out_cases", "Can sign out cases"),
                ],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
    ]
