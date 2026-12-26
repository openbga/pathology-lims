"""Reference intervals of numeric result fields. None ships: the laboratory adds its own.

The database keeps an interval as it was added: it can be retired, once, and nothing else about it
changes. One is added active, to a number, in that field's unit. The field's unit stays while an
interval is active. No two active intervals of a field cover the same sex and age, which the
exclusion constraint decides whatever adds them at the same time: an interval that names no sex or
leaves an end of the age range open has no bound there.

Unapplying is refused while the database holds an interval or the recorded history of one.
"""

import django.db.models.deletion
from django.db import migrations, models

import catalog.clinical_models

RULES = """
-- An age as a whole number: days, then months from 100, a year being twelve months
-- (catalog.reference_intervals.age_step).
CREATE FUNCTION catalog_age_step(age integer, unit text) RETURNS integer AS $$
    SELECT CASE unit WHEN 'days' THEN age WHEN 'months' THEN 100 + age
        WHEN 'years' THEN 100 + 12 * age END
$$ LANGUAGE sql IMMUTABLE;
ALTER TABLE catalog_referenceinterval
    ADD CONSTRAINT referenceinterval_ages_in_order CHECK (
        catalog_age_step(age_under, age_under_unit)
            > coalesce(catalog_age_step(age_from, age_from_unit), 0)
    ),
    ADD CONSTRAINT referenceinterval_limits_are_numbers CHECK (low <> 'NaN' AND high <> 'NaN'),
    ADD CONSTRAINT referenceinterval_no_overlap EXCLUDE USING gist (
        int8range(result_field_id, result_field_id, '[]') WITH &&,
        int8range(sex_id, sex_id, '[]') WITH &&,
        int4range(catalog_age_step(age_from, age_from_unit),
            catalog_age_step(age_under, age_under_unit)) WITH &&
    ) WHERE (is_active);

CREATE TRIGGER catalog_referenceinterval_is_fixed
    BEFORE UPDATE ON catalog_referenceinterval
    FOR EACH ROW
    WHEN (NEW.is_active OR NOT OLD.is_active
        OR to_jsonb(OLD) - 'is_active' IS DISTINCT FROM to_jsonb(NEW) - 'is_active')
    EXECUTE FUNCTION catalog_clinical_meaning_is_fixed(
        'A reference interval never changes once saved. Retire it and add another.');
CREATE TRIGGER catalog_referenceinterval_is_kept
    BEFORE DELETE ON catalog_referenceinterval
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_meaning_is_fixed(
        'A reference interval is retired, never deleted.');

CREATE FUNCTION catalog_reference_interval_agrees() RETURNS trigger AS $$
DECLARE
    field catalog_resultfield;
BEGIN
    -- With the field's row held, its unit cannot change before this interval commits.
    SELECT * INTO field FROM catalog_resultfield WHERE id = NEW.result_field_id FOR SHARE;
    IF field.kind IS DISTINCT FROM 'numeric' OR field.unit_id IS DISTINCT FROM NEW.unit_id
        OR NOT NEW.is_active THEN
        RAISE EXCEPTION 'A reference interval is added active, to a number, in its unit.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_referenceinterval_agrees
    BEFORE INSERT ON catalog_referenceinterval
    FOR EACH ROW EXECUTE FUNCTION catalog_reference_interval_agrees();

CREATE FUNCTION catalog_resultfield_unit_is_held() RETURNS trigger AS $$
BEGIN
    IF EXISTS (
        SELECT FROM catalog_referenceinterval WHERE result_field_id = NEW.id AND is_active
    ) THEN
        RAISE EXCEPTION 'A result field keeps its unit while it has active reference intervals.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_resultfield_unit_is_held
    BEFORE UPDATE ON catalog_resultfield
    FOR EACH ROW WHEN (OLD.unit_id IS DISTINCT FROM NEW.unit_id)
    EXECUTE FUNCTION catalog_resultfield_unit_is_held();
"""
DROP_RULES = """
DROP TRIGGER catalog_resultfield_unit_is_held ON catalog_resultfield;
DROP FUNCTION catalog_resultfield_unit_is_held();
DROP TRIGGER catalog_referenceinterval_agrees ON catalog_referenceinterval;
DROP FUNCTION catalog_reference_interval_agrees();
DROP TRIGGER catalog_referenceinterval_is_kept ON catalog_referenceinterval;
DROP TRIGGER catalog_referenceinterval_is_fixed ON catalog_referenceinterval;
ALTER TABLE catalog_referenceinterval
    DROP CONSTRAINT referenceinterval_no_overlap,
    DROP CONSTRAINT referenceinterval_limits_are_numbers,
    DROP CONSTRAINT referenceinterval_ages_in_order;
DROP FUNCTION catalog_age_step(integer, text);
"""
# The last operation, so on the reverse it runs first, before any rule is dropped.
REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE catalog_referenceinterval IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM catalog_referenceinterval) OR EXISTS (
        SELECT FROM core_auditevent WHERE object_type = 'catalog.referenceinterval'
    ) THEN
        RAISE EXCEPTION 'catalog.0013_reference_intervals stays applied: the database holds '
            'reference intervals or their recorded history.' USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0012_clinical_tests"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReferenceInterval",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "age_from",
                    models.PositiveSmallIntegerField(
                        blank=True, null=True, verbose_name="Age from"
                    ),
                ),
                (
                    "age_from_unit",
                    models.CharField(
                        blank=True,
                        choices=[("days", "Days"), ("months", "Months"), ("years", "Years")],
                        max_length=6,
                        verbose_name="Age from unit",
                    ),
                ),
                (
                    "age_under",
                    models.PositiveSmallIntegerField(
                        blank=True, null=True, verbose_name="Age under"
                    ),
                ),
                (
                    "age_under_unit",
                    models.CharField(
                        blank=True,
                        choices=[("days", "Days"), ("months", "Months"), ("years", "Years")],
                        max_length=6,
                        verbose_name="Age under unit",
                    ),
                ),
                (
                    "low",
                    models.DecimalField(
                        blank=True,
                        decimal_places=6,
                        max_digits=18,
                        null=True,
                        verbose_name="Lower limit",
                    ),
                ),
                (
                    "high",
                    models.DecimalField(
                        blank=True,
                        decimal_places=6,
                        max_digits=18,
                        null=True,
                        verbose_name="Upper limit",
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        help_text="Where the limits come from, for example the laboratory's own study or the manufacturer's insert.",
                        max_length=200,
                        validators=[catalog.clinical_models.readable_line],
                    ),
                ),
                (
                    "is_active",
                    models.BooleanField(default=True, editable=False, verbose_name="Active"),
                ),
                (
                    "result_field",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reference_intervals",
                        to="catalog.resultfield",
                    ),
                ),
                (
                    "sex",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.sexvalue",
                    ),
                ),
                (
                    "unit",
                    models.ForeignKey(
                        editable=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.unit",
                    ),
                ),
            ],
            options={
                "ordering": ["result_field", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("low__isnull", False), ("high__isnull", False), _connector="OR"
                        ),
                        name="referenceinterval_has_limit",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("low__isnull", True),
                            ("high__isnull", True),
                            ("low__lte", models.F("high")),
                            _connector="OR",
                        ),
                        name="referenceinterval_limits_in_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("age_from__isnull", True), ("age_from_unit", "")),
                            models.Q(
                                ("age_from__isnull", False),
                                ("age_from__range", (0, 30)),
                                ("age_from_unit", "days"),
                            ),
                            models.Q(
                                ("age_from__isnull", False),
                                ("age_from__range", (1, 23)),
                                ("age_from_unit", "months"),
                            ),
                            models.Q(
                                ("age_from__isnull", False),
                                ("age_from__range", (1, 150)),
                                ("age_from_unit", "years"),
                            ),
                            _connector="OR",
                        ),
                        name="referenceinterval_age_from",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("age_under__isnull", True), ("age_under_unit", "")),
                            models.Q(
                                ("age_under__isnull", False),
                                ("age_under__range", (0, 30)),
                                ("age_under_unit", "days"),
                            ),
                            models.Q(
                                ("age_under__isnull", False),
                                ("age_under__range", (1, 23)),
                                ("age_under_unit", "months"),
                            ),
                            models.Q(
                                ("age_under__isnull", False),
                                ("age_under__range", (1, 150)),
                                ("age_under_unit", "years"),
                            ),
                            _connector="OR",
                        ),
                        name="referenceinterval_age_under",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("source__regex", "\\S")),
                        name="referenceinterval_source_given",
                    ),
                ],
            },
        ),
        migrations.RunSQL(RULES, DROP_RULES),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
