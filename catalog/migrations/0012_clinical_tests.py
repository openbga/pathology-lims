"""Clinical sections, specimen types, units, and clinical tests with their result fields and
versions. No section, unit or test ships: the laboratory adds its own.

The database rules follow the other reference lists (0003, whose two functions the triggers
reuse) and the stains (0005): codes and ids never change and nothing is deleted. A unit's symbol
and a result field's test and type are fixed too. A version is append-only, takes its test's next
number, holds exactly what the test is when it is written (catalog.clinical_tests.content) and
carries the SHA-256 of that content's canonical text (0010). A change to what a test is commits
only with the version that holds it; renaming a section or specimen type is no such change.

Unapplying is refused while the database holds one of these records or its recorded history.
"""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

import catalog.clinical_models

TABLES = (
    ("catalog_clinicalsection", "clinical section"),
    ("catalog_specimentype", "specimen type"),
    ("catalog_unit", "unit"),
    ("catalog_clinicaltest", "clinical test"),
    ("catalog_resultfield", "result field"),
)
RULES = (
    "".join(
        f"""
CREATE TRIGGER {table}_identity_is_fixed
    BEFORE UPDATE OF id, code ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('{kind}');
CREATE TRIGGER {table}_is_kept
    BEFORE DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('{kind}');
"""
        for table, kind in TABLES
    )
    + """
CREATE FUNCTION catalog_clinical_meaning_is_fixed() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '%', TG_ARGV[0] USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_unit_symbol_is_fixed
    BEFORE UPDATE ON catalog_unit
    FOR EACH ROW WHEN (OLD.symbol IS DISTINCT FROM NEW.symbol)
    EXECUTE FUNCTION catalog_clinical_meaning_is_fixed('A unit symbol never changes once saved.');
CREATE TRIGGER catalog_resultfield_meaning_is_fixed
    BEFORE UPDATE ON catalog_resultfield
    FOR EACH ROW
    WHEN (OLD.test_id IS DISTINCT FROM NEW.test_id OR OLD.kind IS DISTINCT FROM NEW.kind)
    EXECUTE FUNCTION catalog_clinical_meaning_is_fixed(
        'A result field keeps its test and result type.');
CREATE TRIGGER catalog_clinicaltestversion_is_fixed
    BEFORE UPDATE OR DELETE ON catalog_clinicaltestversion
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_meaning_is_fixed(
        'A clinical test version never changes and is never deleted.');

CREATE FUNCTION catalog_clinical_test_content(test_key bigint) RETURNS jsonb AS $$
    SELECT jsonb_build_object('format', 'pl.clinical-test/1', 'test', jsonb_build_object(
        'id', t.id, 'code', t.code, 'name', t.name,
        'section', jsonb_build_object('id', s.id, 'code', s.code, 'name', s.name),
        'specimen_types', (
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'id', p.id, 'code', p.code, 'name', p.name, 'container', p.container
            ) ORDER BY p.id), '[]'::jsonb)
            FROM catalog_clinicaltest_specimen_types link
            JOIN catalog_specimentype p ON p.id = link.specimentype_id
            WHERE link.clinicaltest_id = t.id
        ),
        'fields', (
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'id', f.id, 'code', f.code, 'name', f.name, 'kind', f.kind,
                'unit', CASE WHEN u.id IS NULL THEN 'null'::jsonb
                    ELSE jsonb_build_object('id', u.id, 'code', u.code, 'symbol', u.symbol) END,
                'decimals', f.decimals, 'choices', f.choices, 'position', f.position
            ) ORDER BY f.position, f.id), '[]'::jsonb)
            FROM catalog_resultfield f LEFT JOIN catalog_unit u ON u.id = f.unit_id
            WHERE f.test_id = t.id AND f.is_active
        )
    ))
    FROM catalog_clinicaltest t JOIN catalog_clinicalsection s ON s.id = t.section_id
    WHERE t.id = test_key
$$ LANGUAGE sql STABLE;

CREATE FUNCTION catalog_clinical_version_agrees() RETURNS trigger AS $$
DECLARE
    last_sequence integer;
BEGIN
    -- With the test's row locked, versions are numbered one at a time and the test cannot change
    -- between this check and the insert.
    PERFORM 1 FROM catalog_clinicaltest WHERE id = NEW.test_id FOR UPDATE;
    SELECT coalesce(max(sequence), 0) INTO last_sequence
        FROM catalog_clinicaltestversion WHERE test_id = NEW.test_id;
    IF NEW.sequence <> last_sequence + 1 THEN
        RAISE EXCEPTION 'A clinical test version takes the next number of its test.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.data IS DISTINCT FROM catalog_clinical_test_content(NEW.test_id)
        OR jsonb_array_length(NEW.data->'test'->'specimen_types') = 0 THEN
        RAISE EXCEPTION 'A clinical test version holds what its test is when it is written, with '
            'at least one specimen type.' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.data_sha256 IS DISTINCT FROM
            encode(sha256(convert_to(catalog_template_canonical(NEW.data), 'UTF8')), 'hex') THEN
        RAISE EXCEPTION 'A clinical test version''s checksum is the SHA-256 of its content.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_clinicaltestversion_agrees
    BEFORE INSERT ON catalog_clinicaltestversion
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_version_agrees();

-- Checked at commit, when the change's version has been written. The trigger's argument is the
-- column of its table that names the test. A row moved between two tests changes both.
CREATE FUNCTION catalog_clinical_test_is_frozen() RETURNS trigger AS $$
DECLARE
    test_key bigint;
    newest jsonb;
BEGIN
    FOR test_key IN
        SELECT DISTINCT changed.id FROM (VALUES
            ((to_jsonb(OLD)->>TG_ARGV[0])::bigint), ((to_jsonb(NEW)->>TG_ARGV[0])::bigint)
        ) AS changed (id) WHERE changed.id IS NOT NULL
    LOOP
        SELECT data INTO newest FROM catalog_clinicaltestversion
            WHERE test_id = test_key ORDER BY sequence DESC LIMIT 1;
        IF newest IS DISTINCT FROM catalog_clinical_test_content(test_key) THEN
            RAISE EXCEPTION 'A change to what a clinical test is, or to its result fields, is '
                'saved with its next version.' USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER catalog_clinicaltest_starts_frozen
    AFTER INSERT ON catalog_clinicaltest DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_test_is_frozen('id');
CREATE CONSTRAINT TRIGGER catalog_clinicaltest_is_frozen
    AFTER UPDATE ON catalog_clinicaltest DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    WHEN (OLD.name IS DISTINCT FROM NEW.name OR OLD.section_id IS DISTINCT FROM NEW.section_id)
    EXECUTE FUNCTION catalog_clinical_test_is_frozen('id');
CREATE CONSTRAINT TRIGGER catalog_clinicaltest_types_are_frozen
    AFTER INSERT OR UPDATE OR DELETE ON catalog_clinicaltest_specimen_types
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_test_is_frozen('clinicaltest_id');
CREATE CONSTRAINT TRIGGER catalog_resultfield_is_frozen
    AFTER INSERT OR UPDATE ON catalog_resultfield DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION catalog_clinical_test_is_frozen('test_id');
"""
)
DROP_RULES = """
DROP TRIGGER catalog_resultfield_is_frozen ON catalog_resultfield;
DROP TRIGGER catalog_clinicaltest_types_are_frozen ON catalog_clinicaltest_specimen_types;
DROP TRIGGER catalog_clinicaltest_is_frozen ON catalog_clinicaltest;
DROP TRIGGER catalog_clinicaltest_starts_frozen ON catalog_clinicaltest;
DROP FUNCTION catalog_clinical_test_is_frozen();
DROP TRIGGER catalog_clinicaltestversion_agrees ON catalog_clinicaltestversion;
DROP FUNCTION catalog_clinical_version_agrees();
DROP FUNCTION catalog_clinical_test_content(bigint);
DROP TRIGGER catalog_clinicaltestversion_is_fixed ON catalog_clinicaltestversion;
DROP TRIGGER catalog_resultfield_meaning_is_fixed ON catalog_resultfield;
DROP TRIGGER catalog_unit_symbol_is_fixed ON catalog_unit;
DROP FUNCTION catalog_clinical_meaning_is_fixed();
""" + "".join(
    f"""
DROP TRIGGER {table}_is_kept ON {table};
DROP TRIGGER {table}_identity_is_fixed ON {table};
"""
    for table, kind in TABLES
)
# The last operation, so on the reverse it runs first, before any rule is dropped.
REVERSE_GUARD = """
DO $$
BEGIN
    LOCK TABLE catalog_clinicalsection, catalog_specimentype, catalog_unit, catalog_clinicaltest
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM catalog_clinicalsection)
        OR EXISTS (SELECT FROM catalog_specimentype)
        OR EXISTS (SELECT FROM catalog_unit)
        OR EXISTS (SELECT FROM catalog_clinicaltest)
        OR EXISTS (
            SELECT FROM core_auditevent WHERE object_type IN ('catalog.clinicalsection',
                'catalog.specimentype', 'catalog.unit', 'catalog.clinicaltest',
                'catalog.resultfield')
        )
    THEN
        RAISE EXCEPTION 'catalog.0012_clinical_tests stays applied: the database holds clinical '
            'sections, specimen types, units or tests, or their recorded history.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0011_merge_turnaround_report_templates"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ClinicalSection",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        error_messages={
                            "unique": "Another clinical section already uses this code."
                        },
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example CHEM or HEME.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The name staff see, for example Chemistry.", max_length=80
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="clinicalsection_active_name",
                        violation_error_message="Another active clinical section already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="clinicalsection_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="SpecimenType",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        error_messages={"unique": "Another specimen type already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example SERUM or WB-EDTA.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The name staff see, for example Serum.", max_length=80
                    ),
                ),
                (
                    "container",
                    models.CharField(
                        blank=True,
                        help_text="Optional. What the specimen arrives in, for example Red-top tube.",
                        max_length=80,
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="specimentype_active_name",
                        violation_error_message="Another active specimen type already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="specimentype_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ClinicalTest",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        error_messages={"unique": "Another clinical test already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example GLU.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The name staff see, for example Glucose.", max_length=120
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "section",
                    models.ForeignKey(
                        help_text="The section that performs the test.",
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="tests",
                        to="catalog.clinicalsection",
                    ),
                ),
                (
                    "specimen_types",
                    models.ManyToManyField(
                        help_text="Every specimen type the test can be performed on.",
                        related_name="tests",
                        to="catalog.specimentype",
                        verbose_name="Specimen types",
                    ),
                ),
            ],
            options={
                "ordering": ["name", "pk"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="Unit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        error_messages={"unique": "Another unit already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example MMOL-L.",
                        max_length=20,
                        unique=True,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The unit in words, for example Millimoles per liter.",
                        max_length=80,
                    ),
                ),
                (
                    "symbol",
                    models.CharField(
                        help_text="Shown with results exactly as written here, for example mmol/L. It never changes once saved.",
                        max_length=40,
                        validators=[catalog.clinical_models.one_printed_line],
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="unit_active_name",
                        violation_error_message="Another active unit already has this name.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="unit_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("is_active", True)),
                        fields=("symbol",),
                        name="unit_active_symbol",
                        violation_error_code="unique",
                        violation_error_message="Another active unit already has this symbol.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("symbol__regex", "\\S")), name="unit_symbol_given"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="ResultField",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        help_text="A short code, unique within the test, for example WBC. Letters are saved as capitals. It never changes once saved.",
                        max_length=20,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^[A-Z0-9][A-Z0-9_-]*$",
                                "Use capital letters, digits, hyphens and underscores, starting with a letter or digit.",
                            )
                        ],
                    ),
                ),
                (
                    "name",
                    models.CharField(
                        help_text="The name of the line, for example White blood cells.",
                        max_length=80,
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("numeric", "Number"),
                            ("choice", "Choice from a list"),
                            ("text", "Text"),
                        ],
                        help_text="What staff record. It never changes once saved.",
                        max_length=10,
                        verbose_name="Result type",
                    ),
                ),
                (
                    "decimals",
                    models.PositiveSmallIntegerField(
                        blank=True,
                        help_text="Numbers only. How many decimal places are reported, 0 to 6.",
                        null=True,
                        verbose_name="Decimal places",
                    ),
                ),
                ("choices", models.JSONField(blank=True, default=list)),
                (
                    "position",
                    models.PositiveSmallIntegerField(
                        default=0,
                        help_text="Where it appears in lists; lower comes first.",
                        validators=[django.core.validators.MaxValueValidator(999)],
                        verbose_name="Order",
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "test",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="fields",
                        to="catalog.clinicaltest",
                    ),
                ),
                (
                    "unit",
                    models.ForeignKey(
                        blank=True,
                        help_text="Numbers only. Leave empty for a number without a unit, such as a ratio.",
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="catalog.unit",
                    ),
                ),
            ],
            options={
                "ordering": ["test", "position", "pk"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="ClinicalTestVersion",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("data", models.JSONField()),
                ("data_sha256", models.CharField(max_length=64)),
                ("reason", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "test",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="versions",
                        to="catalog.clinicaltest",
                    ),
                ),
            ],
            options={
                "ordering": ["test", "-sequence"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("test", "sequence"), name="clinicaltestversion_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="clinicaltestversion_first"
                    ),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="clinicaltest",
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower("name"),
                condition=models.Q(("is_active", True)),
                name="clinicaltest_active_name",
                violation_error_message="Another active clinical test already has this name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="clinicaltest",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                name="clinicaltest_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
            ),
        ),
        migrations.AddConstraint(
            model_name="resultfield",
            constraint=models.UniqueConstraint(
                fields=("test", "code"),
                name="resultfield_test_code",
                violation_error_message="Another result field of this test already uses this code.",
            ),
        ),
        migrations.AddConstraint(
            model_name="resultfield",
            constraint=models.UniqueConstraint(
                models.F("test"),
                django.db.models.functions.text.Lower("name"),
                condition=models.Q(("is_active", True)),
                name="resultfield_active_name",
                violation_error_message="Another active result field of this test has this name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="resultfield",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                name="resultfield_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
            ),
        ),
        migrations.AddConstraint(
            model_name="resultfield",
            constraint=models.CheckConstraint(
                condition=models.Q(("position__lte", 999)), name="resultfield_position"
            ),
        ),
        migrations.AddConstraint(
            model_name="resultfield",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("choices", []),
                        ("decimals__isnull", False),
                        ("decimals__lte", 6),
                        ("kind", "numeric"),
                    ),
                    models.Q(
                        ("decimals__isnull", True),
                        ("kind", "choice"),
                        ("unit__isnull", True),
                        models.Q(("choices", []), _negated=True),
                    ),
                    models.Q(
                        ("choices", []),
                        ("decimals__isnull", True),
                        ("kind", "text"),
                        ("unit__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="resultfield_kind_details",
                violation_error_message="Check the details for this result type.",
            ),
        ),
        migrations.RunSQL(RULES, DROP_RULES),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
