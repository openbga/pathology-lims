"""Keep the laboratory's unsatisfactory classification on each issued interpretation."""

from importlib import import_module

from django.db import migrations, models

previous = import_module("catalog.migrations.0008_gynecology_correlation")

# 0008 fills omitted keys only in its local copies of the previous and current
# snapshots. For earlier writers omission means unclassified, never an explicit No.
REVISION = previous.REVISION.replace(
    '{"requires_correlation": false}',
    '{"requires_correlation": false, "is_unsatisfactory": null}',
).replace(
    "IF parent.requires_correlation IS DISTINCT FROM NEW.requires_correlation",
    """IF parent.is_unsatisfactory IS DISTINCT FROM NEW.is_unsatisfactory
        OR parent.requires_correlation IS DISTINCT FROM NEW.requires_correlation""",
)
EFFECTIVE = previous.EFFECTIVE.replace(
    "OR r.requires_correlation <> original.requires_correlation",
    """OR r.requires_correlation <> original.requires_correlation
                    OR r.is_unsatisfactory IS DISTINCT FROM original.is_unsatisfactory""",
)

# A snapshot containing even an explicit null fails 0008's comparison with the
# next edit. Reversal is safe only before the new writer has recorded that key.
REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying catalog.0009 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE catalog_gynecologychoice, catalog_gynecologychoicerevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM catalog_gynecologychoice WHERE is_unsatisfactory IS NOT NULL)
        OR EXISTS (SELECT FROM catalog_gynecologychoicerevision WHERE is_unsatisfactory IS NOT NULL)
        OR EXISTS (SELECT FROM core_auditevent WHERE object_type = 'catalog.gynecologychoice'
            AND (before ? 'is_unsatisfactory' OR after ? 'is_unsatisfactory'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply catalog.0009 while unsatisfactory settings history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_gynecology_correlation"),
    ]

    operations = [
        migrations.AddField(
            model_name="gynecologychoice",
            name="is_unsatisfactory",
            field=models.BooleanField(blank=True, null=True, verbose_name="Unsatisfactory"),
        ),
        migrations.AddField(
            model_name="gynecologychoicerevision",
            name="is_unsatisfactory",
            field=models.BooleanField(blank=True, null=True, verbose_name="Unsatisfactory"),
        ),
        migrations.AddConstraint(
            model_name="gynecologychoice",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("is_unsatisfactory__isnull", True), ("kind", "interpretation"), _connector="OR"
                ),
                name="gynecology_choice_unsatisfactory_kind",
                violation_error_message="Leave Unsatisfactory set to Unclassified for adequacy.",
            ),
        ),
        migrations.AddConstraint(
            model_name="gynecologychoice",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("is_unsatisfactory__isnull", True),
                    ("is_unsatisfactory", False),
                    models.Q(
                        ("allow_release", False),
                        ("is_negative", False),
                        ("requires_correlation", False),
                    ),
                    _connector="OR",
                ),
                name="gynecology_choice_unsatisfactory_flags",
                violation_error_message="To choose Yes for Unsatisfactory, clear Negative, Allow cytotechnologist release and High-grade or malignant.",
            ),
        ),
        migrations.RunSQL(REVISION, previous.REVISION),
        migrations.RunSQL(EFFECTIVE, previous.EFFECTIVE),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
