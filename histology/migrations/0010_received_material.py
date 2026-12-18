"""Permit an uncut outside slide and a registered block only with their receipt."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

RULES = """
CREATE FUNCTION histology_received_material() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    subject bigint;
BEGIN
    SELECT p.case_id INTO subject FROM cases_part p
        JOIN consultations_consultation c ON c.case_id = p.case_id
        WHERE p.id = NEW.part_id AND c.transaction_id = txid_current();
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Only a new consultation registers received material.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'histology_block' THEN
        IF NEW.withdrawn_at IS NOT NULL OR NOT EXISTS (
            SELECT FROM consultations_receiptline
            WHERE block_id = NEW.id AND consultation_id = subject
        ) THEN
            RAISE EXCEPTION 'Register a received block with its own receipt.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NOT EXISTS (
        SELECT FROM consultations_receiptline WHERE slide_id = NEW.id AND consultation_id = subject
    ) OR (NEW.block_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM consultations_receiptline WHERE block_id = NEW.block_id AND part_id = NEW.part_id
    )) THEN
        RAISE EXCEPTION 'A received slide and any received parent each need a receipt.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER histology_received_block AFTER INSERT ON histology_block
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.received)
    EXECUTE FUNCTION histology_received_material();
CREATE CONSTRAINT TRIGGER histology_received_slide AFTER INSERT ON histology_slide
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'received')
    EXECUTE FUNCTION histology_received_material();
CREATE TRIGGER histology_keep_block_origin BEFORE UPDATE OF received ON histology_block
    FOR EACH ROW WHEN (NEW.received <> OLD.received) EXECUTE FUNCTION prevent_record_mutation();
"""

REVERSE = """
DROP TRIGGER histology_keep_block_origin ON histology_block;
DROP TRIGGER histology_received_slide ON histology_slide;
DROP TRIGGER histology_received_block ON histology_block;
DROP FUNCTION histology_received_material();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0006_consultation_parts"),
        ("catalog", "0006_marker_catalog"),
        ("histology", "0009_gynecology_slides"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="block",
            name="block_content_given",
        ),
        migrations.RemoveConstraint(
            model_name="slide",
            name="slide_stained_unless_unstained",
        ),
        migrations.RemoveConstraint(
            model_name="slide",
            name="slide_unstained_not_stained",
        ),
        migrations.RemoveConstraint(
            model_name="slide",
            name="slide_kind_of_its_source",
        ),
        migrations.AddField(
            model_name="block",
            name="received",
            field=models.BooleanField(db_default=False, default=False, editable=False),
        ),
        migrations.AlterField(
            model_name="slide",
            name="cut_at",
            field=models.DateTimeField(
                default=django.utils.timezone.now, editable=False, null=True, verbose_name="Cut"
            ),
        ),
        migrations.AlterField(
            model_name="slide",
            name="cut_by",
            field=models.ForeignKey(
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="cut by",
            ),
        ),
        migrations.AlterField(
            model_name="slide",
            name="kind",
            field=models.CharField(
                choices=[
                    ("initial", "Initial"),
                    ("level", "Level"),
                    ("deeper", "Deeper"),
                    ("recut", "Recut"),
                    ("unstained", "Unstained"),
                    ("touch", "Touch preparation"),
                    ("smear", "Smear"),
                    ("cytospin", "Cytospin"),
                    ("liquid_based", "Liquid-based preparation"),
                    ("received", "Received slide"),
                ],
                editable=False,
                max_length=20,
            ),
        ),
        migrations.AddConstraint(
            model_name="block",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("content_note", ""), ("received", True)),
                    models.Q(("received", False), models.Q(("content_note", ""), _negated=True)),
                    _connector="OR",
                ),
                name="block_content_given",
                violation_error_message="Say what the block holds.",
            ),
        ),
        migrations.AddConstraint(
            model_name="slide",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("block__isnull", False),
                        ("kind__in", ["initial", "level", "deeper", "recut", "unstained"]),
                    ),
                    models.Q(
                        ("block__isnull", True),
                        ("kind__in", ["touch", "smear", "cytospin", "liquid_based"]),
                    ),
                    ("kind", "received"),
                    _connector="OR",
                ),
                name="slide_kind_of_its_source",
                violation_error_message="Choose a slide kind that matches its source.",
            ),
        ),
        migrations.AddConstraint(
            model_name="slide",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("kind", "received"),
                    models.Q(("kind", "unstained"), ("stain_revision__isnull", True)),
                    models.Q(
                        models.Q(("kind", "unstained"), _negated=True),
                        ("stain_revision__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="slide_stained_unless_unstained",
                violation_error_message="A slide has its stain, unless it is an unstained slide.",
            ),
        ),
        migrations.AddConstraint(
            model_name="slide",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("cut_at__isnull", True),
                        ("cut_by__isnull", True),
                        ("kind", "received"),
                        ("replaces__isnull", True),
                    ),
                    models.Q(
                        models.Q(("kind", "received"), _negated=True),
                        ("cut_at__isnull", False),
                        ("cut_by__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="slide_cut_only_locally",
            ),
        ),
        migrations.AddConstraint(
            model_name="slide",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("stained_at__isnull", True), ("stain_revision__isnull", False), _connector="OR"
                ),
                name="slide_unstained_not_stained",
                violation_error_message="An unstained slide is not stained.",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
