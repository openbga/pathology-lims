"""The parts of a clinical case are specimens of a type from the clinical tests catalog.

A clinical part has containers and none of the tissue details, and has its specimen row by the time
the accession commits. A specimen row belongs only to a clinical part, is never deleted, and its
type changes only with a part correction that names it, recorded in the same transaction. Grossing,
blocks and slides are refused on a clinical part, and a case type with cases never switches to or
from clinical pathology. Every other part keeps the rules of 0006.

Unapplying is refused while a clinical case exists (GUARD, the last operation, so it runs first
when unapplying).
"""

from importlib import import_module

import django.db.models.deletion
from django.db import migrations, models

previous = import_module("cases.migrations.0006_consultation_parts")

PART_RULE = """
CREATE OR REPLACE FUNCTION cases_consultation_part() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    opened bigint;
BEGIN
    SELECT transaction_id INTO opened FROM consultations_consultation WHERE case_id = NEW.case_id;
    IF NOT FOUND THEN
        IF cases_is_clinical(NEW.case_id) THEN
            IF NEW.containers IS NULL OR NEW.laterality <> '' OR num_nonnulls(
                NEW.procedure_id, NEW.fixative_id, NEW.pieces, NEW.removed_at, NEW.fixed_at) <> 0
            THEN
                RAISE EXCEPTION 'A clinical specimen has a count of containers and no tissue details.'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF NEW.containers IS NULL OR NEW.procedure_id IS NULL OR NEW.fixative_id IS NULL THEN
            RAISE EXCEPTION 'A part requires a count, procedure and fixative.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF (TG_OP = 'INSERT' AND opened <> txid_current())
       OR (TG_OP = 'UPDATE' AND NEW.containers IS DISTINCT FROM OLD.containers)
       OR NEW.container_label <> ''
       OR NEW.containers <> 1
       OR (NEW.containers IS NULL AND
           num_nonnulls(NEW.pieces, NEW.removed_at, NEW.fixed_at) <> 0) THEN
        RAISE EXCEPTION 'A consultation group keeps its original container or has none.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""

RULES = f"""
CREATE FUNCTION cases_is_clinical(wanted bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT FROM cases_case c JOIN catalog_casetype t ON t.id = c.case_type_id
        WHERE c.id = wanted AND t.kind = 'clinical'
    )
$$;
{PART_RULE}
CREATE FUNCTION cases_clinical_part_has_specimen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF cases_is_clinical(NEW.case_id)
        AND NOT EXISTS (SELECT FROM cases_clinicalspecimen WHERE part_id = NEW.id) THEN
        RAISE EXCEPTION 'A part of a clinical case names its specimen type.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER cases_clinical_part_has_specimen AFTER INSERT ON cases_part
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION cases_clinical_part_has_specimen();

CREATE FUNCTION cases_clinical_specimen_rules() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'A clinical specimen is never deleted.' USING ERRCODE = 'check_violation';
    ELSIF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (
            SELECT FROM cases_part WHERE id = NEW.part_id AND cases_is_clinical(case_id)
        ) THEN
            RAISE EXCEPTION 'Only a part of a clinical case has a specimen type.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.part_id IS DISTINCT FROM OLD.part_id THEN
        RAISE EXCEPTION 'A clinical specimen keeps its part.' USING ERRCODE = 'check_violation';
    ELSIF NEW.specimen_type_id IS DISTINCT FROM OLD.specimen_type_id AND NOT EXISTS (
        SELECT FROM cases_casecorrection c
        WHERE c.part_id = NEW.part_id AND c.kind = 'part' AND c.fields ? 'specimen_type'
          AND c.transaction_id = txid_current()
    ) THEN
        RAISE EXCEPTION 'A specimen type changes only with the correction that names it.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
CREATE TRIGGER cases_clinical_specimen_rules
    BEFORE INSERT OR UPDATE OR DELETE ON cases_clinicalspecimen
    FOR EACH ROW EXECUTE FUNCTION cases_clinical_specimen_rules();

CREATE FUNCTION cases_clinical_part_takes_no_tissue_work() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM cases_part WHERE id = NEW.part_id AND cases_is_clinical(case_id)) THEN
        RAISE EXCEPTION 'A clinical specimen has no grossing, blocks or slides.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cases_clinical_part_has_no_grossing BEFORE INSERT ON histology_grossing
    FOR EACH ROW EXECUTE FUNCTION cases_clinical_part_takes_no_tissue_work();
CREATE TRIGGER cases_clinical_part_has_no_block BEFORE INSERT ON histology_block
    FOR EACH ROW EXECUTE FUNCTION cases_clinical_part_takes_no_tissue_work();
CREATE TRIGGER cases_clinical_part_has_no_slide BEFORE INSERT ON histology_slide
    FOR EACH ROW EXECUTE FUNCTION cases_clinical_part_takes_no_tissue_work();

-- Accessioning holds the case type FOR SHARE: look for its cases after any lock wait.
CREATE FUNCTION cases_clinical_type_keeps_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM cases_require_read_committed();
    IF EXISTS (SELECT FROM cases_case WHERE case_type_id = OLD.id) THEN
        RAISE EXCEPTION 'A used case type cannot switch to or from clinical pathology.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER cases_clinical_type_keeps_kind BEFORE UPDATE OF kind ON catalog_casetype
    FOR EACH ROW WHEN ((NEW.kind = 'clinical') IS DISTINCT FROM (OLD.kind = 'clinical'))
    EXECUTE FUNCTION cases_clinical_type_keeps_kind();
"""

REVERSE = f"""
DROP TRIGGER cases_clinical_type_keeps_kind ON catalog_casetype;
DROP FUNCTION cases_clinical_type_keeps_kind();
DROP TRIGGER cases_clinical_part_has_no_slide ON histology_slide;
DROP TRIGGER cases_clinical_part_has_no_block ON histology_block;
DROP TRIGGER cases_clinical_part_has_no_grossing ON histology_grossing;
DROP FUNCTION cases_clinical_part_takes_no_tissue_work();
DROP TRIGGER cases_clinical_specimen_rules ON cases_clinicalspecimen;
DROP FUNCTION cases_clinical_specimen_rules();
DROP TRIGGER cases_clinical_part_has_specimen ON cases_part;
DROP FUNCTION cases_clinical_part_has_specimen();
DROP TRIGGER cases_consultation_part ON cases_part;
DROP FUNCTION cases_consultation_part();
{previous.RULES}
DROP FUNCTION cases_is_clinical(bigint);
"""

GUARD = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE catalog_casetype, cases_case, cases_clinicalspecimen IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (
        SELECT FROM cases_case c JOIN catalog_casetype t ON t.id = c.case_type_id
        WHERE t.kind = 'clinical'
    ) THEN
        RAISE EXCEPTION 'cases.0008_clinical_specimens stays applied: clinical cases are recorded. '
            'Run "manage.py migrate cases" if a migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0007_stage_changes"),
        ("catalog", "0014_clinical_case_types"),
        ("consultations", "0001_initial"),
        ("histology", "0003_slide"),
    ]

    operations = [
        migrations.CreateModel(
            name="ClinicalSpecimen",
            fields=[
                (
                    "part",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        primary_key=True,
                        related_name="clinical_specimen",
                        serialize=False,
                        to="cases.part",
                    ),
                ),
                (
                    "specimen_type",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.specimentype",
                    ),
                ),
            ],
            options={"default_permissions": ()},
        ),
        migrations.RunSQL(RULES, REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
