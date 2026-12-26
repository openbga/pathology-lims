"""Declare the grant to review clinical results without assigning it to any account or group."""

from django.db import migrations


def remove_capability(apps, schema_editor):
    apps.get_model("auth", "Permission").objects.filter(
        content_type__app_label="accounts",
        content_type__model="user",
        codename="review_clinical_results",
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0011_record_clinical_results"),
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
                    ("supervise_cytology", "Can supervise cytology"),
                    ("rescreen_gynecologic_cytology", "Can rescreen gynecologic cytology"),
                    ("authorize_disposal", "Can authorize disposal"),
                    ("record_clinical_results", "Can record clinical results"),
                    ("review_clinical_results", "Can review clinical results"),
                ],
                "verbose_name": "user",
                "verbose_name_plural": "users",
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, remove_capability),
    ]
