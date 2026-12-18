"""Join turnaround targets and report templates, both based on the marker catalog."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_merge_0006_marker_catalog_0007_turnaround_rules"),
        ("catalog", "0010_report_templates"),
    ]

    operations = []
