"""Allow two more direct slide kinds on the new cytology route.

The case marker and all material parent keys are permanent. Keep prior cases on
their old route. A new workflow block can precede a gross description, so protect
gross-only submissions on both insertion orders, including after a correction.
"""

from django.conf import settings
from django.db import migrations, models

CREATE = """
CREATE FUNCTION histology_cytology_material() RETURNS trigger AS $$
DECLARE
    subject bigint;
BEGIN
    SELECT w.case_id INTO subject
        FROM cases_part p JOIN cytology_workflow w ON w.case_id = p.case_id
        WHERE p.id = NEW.part_id;
    IF NOT FOUND THEN
        IF TG_TABLE_NAME = 'histology_slide' THEN
            IF NEW.kind IN ('cytospin', 'liquid_based') THEN
                RAISE EXCEPTION 'This preparation requires the cytology workflow.'
                    USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
            END IF;
        END IF;
        RETURN NEW;
    END IF;

    -- Services hold this lock already. A direct writer may already hold a
    -- grossing row, so never wait in the opposite order. Recheck after locking.
    PERFORM cases_require_read_committed();
    PERFORM 1 FROM cases_case WHERE id = subject AND cancelled_at IS NULL FOR UPDATE NOWAIT;
    IF NOT FOUND OR EXISTS (
        SELECT 1 FROM reports_report r JOIN reports_reportversion v ON v.report_id = r.id
        WHERE r.case_id = subject
    ) OR EXISTS (SELECT 1 FROM requisitions_rejectedpart WHERE part_id = NEW.part_id) THEN
        RAISE EXCEPTION 'New cytology material requires an open case and an active part.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;

    IF TG_TABLE_NAME = 'histology_slide' THEN
        IF NEW.block_id IS NULL AND NEW.replaces_id IS NOT NULL AND EXISTS (
            SELECT 1 FROM histology_slide WHERE id = NEW.replaces_id AND kind <> NEW.kind
        ) THEN
            RAISE EXCEPTION 'A replacement keeps its direct preparation kind.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSIF TG_TABLE_NAME = 'histology_block' THEN
        IF EXISTS (
            SELECT 1 FROM requisitions_deficiency i
            WHERE i.case_id = subject AND (i.part_id IS NULL OR i.part_id = NEW.part_id)
              AND i.holding
              AND NOT EXISTS (SELECT 1 FROM requisitions_decision d WHERE d.deficiency_id = i.id)
        ) THEN
            RAISE EXCEPTION 'A requisition hold prevents adding a cell block.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
        IF EXISTS (SELECT 1 FROM histology_grossing
                   WHERE part_id = NEW.part_id AND submission = 'none') THEN
            RAISE EXCEPTION 'A gross examination only cannot have a cell block.'
                USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
        END IF;
    ELSIF EXISTS (SELECT 1 FROM histology_block
                  WHERE part_id = NEW.part_id AND withdrawn_at IS NULL) THEN
        RAISE EXCEPTION 'An active cell block prevents a gross examination only.'
            USING ERRCODE = 'check_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER histology_cytology_slide BEFORE INSERT ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION histology_cytology_material();
CREATE TRIGGER histology_cytology_block BEFORE INSERT ON histology_block
    FOR EACH ROW EXECUTE FUNCTION histology_cytology_material();
CREATE TRIGGER histology_cytology_submission BEFORE INSERT OR UPDATE OF submission
    ON histology_grossing FOR EACH ROW WHEN (NEW.submission = 'none')
    EXECUTE FUNCTION histology_cytology_material();
"""

DROP = """
DO $$
BEGIN
    LOCK TABLE histology_slide, histology_block, histology_grossing IN ACCESS EXCLUSIVE MODE;
    PERFORM cases_require_read_committed();
    IF EXISTS (
        SELECT 1 FROM cases_part p JOIN cytology_workflow w ON w.case_id = p.case_id
        WHERE EXISTS (SELECT 1 FROM histology_slide WHERE part_id = p.id)
           OR EXISTS (SELECT 1 FROM histology_block WHERE part_id = p.id)
    ) THEN
        RAISE EXCEPTION 'Refusing to unapply histology.0008: cytology preparations exist.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER histology_cytology_submission ON histology_grossing;
DROP TRIGGER histology_cytology_block ON histology_block;
DROP TRIGGER histology_cytology_slide ON histology_slide;
DROP FUNCTION histology_cytology_material();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0006_marker_catalog"),
        ("cytology", "0001_initial"),
        ("histology", "0007_slide_period_indexes"),
        ("requisitions", "0003_report_guard"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="slide",
            name="slide_kind_of_its_source",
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
                ],
                editable=False,
                max_length=20,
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
                    _connector="OR",
                ),
                name="slide_kind_of_its_source",
                violation_error_message="Choose a slide kind that matches its source.",
            ),
        ),
        migrations.RunSQL(CREATE, DROP),
    ]
