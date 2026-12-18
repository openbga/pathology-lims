"""Join the independent assistant read history and laboratory reporting target."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0015_assistant_reads"),
        ("core", "0015_lab_intraoperative_report_limit"),
    ]

    operations = []
