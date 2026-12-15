"""Keep ordinary part requirements during expansion and after consultation intake opens."""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models

RULES = """
CREATE FUNCTION cases_consultation_part() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    opened bigint;
BEGIN
    SELECT transaction_id INTO opened FROM consultations_consultation WHERE case_id = NEW.case_id;
    IF NOT FOUND THEN
        IF NEW.containers IS NULL OR NEW.procedure_id IS NULL OR NEW.fixative_id IS NULL THEN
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
CREATE TRIGGER cases_consultation_part BEFORE INSERT OR UPDATE ON cases_part
    FOR EACH ROW EXECUTE FUNCTION cases_consultation_part();
"""

REVERSE = """
DROP TRIGGER cases_consultation_part ON cases_part;
DROP FUNCTION cases_consultation_part();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("catalog", "0006_marker_catalog"),
        ("consultations", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(RULES, REVERSE),
        migrations.AlterField(
            model_name="part",
            name="containers",
            field=models.PositiveSmallIntegerField(
                default=1,
                help_text="How many containers this part arrived in.",
                null=True,
                validators=[django.core.validators.MinValueValidator(1)],
            ),
        ),
        migrations.AlterField(
            model_name="part",
            name="fixative",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="catalog.fixative",
            ),
        ),
        migrations.AlterField(
            model_name="part",
            name="procedure",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="catalog.procedure",
            ),
        ),
    ]
