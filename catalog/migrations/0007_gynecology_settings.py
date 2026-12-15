"""Keep laboratory choices and personal release decisions with their attributed history."""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models


RULES = r"""
-- Check direct group membership. Only the keeper check includes administrators.
CREATE FUNCTION catalog_gynecology_member(person bigint, roles text[]) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM accounts_user u JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.is_active AND u.client_id IS NULL AND g.name = ANY(roles)
        FOR KEY SHARE OF u, m, g
    )
$$ LANGUAGE sql;

CREATE FUNCTION catalog_gynecology_step() RETURNS trigger AS $$
BEGIN
    IF normalize(NEW.wording, NFKC) !~ '\S'
        OR (TG_OP = 'INSERT' AND (NEW.revision <> 1 OR NOT NEW.is_active))
        OR (TG_OP = 'UPDATE' AND (
            NEW.kind <> OLD.kind OR NEW.revision <> OLD.revision + 1
            OR (to_jsonb(NEW) - 'revision') = (to_jsonb(OLD) - 'revision')
        )) THEN
        RAISE EXCEPTION 'Keep the list fixed and number each change to a named choice in order.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_gynecology_frozen() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM catalog_gynecologychoicerevision
        WHERE choice_id = NEW.id AND sequence = NEW.revision) THEN
        RAISE EXCEPTION 'Save a gynecologic choice revision with each change.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_gynecology_revision() RETURNS trigger AS $$
DECLARE
    parent catalog_gynecologychoice;
    audit core_auditevent;
    prior jsonb := '{}';
    prior_time timestamptz;
BEGIN
    SELECT * INTO parent FROM catalog_gynecologychoice WHERE id = NEW.choice_id FOR UPDATE;
    SELECT * INTO audit FROM core_auditevent WHERE id = NEW.audit_event_id;
    IF NEW.sequence > 1 THEN
        SELECT e.after, r.created_at INTO prior, prior_time
        FROM catalog_gynecologychoicerevision r JOIN core_auditevent e ON e.id = r.audit_event_id
        WHERE r.choice_id = NEW.choice_id AND r.sequence = NEW.sequence - 1;
    END IF;
    IF parent.id IS NULL OR prior IS NULL OR audit.id IS NULL
        OR (parent.revision, parent.kind, parent.code, parent.wording, parent.position,
            parent.is_active, parent.is_negative, parent.allow_release)
            IS DISTINCT FROM
            (NEW.sequence, NEW.kind, NEW.code, NEW.wording, NEW.position,
                NEW.is_active, NEW.is_negative, NEW.allow_release)
        OR NOT catalog_gynecology_member(NEW.created_by_id, ARRAY['admin', 'supervisor'])
        OR audit.object_type <> 'catalog.gynecologychoice' OR audit.object_id <> parent.id::text
        OR audit.action <> (CASE WHEN NEW.sequence = 1 THEN 'gynecologychoice.created'
                                ELSE 'gynecologychoice.updated' END)
        OR audit.actor_id <> NEW.created_by_id OR audit.occurred_at <> NEW.created_at
        OR NEW.created_at < prior_time OR NEW.created_at > statement_timestamp()
        OR NEW.created_at < transaction_timestamp()
        OR audit.reason <> NEW.reason OR (NEW.sequence > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
        OR audit.before::text <> prior::text OR audit.after::text <> to_jsonb(parent)::text
    THEN
        RAISE EXCEPTION 'The choice, revision and attributed history must agree.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER catalog_gynecology_choice_identity BEFORE UPDATE OF id, code ON catalog_gynecologychoice
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('gynecologic choice');
CREATE TRIGGER catalog_gynecology_choice_kept BEFORE DELETE ON catalog_gynecologychoice
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('gynecologic choice');
CREATE TRIGGER catalog_gynecology_step BEFORE INSERT OR UPDATE ON catalog_gynecologychoice
    FOR EACH ROW EXECUTE FUNCTION catalog_gynecology_step();
CREATE CONSTRAINT TRIGGER catalog_gynecology_frozen AFTER INSERT OR UPDATE ON catalog_gynecologychoice
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION catalog_gynecology_frozen();
CREATE TRIGGER catalog_gynecology_revision BEFORE INSERT ON catalog_gynecologychoicerevision
    FOR EACH ROW EXECUTE FUNCTION catalog_gynecology_revision();
CREATE TRIGGER catalog_gynecology_revision_kept BEFORE UPDATE OR DELETE ON catalog_gynecologychoicerevision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Preserve the selection through position and permission edits only. The caller checks
-- release permission on both the selected revision and the returned revision.
CREATE FUNCTION catalog_gynecology_effective(revision_id bigint) RETURNS bigint AS $$
    SELECT head.id
    FROM catalog_gynecologychoicerevision original
    JOIN catalog_gynecologychoice c ON c.id = original.choice_id
    JOIN catalog_gynecologychoicerevision head
        ON head.choice_id = c.id AND head.sequence = c.revision
    WHERE original.id = revision_id AND c.is_active AND original.is_active
        AND NOT EXISTS (
            SELECT FROM catalog_gynecologychoicerevision r
            WHERE r.choice_id = c.id AND r.sequence > original.sequence
                AND (NOT r.is_active OR r.wording <> original.wording
                    OR r.is_negative <> original.is_negative)
        )
$$ LANGUAGE sql STABLE STRICT;

CREATE FUNCTION catalog_gynecology_decision() RETURNS trigger AS $$
DECLARE
    previous catalog_gynecologyauthority;
    prior jsonb := '{}';
    audit core_auditevent;
BEGIN
    -- The person is the stable row even when there is no previous decision. Writers
    -- serialize here and wait for releases holding the same person FOR SHARE.
    PERFORM FROM accounts_user WHERE id = NEW.user_id FOR NO KEY UPDATE;
    IF NOT FOUND OR NOT catalog_gynecology_member(NEW.created_by_id, ARRAY['admin', 'supervisor'])
        OR (NEW.granted AND NOT catalog_gynecology_member(NEW.user_id, ARRAY['cytotechnologist']))
    THEN
        RAISE EXCEPTION 'Only a catalog keeper can grant an active cytotechnologist release authority.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO previous FROM catalog_gynecologyauthority
        WHERE user_id = NEW.user_id ORDER BY sequence DESC LIMIT 1;
    IF FOUND THEN
        SELECT e.after INTO prior FROM core_auditevent e WHERE e.id = previous.audit_event_id;
    END IF;
    SELECT * INTO audit FROM core_auditevent WHERE id = NEW.audit_event_id;
    IF NEW.previous_id IS DISTINCT FROM previous.id
        OR NEW.sequence <> coalesce(previous.sequence, 0) + 1
        OR NEW.granted = coalesce(previous.granted, false)
        OR NEW.created_at < previous.created_at OR NEW.created_at > statement_timestamp()
        OR NEW.created_at < transaction_timestamp()
        OR audit.id IS NULL OR audit.actor_id <> NEW.created_by_id OR audit.occurred_at <> NEW.created_at
        OR audit.object_type <> 'catalog.gynecologyauthority' OR audit.object_id <> NEW.id::text
        OR audit.action <> (CASE WHEN NEW.granted THEN 'gynecologyauthority.granted'
                                ELSE 'gynecologyauthority.withdrawn' END)
        OR audit.reason <> NEW.reason OR normalize(NEW.reason, NFKC) !~ '\S'
        OR audit.before::text IS DISTINCT FROM prior::text
        OR audit.after::text <> jsonb_build_object(
            'user_id', NEW.user_id, 'sequence', NEW.sequence,
            'previous_id', NEW.previous_id, 'granted', NEW.granted
        )::text
    THEN
        RAISE EXCEPTION 'The personal decision, previous decision and attributed history must agree.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_gynecology_decision BEFORE INSERT ON catalog_gynecologyauthority
    FOR EACH ROW EXECUTE FUNCTION catalog_gynecology_decision();
CREATE TRIGGER catalog_gynecology_decision_kept BEFORE UPDATE OR DELETE ON catalog_gynecologyauthority
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

DROP = """
DROP TRIGGER catalog_gynecology_decision_kept ON catalog_gynecologyauthority;
DROP TRIGGER catalog_gynecology_decision ON catalog_gynecologyauthority;
DROP FUNCTION catalog_gynecology_decision();
DROP FUNCTION catalog_gynecology_effective(bigint);
DROP TRIGGER catalog_gynecology_revision_kept ON catalog_gynecologychoicerevision;
DROP TRIGGER catalog_gynecology_revision ON catalog_gynecologychoicerevision;
DROP TRIGGER catalog_gynecology_frozen ON catalog_gynecologychoice;
DROP TRIGGER catalog_gynecology_step ON catalog_gynecologychoice;
DROP TRIGGER catalog_gynecology_choice_kept ON catalog_gynecologychoice;
DROP TRIGGER catalog_gynecology_choice_identity ON catalog_gynecologychoice;
DROP FUNCTION catalog_gynecology_revision();
DROP FUNCTION catalog_gynecology_frozen();
DROP FUNCTION catalog_gynecology_step();
DROP FUNCTION catalog_gynecology_member(bigint, text[]);
"""

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying catalog.0007 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE catalog_gynecologychoice, catalog_gynecologychoicerevision,
        catalog_gynecologyauthority IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM catalog_gynecologychoice)
        OR EXISTS (SELECT FROM catalog_gynecologychoicerevision)
        OR EXISTS (SELECT FROM catalog_gynecologyauthority)
        OR EXISTS (SELECT FROM core_auditevent WHERE starts_with(object_type, 'catalog.gynecology'))
    THEN
        RAISE EXCEPTION 'Refusing to unapply catalog.0007 while gynecologic settings history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0006_marker_catalog"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GynecologyChoice",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("adequacy", "Adequacy"), ("interpretation", "Interpretation")],
                        max_length=14,
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved.",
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
                    "wording",
                    models.CharField(
                        help_text="Clients can see this wording on reports. Leave out patient details.",
                        max_length=240,
                    ),
                ),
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
                ("is_negative", models.BooleanField(default=False, verbose_name="Negative")),
                (
                    "allow_release",
                    models.BooleanField(
                        default=False, verbose_name="Allow cytotechnologist release"
                    ),
                ),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["kind", "position", "wording", "pk"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("kind", "code"),
                        name="gynecology_choice_code",
                        violation_error_message="This list already contains that code.",
                    ),
                    models.UniqueConstraint(
                        models.F("kind"),
                        django.db.models.functions.text.Lower("wording"),
                        condition=models.Q(("is_active", True)),
                        name="gynecology_choice_active_wording",
                        violation_error_message="An active choice in this list already has that wording.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                        name="gynecology_choice_code_format",
                        violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ["adequacy", "interpretation"])),
                        name="gynecology_choice_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("position__lte", 999)),
                        name="gynecology_choice_position",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind", "interpretation"), ("is_negative", False), _connector="OR"
                        ),
                        name="gynecology_choice_negative",
                        violation_error_message="Only an interpretation can be marked negative.",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("is_negative", True), ("allow_release", False), _connector="OR"
                        ),
                        name="gynecology_choice_release",
                        violation_error_message="Only a negative interpretation can allow release.",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="GynecologyAuthority",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("created_at", models.DateTimeField()),
                ("granted", models.BooleanField()),
                ("reason", models.TextField()),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "previous",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="successor",
                        to="catalog.gynecologyauthority",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["user_id", "-sequence"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user", "sequence"), name="gynecology_authority_once"
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="GynecologyChoiceRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[("adequacy", "Adequacy"), ("interpretation", "Interpretation")],
                        max_length=14,
                    ),
                ),
                (
                    "code",
                    models.CharField(
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved.",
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
                    "wording",
                    models.CharField(
                        help_text="Clients can see this wording on reports. Leave out patient details.",
                        max_length=240,
                    ),
                ),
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
                ("is_negative", models.BooleanField(default=False, verbose_name="Negative")),
                (
                    "allow_release",
                    models.BooleanField(
                        default=False, verbose_name="Allow cytotechnologist release"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("created_at", models.DateTimeField()),
                ("reason", models.TextField(blank=True)),
                (
                    "audit_event",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="core.auditevent",
                    ),
                ),
                (
                    "choice",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="revisions",
                        to="catalog.gynecologychoice",
                    ),
                ),
                (
                    "created_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["choice_id", "-sequence"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("choice", "sequence"), name="gynecology_choice_revision_once"
                    )
                ],
            },
        ),
        migrations.RunSQL(RULES, DROP),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
