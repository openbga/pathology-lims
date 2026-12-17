import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER referrals_laboratory_kept BEFORE DELETE ON referrals_laboratory
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_laboratory_revision_kept BEFORE UPDATE OR DELETE ON referrals_laboratoryrevision
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE FUNCTION referrals_laboratory_step() RETURNS trigger AS $$
DECLARE
    place custody_location;
BEGIN
    PERFORM cases_require_read_committed();
    IF (TG_OP = 'INSERT' AND NEW.revision <> 1)
        OR (TG_OP = 'UPDATE' AND (
            (NEW.id, NEW.code, NEW.location_id) <> (OLD.id, OLD.code, OLD.location_id)
            OR NEW.revision <> OLD.revision + 1
            OR (NEW.name, NEW.address, NEW.location_revision_id, NEW.is_active)
                = (OLD.name, OLD.address, OLD.location_revision_id, OLD.is_active)))
        OR normalize(NEW.name, NFKC) !~ '\S' OR normalize(NEW.address, NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Keep the laboratory code and location and number each change in order.'
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT * INTO place FROM custody_location WHERE id = NEW.location_id FOR SHARE;
    IF place.is_active AND place.kind = 'external' THEN
        IF EXISTS (SELECT FROM custody_locationrevision
                   WHERE id = NEW.location_revision_id AND location_id = place.id
                     AND revision = place.revision AND kind = 'external' AND is_active) THEN
            RETURN NEW;
        END IF;
    ELSIF TG_OP = 'UPDATE' AND OLD.is_active AND NOT NEW.is_active
        AND (NEW.name, NEW.address, NEW.location_revision_id)
            = (OLD.name, OLD.address, OLD.location_revision_id) THEN
        -- Retirement alone can keep the last reviewed outside place after it went out of use.
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Review the current active outside location.'
        USING ERRCODE = 'check_violation';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_laboratory_step BEFORE INSERT OR UPDATE ON referrals_laboratory
FOR EACH ROW EXECUTE FUNCTION referrals_laboratory_step();

-- Check every transition, including several changes saved in a single transaction.
CREATE FUNCTION referrals_laboratory_frozen() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM referrals_laboratoryrevision
                   WHERE laboratory_id = NEW.id AND revision = NEW.revision) THEN
        RAISE EXCEPTION 'Save the attributed laboratory revision with each change.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_laboratory_frozen AFTER INSERT OR UPDATE ON referrals_laboratory
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_laboratory_frozen();

CREATE FUNCTION referrals_laboratory_agrees() RETURNS trigger AS $$
DECLARE
    lab referrals_laboratory;
    audit core_auditevent;
    previous jsonb := '{}'::jsonb;
BEGIN
    -- The service writes the current row and its event in the same transaction.
    SELECT l.* INTO lab FROM referrals_laboratory l
        JOIN core_auditevent a ON a.id = NEW.audit_event_id AND a.xmin = l.xmin
        WHERE l.id = NEW.laboratory_id FOR UPDATE OF l;
    SELECT * INTO audit FROM core_auditevent WHERE id = NEW.audit_event_id;
    IF NEW.revision > 1 THEN
        SELECT a.after INTO previous FROM referrals_laboratoryrevision r
            JOIN core_auditevent a ON a.id = r.audit_event_id
            WHERE r.laboratory_id = NEW.laboratory_id AND r.revision = NEW.revision - 1;
    END IF;
    IF lab.id IS NULL OR previous IS NULL
        OR (lab.revision, lab.code, lab.name, lab.address, lab.location_revision_id, lab.is_active)
            <> (NEW.revision, NEW.code, NEW.name, NEW.address, NEW.location_revision_id, NEW.is_active)
        OR NOT EXISTS (
            SELECT FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
            JOIN auth_group g ON g.id = m.group_id
            WHERE u.id = NEW.actor_id AND u.client_id IS NULL AND u.is_active
              AND g.name IN ('supervisor', 'admin')
        )
        OR audit.object_type <> 'referrals.laboratory' OR audit.object_id <> lab.id::text
        OR audit.action <> (CASE WHEN NEW.revision = 1 THEN 'referrals.laboratory_created'
                                ELSE 'referrals.laboratory_updated' END)
        OR audit.actor_id <> NEW.actor_id OR audit.occurred_at <> NEW.recorded_at
        OR audit.reason <> NEW.reason OR (NEW.revision > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
        OR audit.before IS DISTINCT FROM previous
        OR audit.after IS DISTINCT FROM jsonb_build_object(
            'id', lab.id, 'code', lab.code, 'name', lab.name, 'address', lab.address,
            'location', lab.location_id, 'location_revision', lab.location_revision_id,
            'is_active', lab.is_active, 'revision', lab.revision
        ) THEN
        RAISE EXCEPTION 'The laboratory, revision, reason and attributed history must agree.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_laboratory_agrees BEFORE INSERT ON referrals_laboratoryrevision
FOR EACH ROW EXECUTE FUNCTION referrals_laboratory_agrees();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE referrals_laboratory, referrals_laboratoryrevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM referrals_laboratory)
        OR EXISTS (SELECT FROM referrals_laboratoryrevision)
        OR EXISTS (SELECT FROM core_auditevent
                   WHERE object_type IN ('referrals.laboratory', 'referrals.laboratoryrevision')) THEN
        RAISE EXCEPTION 'Referral laboratory history must be retained.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER referrals_laboratory_agrees ON referrals_laboratoryrevision;
DROP FUNCTION referrals_laboratory_agrees();
DROP TRIGGER referrals_laboratory_frozen ON referrals_laboratory;
DROP FUNCTION referrals_laboratory_frozen();
DROP TRIGGER referrals_laboratory_step ON referrals_laboratory;
DROP FUNCTION referrals_laboratory_step();
DROP TRIGGER referrals_laboratory_revision_kept ON referrals_laboratoryrevision;
DROP TRIGGER referrals_laboratory_kept ON referrals_laboratory;
"""


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("attachments", "0002_database_rules"),
        ("core", "0014_lab_call_log_placement"),
        ("custody", "0001_initial"),
        ("further_work", "0003_panel_orders"),
        ("stain_runs", "0004_material_guards"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Laboratory",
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
                            "unique": "Another referral laboratory already uses this code."
                        },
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
                ("name", models.CharField(max_length=160)),
                (
                    "address",
                    models.CharField(
                        help_text="Include the state, province or region where applicable, and the country.",
                        max_length=1000,
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1, editable=False)),
                (
                    "location",
                    models.OneToOneField(
                        error_messages={
                            "unique": "This location already has a referral laboratory."
                        },
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="referral_laboratory",
                        to="custody.location",
                    ),
                ),
                (
                    "location_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.locationrevision",
                    ),
                ),
            ],
            options={
                "ordering": ("name", "code"),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="LaboratoryRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("revision", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=160)),
                ("address", models.CharField(max_length=1000)),
                ("is_active", models.BooleanField()),
                ("recorded_at", models.DateTimeField()),
                ("reason", models.CharField(blank=True, max_length=1000)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "laboratory",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="referrals.laboratory",
                    ),
                ),
                (
                    "location_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="custody.locationrevision",
                    ),
                ),
            ],
            options={
                "ordering": ("laboratory_id", "-revision"),
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="laboratory",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("address__regex", "\\S"),
                    ("code__regex", "^[A-Z0-9][A-Z0-9_-]*$"),
                    ("name__regex", "\\S"),
                ),
                name="referrals_laboratory_values",
            ),
        ),
        migrations.AddConstraint(
            model_name="laboratoryrevision",
            constraint=models.UniqueConstraint(
                fields=("laboratory", "revision"), name="referrals_one_laboratory_revision"
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
