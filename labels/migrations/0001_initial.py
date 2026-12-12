from decimal import Decimal

import django.core.validators
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

RULES = """
CREATE TRIGGER labels_layout_kept BEFORE UPDATE OR DELETE ON labels_labellayout
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER labels_issue_kept BEFORE UPDATE OR DELETE ON labels_labelissue
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- An item retains its sequence across changes to stock or barcode. The unique constraints
-- arbitrate simultaneous inserts. The previous row, once present, cannot disappear.
CREATE FUNCTION labels_require_previous() RETURNS trigger AS $$
BEGIN
  IF TG_TABLE_NAME = 'labels_labellayout' THEN
    IF NEW.revision > 1 AND NOT EXISTS (
      SELECT 1 FROM labels_labellayout WHERE kind = NEW.kind AND revision = NEW.revision - 1
    ) THEN
      RAISE EXCEPTION 'The previous layout revision is missing.' USING ERRCODE = 'check_violation';
    END IF;
  ELSE
    IF NOT EXISTS (
      SELECT 1 FROM labels_labellayout WHERE id = NEW.layout_id AND kind = CASE
        WHEN NEW.part_id IS NOT NULL THEN 'container'
        WHEN NEW.block_id IS NOT NULL THEN 'cassette'
        ELSE 'slide' END
    ) THEN
      RAISE EXCEPTION 'The layout must match the label type.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.ordinal > 1 AND NOT EXISTS (
      SELECT 1 FROM labels_labelissue WHERE ordinal = NEW.ordinal - 1 AND
        (part_id = NEW.part_id OR block_id = NEW.block_id OR slide_id = NEW.slide_id)
    ) THEN
      RAISE EXCEPTION 'The previous label issue is missing.' USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER labels_layout_sequence BEFORE INSERT ON labels_labellayout
FOR EACH ROW EXECUTE FUNCTION labels_require_previous();
CREATE TRIGGER labels_issue_sequence BEFORE INSERT ON labels_labelissue
FOR EACH ROW EXECUTE FUNCTION labels_require_previous();
"""

# An empty installation can roll back. Never undo the protection of recorded history.
REVERSE = """
DO $$
BEGIN
  IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
    RAISE EXCEPTION 'Unapplying labels.0001 requires READ COMMITTED isolation.'
      USING ERRCODE = 'restrict_violation';
  END IF;
  LOCK TABLE labels_labellayout, labels_labelissue IN ACCESS EXCLUSIVE MODE;
  IF EXISTS (SELECT 1 FROM labels_labellayout) OR EXISTS (SELECT 1 FROM labels_labelissue)
    OR EXISTS (SELECT 1 FROM core_auditevent
               WHERE object_type IN ('labels.labellayout', 'labels.labelissue')) THEN
    RAISE EXCEPTION 'Label layouts and print history must be retained.'
      USING ERRCODE = 'object_in_use';
  END IF;
END
$$;
DROP TRIGGER labels_issue_sequence ON labels_labelissue;
DROP TRIGGER labels_layout_sequence ON labels_labellayout;
DROP FUNCTION labels_require_previous();
DROP TRIGGER labels_issue_kept ON labels_labelissue;
DROP TRIGGER labels_layout_kept ON labels_labellayout;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("core", "0002_database_rules"),
        ("cases", "0003_corrections"),
        ("histology", "0007_slide_period_indexes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LabelLayout",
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
                        choices=[
                            ("container", "Container"),
                            ("cassette", "Cassette"),
                            ("slide", "Slide"),
                        ],
                        max_length=10,
                    ),
                ),
                ("revision", models.PositiveIntegerField(default=0)),
                (
                    "width_mm",
                    models.DecimalField(
                        decimal_places=2,
                        max_digits=5,
                        validators=[django.core.validators.MinValueValidator(Decimal("0.01"))],
                        verbose_name="Width (mm)",
                    ),
                ),
                (
                    "height_mm",
                    models.DecimalField(
                        decimal_places=2,
                        max_digits=5,
                        validators=[django.core.validators.MinValueValidator(Decimal("0.01"))],
                        verbose_name="Height (mm)",
                    ),
                ),
                (
                    "barcode",
                    models.CharField(
                        choices=[("qr", "QR code"), ("code128", "Code 128")],
                        default="qr",
                        max_length=10,
                    ),
                ),
                (
                    "include_name",
                    models.BooleanField(default=False, verbose_name="Print the patient's name"),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("is_demonstration", models.BooleanField(default=False)),
                ("reason", models.TextField(max_length=1000)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="LabelIssue",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("identifier", models.CharField(max_length=60)),
                ("ordinal", models.PositiveIntegerField()),
                ("pages", models.PositiveSmallIntegerField()),
                ("issued_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("reason", models.TextField(blank=True, max_length=1000)),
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
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.block",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.part",
                    ),
                ),
                (
                    "slide",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.slide",
                    ),
                ),
                (
                    "layout",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="issues",
                        to="labels.labellayout",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="labellayout",
            constraint=models.UniqueConstraint(
                fields=("kind", "revision"), name="label_layout_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="labellayout",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("barcode__in", ["qr", "code128"]),
                    ("height_mm__gt", 0),
                    ("kind__in", ["container", "cassette", "slide"]),
                    ("reason__regex", "\\S"),
                    ("revision__gt", 0),
                    ("width_mm__gt", 0),
                ),
                name="label_layout_complete",
            ),
        ),
        migrations.AddConstraint(
            model_name="labelissue",
            constraint=models.UniqueConstraint(
                fields=("part", "ordinal"), name="label_part_issue_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="labelissue",
            constraint=models.UniqueConstraint(
                fields=("block", "ordinal"), name="label_block_issue_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="labelissue",
            constraint=models.UniqueConstraint(
                fields=("slide", "ordinal"), name="label_slide_issue_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="labelissue",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("block", None), ("pages__gt", 0), ("part__isnull", False), ("slide", None)
                    ),
                    models.Q(
                        ("block__isnull", False), ("pages", 1), ("part", None), ("slide", None)
                    ),
                    models.Q(
                        ("block", None), ("pages", 1), ("part", None), ("slide__isnull", False)
                    ),
                    _connector="OR",
                ),
                name="label_one_item",
            ),
        ),
        migrations.AddConstraint(
            model_name="labelissue",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("ordinal", 1),
                    models.Q(("ordinal__gt", 1), ("reason__regex", "\\S")),
                    _connector="OR",
                ),
                name="label_reprint_reason",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
