"""Keep correlation classification on the exact interpretation revision."""

from importlib import import_module

from django.db import migrations, models

RULES = import_module("catalog.migrations.0007_gynecology_settings").RULES


def previous(name):
    start = RULES.index(f"CREATE FUNCTION catalog_gynecology_{name}(")
    end = RULES.index(";", RULES.index("$$ LANGUAGE", start)) + 1
    return RULES[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


OLD_REVISION = previous("revision")
OLD_EFFECTIVE = previous("effective")

# A legacy writer omits the field from both snapshots. Fill only missing keys
# in the local copies, leaving every stored event and the empty creation
# "before" unchanged. An omitted flag can never stand for a true value.
REVISION = OLD_REVISION.replace(
    "    IF parent.id IS NULL",
    """
    IF NEW.sequence > 1 THEN
        prior := '{"requires_correlation": false}'::jsonb || prior;
        audit.before := '{"requires_correlation": false}'::jsonb || audit.before;
    END IF;
    audit.after := '{"requires_correlation": false}'::jsonb || audit.after;
    IF parent.requires_correlation IS DISTINCT FROM NEW.requires_correlation
        OR parent.id IS NULL""",
)
EFFECTIVE = OLD_EFFECTIVE.replace(
    "OR r.is_negative <> original.is_negative",
    """OR r.is_negative <> original.is_negative
                    OR r.requires_correlation <> original.requires_correlation""",
)

# Even an explicit false in an audit snapshot would prevent the next edit
# under 0007, which compares the previous snapshot verbatim.
REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying catalog.0008 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE catalog_gynecologychoice, catalog_gynecologychoicerevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM catalog_gynecologychoice WHERE requires_correlation)
        OR EXISTS (SELECT FROM catalog_gynecologychoicerevision WHERE requires_correlation)
        OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'catalog.gynecologychoice'
            AND (before ? 'requires_correlation' OR after ? 'requires_correlation'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply catalog.0008 while correlation settings history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0007_gynecology_settings"),
    ]

    operations = [
        migrations.AddField(
            model_name="gynecologychoice",
            name="requires_correlation",
            field=models.BooleanField(
                db_default=False, default=False, verbose_name="High-grade or malignant"
            ),
        ),
        migrations.AddField(
            model_name="gynecologychoicerevision",
            name="requires_correlation",
            field=models.BooleanField(
                db_default=False, default=False, verbose_name="High-grade or malignant"
            ),
        ),
        migrations.AddConstraint(
            model_name="gynecologychoice",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("requires_correlation", False),
                    models.Q(
                        ("allow_release", False), ("is_negative", False), ("kind", "interpretation")
                    ),
                    _connector="OR",
                ),
                name="gynecology_choice_correlation",
                violation_error_message="Only an interpretation without Negative or Allow cytotechnologist release can be marked high-grade or malignant.",
            ),
        ),
        migrations.RunSQL(REVISION, OLD_REVISION),
        migrations.RunSQL(EFFECTIVE, OLD_EFFECTIVE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
