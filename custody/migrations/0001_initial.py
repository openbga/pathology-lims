import django.core.validators
import django.db.models.deletion
import django.db.models.functions.datetime
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

RULES = """
-- Codes and keys are permanent. Each accepted edit also freezes a revision, so a check
-- can cite the location as read, even when a rename commits before the check does.
CREATE FUNCTION custody_location_changed() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR
       (TG_OP = 'INSERT' AND NEW.revision <> 1) OR
       (TG_OP = 'UPDATE' AND (
           NEW.id <> OLD.id OR NEW.code <> OLD.code OR NEW.revision <> OLD.revision + 1
           OR (NEW.name, NEW.kind, NEW.is_active) = (OLD.name, OLD.kind, OLD.is_active)))
    THEN
        RAISE EXCEPTION 'A location keeps its code. Every edit advances its revision.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND (OLD.kind = 'external') <> (NEW.kind = 'external') AND EXISTS (
        SELECT 1 FROM custody_locationrevision r JOIN custody_custodyevent e ON e.destination_id = r.id
        WHERE r.location_id = OLD.id
    ) THEN
        RAISE EXCEPTION 'A used location cannot switch between inside and outside.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- A signed station menu can cite its last visible revision only if no earlier
    -- revision can commit later. Serialize writers before INSERT allocates its key.
    LOCK TABLE custody_locationrevision IN SHARE ROW EXCLUSIVE MODE;
    INSERT INTO custody_locationrevision(location_id, revision, code, name, kind, is_active)
    VALUES (NEW.id, NEW.revision, NEW.code, NEW.name, NEW.kind, NEW.is_active);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER custody_location_changes AFTER INSERT OR UPDATE OR DELETE ON custody_location
FOR EACH ROW EXECUTE FUNCTION custody_location_changed();

CREATE FUNCTION custody_freeze_location() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM custody_location WHERE id = NEW.location_id AND revision = NEW.revision
        AND code = NEW.code AND name = NEW.name AND kind = NEW.kind AND is_active = NEW.is_active
    ) THEN
        RAISE EXCEPTION 'A location revision records the location just saved.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER custody_location_snapshot BEFORE INSERT ON custody_locationrevision
FOR EACH ROW EXECUTE FUNCTION custody_freeze_location();
CREATE TRIGGER custody_location_kept BEFORE UPDATE OR DELETE ON custody_locationrevision
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER custody_event_kept BEFORE UPDATE OR DELETE ON custody_custodyevent
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Handling forms one chain per item. The partial unique indexes enforce a single root
-- and a single successor even for simultaneous inserts. Observations are side references
-- to the head as seen, including on another case, never predecessors of handling.
CREATE FUNCTION custody_check_event() RETURNS trigger AS $$
DECLARE
    prior custody_custodyevent%ROWTYPE;
    origin custody_locationrevision%ROWTYPE;
    dest custody_locationrevision%ROWTYPE;
    check_row stations_scan%ROWTYPE;
    observed boolean := NEW.action = 'observed';
    correcting boolean := NEW.action = 'corrected';
    valid boolean;
BEGIN
    IF NEW.source_id IS NOT NULL THEN
        SELECT * INTO origin FROM custody_locationrevision WHERE id = NEW.source_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Missing source location.' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.destination_id IS NOT NULL THEN
        SELECT * INTO dest FROM custody_locationrevision WHERE id = NEW.destination_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Missing destination location.' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF NEW.previous_id IS NOT NULL THEN
        SELECT * INTO prior FROM custody_custodyevent WHERE id = NEW.previous_id;
        IF NOT FOUND OR prior.action = 'observed' OR prior.id >= NEW.id
           OR (prior.case_id, prior.kind, prior.item_id)
              IS DISTINCT FROM (NEW.case_id, NEW.kind, NEW.item_id)
           OR NEW.occurred_at < prior.occurred_at
        THEN
            RAISE EXCEPTION 'The preceding handling must be an earlier entry for this item.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF origin.location_id IS DISTINCT FROM (
        SELECT location_id FROM custody_locationrevision WHERE id = prior.destination_id
    ) THEN
        RAISE EXCEPTION 'Custody must start at the preceding destination.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.item_id IS NULL THEN
        IF NOT observed OR NEW.kind <> '' OR NEW.previous_id IS NOT NULL
           OR NEW.source_id IS NOT NULL OR NEW.destination_id IS NOT NULL
        THEN
            RAISE EXCEPTION 'Only an observation may have no material.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.kind NOT IN ('part', 'block', 'slide') OR NEW.case_id IS NULL
       OR stations_case_of(NEW.kind, NEW.item_id) IS DISTINCT FROM NEW.case_id
    THEN
        RAISE EXCEPTION 'The material must belong to its case.'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.occurred_at < transaction_timestamp()
       OR NEW.occurred_at > greatest(statement_timestamp(), prior.occurred_at)
    THEN
        RAISE EXCEPTION 'A custody entry records this transaction’s own time.'
            USING ERRCODE = 'check_violation';
    END IF;
    NEW.recorded_at := greatest(statement_timestamp(), NEW.occurred_at);
    IF (observed <> (NEW.handler_id IS NULL)) OR
       NEW.handled_at IS DISTINCT FROM (CASE WHEN observed THEN NULL
            WHEN correcting THEN prior.handled_at ELSE NEW.occurred_at END) OR
       (NEW.action NOT IN ('handed', 'sent') AND NEW.relinquished_by_id IS NOT NULL) OR
       (NEW.action NOT IN ('handed', 'returned') AND NEW.received_by_id IS NOT NULL) OR
       (NOT correcting AND (NEW.reason <> '' OR NEW.handler_specified)) OR
       (NEW.scan_id IS NULL AND NEW.proposed_location_id IS NOT NULL) OR
       num_nonnulls(NEW.scan_id, NEW.checked_slide_id, NEW.submission_id) <> 1
    THEN
        RAISE EXCEPTION 'Invalid custody evidence, time or handling roles.'
            USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.scan_id IS NOT NULL THEN
        SELECT * INTO check_row FROM stations_scan WHERE id = NEW.scan_id;
        IF NOT FOUND OR check_row.actor_id <> NEW.actor_id
           OR check_row.scanned_at <> NEW.occurred_at
           OR check_row.scanned_case_id IS DISTINCT FROM NEW.case_id
           OR NEW.kind <> (CASE WHEN check_row.scanned_kind = 'case' THEN ''
                               ELSE check_row.scanned_kind END)
           OR NEW.item_id IS DISTINCT FROM (CASE WHEN check_row.scanned_kind = 'case' THEN NULL
                                                ELSE check_row.scanned_id END)
           OR (check_row.station = 'lookup' AND NEW.proposed_location_id IS NOT NULL)
           OR (NEW.proposed_location_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM custody_locationrevision WHERE location_id = NEW.proposed_location_id
                AND is_active AND kind <> 'external'))
        THEN
            RAISE EXCEPTION 'A custody observation must match the resolved scan.'
                USING ERRCODE = 'check_violation';
        END IF;
        IF check_row.outcome <> 'matched' THEN
            valid := observed AND NEW.source_id IS NOT DISTINCT FROM NEW.destination_id;
        ELSE
            valid := NEW.action = 'verified' AND NEW.handler_id = NEW.actor_id AND
                (CASE WHEN NEW.proposed_location_id IS NULL THEN
                    NEW.source_id IS NOT DISTINCT FROM NEW.destination_id
                 ELSE dest.location_id = NEW.proposed_location_id AND dest.kind <> 'external' END);
        END IF;
    ELSIF NEW.checked_slide_id IS NOT NULL THEN
        valid := NEW.action = 'checked' AND NEW.kind = 'slide' AND NEW.item_id = NEW.checked_slide_id
            AND NEW.handler_id = NEW.actor_id AND NEW.source_id IS NOT DISTINCT FROM NEW.destination_id
            AND EXISTS (SELECT 1 FROM histology_slide WHERE id = NEW.item_id
                        AND checked_at = NEW.occurred_at AND checked_by_id = NEW.actor_id);
    ELSIF correcting THEN
        valid := prior.id IS NOT NULL AND btrim(NEW.reason) <> ''
            AND (NEW.handler_specified OR NEW.handler_id = prior.handler_id)
            AND (NEW.handler_id <> prior.handler_id
                 OR dest.location_id IS DISTINCT FROM origin.location_id);
    ELSIF dest.kind = 'external' THEN
        valid := NEW.action = 'sent' AND NEW.relinquished_by_id = NEW.actor_id
            AND NEW.handler_id = NEW.actor_id AND dest.location_id IS DISTINCT FROM origin.location_id;
    ELSIF origin.kind = 'external' THEN
        valid := NEW.action = 'returned' AND NEW.received_by_id = NEW.actor_id
            AND NEW.handler_id = NEW.actor_id;
    ELSIF NEW.action = 'handed' THEN
        valid := NEW.relinquished_by_id = NEW.actor_id AND NEW.received_by_id <> NEW.actor_id
            AND NEW.handler_id = NEW.received_by_id;
    ELSE
        valid := NEW.handler_id = NEW.actor_id
            AND NEW.action = CASE WHEN NEW.source_id IS NULL THEN 'placed' ELSE 'moved' END
            AND dest.location_id IS DISTINCT FROM origin.location_id;
    END IF;
    IF valid IS NOT TRUE OR (NEW.submission_id IS NOT NULL AND NOT correcting
                             AND NEW.destination_id IS NULL)
    THEN
        RAISE EXCEPTION 'This action does not match its parties, evidence and locations.'
            USING ERRCODE = 'check_violation';
    END IF;
    -- A handler correction can keep the exact current revision of a retired place.
    -- Every new destination must be active.
    IF ((NEW.action = 'verified' AND NEW.proposed_location_id IS NOT NULL)
        OR (NEW.submission_id IS NOT NULL AND NEW.destination_id IS NOT NULL)) AND NOT EXISTS (
            SELECT 1 FROM custody_location WHERE id = dest.location_id
            AND revision = dest.revision AND (
                is_active OR (correcting AND NEW.source_id = NEW.destination_id
                              AND NEW.handler_specified AND NEW.handler_id <> prior.handler_id)
            )
        )
    THEN
        RAISE EXCEPTION 'Choose an active destination.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER custody_event_consistent BEFORE INSERT ON custody_custodyevent
FOR EACH ROW EXECUTE FUNCTION custody_check_event();
"""

REVERSE = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying custody.0001 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE custody_location, custody_locationrevision, custody_custodyevent
        IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM custody_location) OR EXISTS (SELECT 1 FROM custody_locationrevision)
       OR EXISTS (SELECT 1 FROM custody_custodyevent)
       OR EXISTS (SELECT 1 FROM core_auditevent
                  WHERE object_type IN ('custody.location', 'custody.custodyevent'))
    THEN
        RAISE EXCEPTION 'Locations and custody history must be retained.'
            USING ERRCODE = 'object_in_use';
    END IF;
END;
$$;
DROP TRIGGER custody_event_consistent ON custody_custodyevent;
DROP FUNCTION custody_check_event();
DROP TRIGGER custody_event_kept ON custody_custodyevent;
DROP TRIGGER custody_location_kept ON custody_locationrevision;
DROP TRIGGER custody_location_snapshot ON custody_locationrevision;
DROP FUNCTION custody_freeze_location();
DROP TRIGGER custody_location_changes ON custody_location;
DROP FUNCTION custody_location_changed();
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("histology", "0007_slide_period_indexes"),
        ("stations", "0002_scanned_item_history"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Location",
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
                        error_messages={"unique": "Another location already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved.",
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
                ("name", models.CharField(max_length=120)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("bench", "Bench"),
                            ("processor", "Processor"),
                            ("office", "Office"),
                            ("storage", "Storage"),
                            ("external", "Outside the laboratory"),
                        ],
                        max_length=10,
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1, editable=False)),
            ],
            options={
                "ordering": ("name", "pk"),
                "default_permissions": (),
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            ("code__regex", "^[A-Z0-9][A-Z0-9_-]*$"),
                            ("kind__in", ["bench", "processor", "office", "storage", "external"]),
                            models.Q(("name", ""), _negated=True),
                        ),
                        name="custody_location_values",
                    ),
                    models.UniqueConstraint(
                        django.db.models.functions.text.Lower("name"),
                        condition=models.Q(("is_active", True)),
                        name="custody_active_name",
                        violation_error_message="Another active location already has this name.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="LocationRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=120)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("bench", "Bench"),
                            ("processor", "Processor"),
                            ("office", "Office"),
                            ("storage", "Storage"),
                            ("external", "Outside the laboratory"),
                        ],
                        max_length=10,
                    ),
                ),
                ("is_active", models.BooleanField()),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="custody.location",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="CustodyEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_id", models.PositiveBigIntegerField(null=True)),
                (
                    "kind",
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
                ("item_id", models.PositiveBigIntegerField(null=True)),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("observed", "Observed"),
                            ("verified", "Station check"),
                            ("checked", "Slide checked by identifier"),
                            ("placed", "Placed"),
                            ("moved", "Moved"),
                            ("handed", "Handed over"),
                            ("sent", "Sent outside the laboratory"),
                            ("returned", "Returned to the laboratory"),
                            ("corrected", "Correction"),
                        ],
                        max_length=10,
                    ),
                ),
                ("occurred_at", models.DateTimeField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("handled_at", models.DateTimeField(null=True)),
                ("reason", models.CharField(blank=True, max_length=1000)),
                ("proposed_location_id", models.PositiveBigIntegerField(null=True)),
                ("submission_id", models.UUIDField(null=True, unique=True)),
                ("handler_specified", models.BooleanField(default=False)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "checked_slide",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="histology.slide",
                    ),
                ),
                (
                    "handler",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "previous",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.custodyevent",
                    ),
                ),
                (
                    "received_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "relinquished_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "scan",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="custody",
                        to="stations.scan",
                    ),
                ),
                (
                    "destination",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.locationrevision",
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.locationrevision",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="locationrevision",
            constraint=models.UniqueConstraint(
                fields=("location", "revision"), name="custody_one_location_revision"
            ),
        ),
        migrations.AddIndex(
            model_name="custodyevent",
            index=models.Index(
                condition=models.Q(("action", "observed"), _negated=True),
                fields=["case_id", "kind", "item_id", "-id"],
                name="custody_latest_handling",
            ),
        ),
        migrations.AddIndex(
            model_name="custodyevent",
            index=models.Index(
                fields=["case_id", "kind", "item_id", "occurred_at"], name="custody_item_history"
            ),
        ),
        migrations.AddConstraint(
            model_name="custodyevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "action__in",
                        [
                            "observed",
                            "verified",
                            "checked",
                            "placed",
                            "moved",
                            "handed",
                            "sent",
                            "returned",
                            "corrected",
                        ],
                    )
                ),
                name="custody_action",
            ),
        ),
        migrations.AddConstraint(
            model_name="custodyevent",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("previous", None), models.Q(("action", "observed"), _negated=True)
                ),
                fields=("case_id", "kind", "item_id"),
                name="custody_one_root",
            ),
        ),
        migrations.AddConstraint(
            model_name="custodyevent",
            constraint=models.UniqueConstraint(
                condition=models.Q(
                    ("previous__isnull", False), models.Q(("action", "observed"), _negated=True)
                ),
                fields=("previous",),
                name="custody_one_successor",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
