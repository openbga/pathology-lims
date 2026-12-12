import django.contrib.postgres.fields
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

RULES = """
CREATE TRIGGER stations_inventory_kept BEFORE UPDATE OR DELETE ON stations_inventory
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER stations_scan_kept BEFORE UPDATE OR DELETE ON stations_scan
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- A mixed-case list or a repeated key would make the count meaningless.
CREATE FUNCTION stations_check_inventory() RETURNS trigger AS $$
BEGIN
    IF cardinality(NEW.slide_ids) <> (
        SELECT count(*) FROM histology_slide s
        JOIN cases_part p ON p.id = s.part_id
        WHERE s.id = ANY(NEW.slide_ids) AND p.case_id = NEW.case_id
            AND s.kind <> 'unstained' AND s.rejected_at IS NULL
    ) THEN
        RAISE EXCEPTION 'An inventory lists distinct slides of its case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stations_inventory_keys BEFORE INSERT ON stations_inventory
FOR EACH ROW EXECUTE FUNCTION stations_check_inventory();

-- The referenced identities cannot move or be deleted. Read their keys without taking a
-- second case lock: two simultaneous mismatches may name each other's case.
CREATE FUNCTION stations_case_of(kind text, item bigint) RETURNS bigint AS $$
    SELECT CASE kind
        WHEN 'case' THEN (SELECT id FROM cases_case WHERE id = item)
        WHEN 'part' THEN (SELECT case_id FROM cases_part WHERE id = item)
        WHEN 'block' THEN (SELECT p.case_id FROM histology_block b
                            JOIN cases_part p ON p.id = b.part_id WHERE b.id = item)
        WHEN 'slide' THEN (SELECT p.case_id FROM histology_slide s
                            JOIN cases_part p ON p.id = s.part_id WHERE s.id = item)
    END
$$ LANGUAGE sql STABLE STRICT;

CREATE FUNCTION stations_check_scan() RETURNS trigger AS $$
BEGIN
    IF stations_case_of(NEW.scanned_kind, NEW.scanned_id) IS DISTINCT FROM NEW.scanned_case_id
       OR (NEW.station = 'lookup' AND NEW.case_id IS DISTINCT FROM NEW.scanned_case_id)
       OR (NEW.station <> 'lookup'
           AND stations_case_of(NEW.source_kind, NEW.source_id) IS DISTINCT FROM NEW.case_id)
    THEN
        RAISE EXCEPTION 'The identifier must refer to an item of its case.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.confirmed_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM stations_scan WHERE id = NEW.confirmed_id AND confirmed_id IS NULL
        AND actor_id = NEW.actor_id AND station = NEW.station AND case_id = NEW.case_id
        AND source_kind = NEW.source_kind AND source_id = NEW.source_id
        AND material = NEW.material AND outcome = 'matched'
    ) THEN
        RAISE EXCEPTION 'A child scan requires this operator to match its source first.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.inventory_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM stations_inventory WHERE id = NEW.inventory_id AND case_id = NEW.case_id
            AND material = NEW.material
            AND (NEW.outcome NOT IN ('matched', 'already')
                 OR (NEW.scanned_kind = 'slide' AND NEW.scanned_id = ANY(slide_ids)))
    ) THEN
        RAISE EXCEPTION 'Assembly counts only slides listed in its inventory.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.outcome = 'already' AND NOT EXISTS (
        SELECT 1 FROM stations_scan WHERE inventory_id = NEW.inventory_id
            AND scanned_id = NEW.scanned_id AND outcome = 'matched'
    ) THEN
        RAISE EXCEPTION 'This inventory has no prior match for the slide.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.outcome = 'matched' AND NEW.inventory_id IS NULL AND NOT (
        CASE
            WHEN NEW.confirmed_id IS NULL THEN
                NEW.scanned_kind = NEW.source_kind AND NEW.scanned_id = NEW.source_id
            WHEN NEW.station = 'grossing' THEN NEW.scanned_kind = 'block' AND EXISTS (
                SELECT 1 FROM histology_block WHERE id = NEW.scanned_id AND part_id = NEW.source_id
            )
            ELSE NEW.scanned_kind = 'slide' AND EXISTS (
                SELECT 1 FROM histology_slide WHERE id = NEW.scanned_id AND (
                    (NEW.source_kind = 'part' AND part_id = NEW.source_id AND block_id IS NULL)
                    OR (NEW.source_kind = 'block' AND block_id = NEW.source_id)
                )
            )
        END
    ) THEN
        RAISE EXCEPTION 'A match names the selected item or a child of its confirmed source.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER stations_scan_keys BEFORE INSERT ON stations_scan
FOR EACH ROW EXECUTE FUNCTION stations_check_scan();
"""

REVERSE = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying stations.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE stations_inventory, stations_scan IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM stations_inventory) OR EXISTS (SELECT 1 FROM stations_scan)
       OR EXISTS (SELECT 1 FROM core_auditevent
                  WHERE object_type IN ('stations.inventory', 'stations.scan'))
    THEN
        RAISE EXCEPTION 'Station scans and inventories must be retained.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER stations_scan_keys ON stations_scan;
DROP FUNCTION stations_check_scan();
DROP FUNCTION stations_case_of(text, bigint);
DROP TRIGGER stations_inventory_keys ON stations_inventory;
DROP FUNCTION stations_check_inventory();
DROP TRIGGER stations_scan_kept ON stations_scan;
DROP TRIGGER stations_inventory_kept ON stations_inventory;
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
            name="Inventory",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "slide_ids",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.PositiveBigIntegerField(), size=None
                    ),
                ),
                ("material", models.CharField(max_length=64)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="Scan",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("scanned_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "station",
                    models.CharField(
                        choices=[
                            ("lookup", "Scan"),
                            ("grossing", "Grossing"),
                            ("embedding", "Embedding"),
                            ("microtomy", "Microtomy"),
                            ("staining", "Staining"),
                            ("assembly", "Case assembly"),
                        ],
                        max_length=10,
                    ),
                ),
                (
                    "source_kind",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("case", "Case"),
                            ("part", "Part"),
                            ("block", "Block"),
                            ("slide", "Slide"),
                        ],
                        max_length=5,
                    ),
                ),
                ("source_id", models.PositiveBigIntegerField(null=True)),
                ("material", models.CharField(blank=True, max_length=64)),
                ("scanned_case_id", models.PositiveBigIntegerField(null=True)),
                (
                    "scanned_kind",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("case", "Case"),
                            ("part", "Part"),
                            ("block", "Block"),
                            ("slide", "Slide"),
                        ],
                        max_length=5,
                    ),
                ),
                ("scanned_id", models.PositiveBigIntegerField(null=True)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("found", "Found"),
                            ("unknown", "Not found"),
                            ("matched", "Match"),
                            ("mismatch", "Mismatch"),
                            ("already", "Already scanned"),
                            ("stale", "Work changed"),
                        ],
                        max_length=10,
                    ),
                ),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "case",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.case",
                    ),
                ),
                (
                    "confirmed",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="stations.scan",
                    ),
                ),
                (
                    "inventory",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="stations.inventory",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="inventory",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("material__regex", "^[0-9a-f]{64}$"), ("slide_ids__len__gt", 0)
                ),
                name="stations_inventory_list",
            ),
        ),
        migrations.AddConstraint(
            model_name="scan",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("confirmed", None),
                        ("inventory", None),
                        ("material", ""),
                        ("outcome__in", ("found", "unknown")),
                        ("source_id", None),
                        ("source_kind", ""),
                        ("station", "lookup"),
                    ),
                    models.Q(
                        ("case__isnull", False),
                        ("material__regex", "^[0-9a-f]{64}$"),
                        ("outcome__in", ("matched", "mismatch", "unknown", "already", "stale")),
                        ("source_id__gt", 0),
                        ("source_id__isnull", False),
                        models.Q(
                            models.Q(
                                ("inventory", None),
                                ("source_kind", "part"),
                                ("station", "grossing"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory", None),
                                ("source_kind", "block"),
                                ("station", "embedding"),
                            ),
                            models.Q(
                                ("inventory", None),
                                ("source_kind__in", ("part", "block")),
                                ("station", "microtomy"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory", None),
                                ("source_kind", "slide"),
                                ("station", "staining"),
                            ),
                            models.Q(
                                ("confirmed", None),
                                ("inventory__isnull", False),
                                ("source_id", models.F("case")),
                                ("source_kind", "case"),
                                ("station", "assembly"),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="stations_scan_selection",
            ),
        ),
        migrations.AddConstraint(
            model_name="scan",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("outcome__in", ("unknown", "stale")),
                        ("scanned_case_id", None),
                        ("scanned_id", None),
                        ("scanned_kind", ""),
                    ),
                    models.Q(
                        ("scanned_case_id__gt", 0),
                        ("scanned_case_id__isnull", False),
                        ("scanned_id__gt", 0),
                        ("scanned_id__isnull", False),
                        ("scanned_kind__in", ["case", "part", "block", "slide"]),
                        models.Q(("outcome", "unknown"), _negated=True),
                    ),
                    _connector="OR",
                ),
                name="stations_scan_resolution",
            ),
        ),
        migrations.AddConstraint(
            model_name="scan",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("outcome", "already"), _negated=True),
                    ("station", "assembly"),
                    _connector="OR",
                ),
                name="stations_repeat_inventory",
            ),
        ),
        migrations.AddConstraint(
            model_name="scan",
            constraint=models.UniqueConstraint(
                condition=models.Q(("outcome", "matched"), ("station", "assembly")),
                fields=("inventory", "scanned_id"),
                name="stations_count_slide_once",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
