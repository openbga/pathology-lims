"""Version laboratory marker wording, panels and optional stain details."""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

# Keep the v1 functions from 0005 intact. A reversal can reconnect their original triggers
# without rewriting a revision. Old writers can omit the new columns during the upgrade.
STAIN_RULES = """
CREATE FUNCTION catalog_stain_content(s catalog_stain) RETURNS jsonb AS $$
    SELECT CASE WHEN (s.clone, s.supplier, s.protocol_note) = ('', '', '')
        THEN catalog_stain_content(s.id, s.code, s.name, s.kind, s.needs_control, s.note)
        ELSE jsonb_build_object(
            'format', 'pl.stain-revision/2',
            'stain', jsonb_build_object(
                'id', s.id, 'code', s.code, 'name', s.name, 'kind', s.kind,
                'needs_control', s.needs_control, 'note', s.note,
                'clone', s.clone, 'supplier', s.supplier, 'protocol_note', s.protocol_note
            )
        )
    END
$$ LANGUAGE sql IMMUTABLE;

-- Canonical UTF-8 bytes match catalog.revisions.canonical, including non-ASCII text.
CREATE FUNCTION catalog_stain_checksum(s catalog_stain) RETURNS text AS $$
    SELECT CASE WHEN (s.clone, s.supplier, s.protocol_note) = ('', '', '')
        THEN catalog_stain_checksum(s.id, s.code, s.name, s.kind, s.needs_control, s.note)
        ELSE encode(sha256(convert_to(format(
            '{"format":"pl.stain-revision/2","stain":{"clone":%s,"code":%s,"id":%s,"kind":%s,'
            '"name":%s,"needs_control":%s,"note":%s,"protocol_note":%s,"supplier":%s}}',
            to_json(s.clone), to_json(s.code), s.id, to_json(s.kind), to_json(s.name),
            to_json(s.needs_control), to_json(s.note), to_json(s.protocol_note), to_json(s.supplier)
        ), 'UTF8')), 'hex')
    END
$$ LANGUAGE sql IMMUTABLE;

CREATE FUNCTION catalog_number_retirement() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.is_active AND NOT NEW.is_active THEN
        NEW.retirements := OLD.retirements + 1;
    ELSIF (TG_OP = 'INSERT' AND NEW.retirements <> 0)
        OR (TG_OP = 'UPDATE' AND NEW.retirements <> OLD.retirements) THEN
        RAISE EXCEPTION 'Only retiring a stain changes its retirement count.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_number_retirement BEFORE INSERT OR UPDATE ON catalog_stain
    FOR EACH ROW EXECUTE FUNCTION catalog_number_retirement();

CREATE FUNCTION catalog_check_stain_revision() RETURNS trigger AS $$
DECLARE
    s catalog_stain;
    last_sequence integer;
BEGIN
    SELECT * INTO s FROM catalog_stain WHERE id = NEW.stain_id FOR UPDATE;
    -- JSONB equality alone accepts a decimal spelling of the integer id.
    IF NOT FOUND OR NEW.data::text IS DISTINCT FROM catalog_stain_content(s)::text THEN
        RAISE EXCEPTION 'A stain revision holds exactly what its own stain is when written.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.data_sha256 IS DISTINCT FROM catalog_stain_checksum(s) THEN
        RAISE EXCEPTION 'A stain revision''s checksum is the SHA-256 of its content.'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT COALESCE(MAX(sequence), 0) INTO last_sequence
        FROM catalog_stainrevision WHERE stain_id = NEW.stain_id;
    IF NEW.sequence <> last_sequence + 1 THEN
        RAISE EXCEPTION 'A stain revision takes the next number of its stain''s revisions.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER catalog_stainrevision_belongs ON catalog_stainrevision;
CREATE TRIGGER catalog_stainrevision_belongs BEFORE INSERT ON catalog_stainrevision
    FOR EACH ROW EXECUTE FUNCTION catalog_check_stain_revision();

CREATE FUNCTION catalog_check_latest_stain() RETURNS trigger AS $$
DECLARE
    s catalog_stain;
    newest catalog_stainrevision;
BEGIN
    SELECT * INTO s FROM catalog_stain WHERE id = NEW.id;
    SELECT * INTO newest FROM catalog_stainrevision
        WHERE stain_id = NEW.id ORDER BY sequence DESC LIMIT 1;
    IF newest.data::text IS DISTINCT FROM catalog_stain_content(s)::text
        OR newest.data_sha256 IS DISTINCT FROM catalog_stain_checksum(s) THEN
        RAISE EXCEPTION 'A change of what a stain is must be saved with its next revision.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER catalog_stain_is_frozen ON catalog_stain;
CREATE CONSTRAINT TRIGGER catalog_stain_is_frozen AFTER UPDATE ON catalog_stain
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.name, OLD.kind, OLD.needs_control, OLD.note, OLD.clone, OLD.supplier, OLD.protocol_note)
        IS DISTINCT FROM
        (NEW.name, NEW.kind, NEW.needs_control, NEW.note, NEW.clone, NEW.supplier, NEW.protocol_note))
    EXECUTE FUNCTION catalog_check_latest_stain();
CREATE CONSTRAINT TRIGGER catalog_new_marker_is_frozen AFTER INSERT ON catalog_stain
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((NEW.clone, NEW.supplier, NEW.protocol_note) <> ('', '', ''))
    EXECUTE FUNCTION catalog_check_latest_stain();
"""

RESTORE_STAINS = """
DROP TRIGGER catalog_new_marker_is_frozen ON catalog_stain;
DROP TRIGGER catalog_stain_is_frozen ON catalog_stain;
DROP FUNCTION catalog_check_latest_stain();
CREATE CONSTRAINT TRIGGER catalog_stain_is_frozen
    AFTER UPDATE OF name, kind, needs_control, note ON catalog_stain
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (OLD.name IS DISTINCT FROM NEW.name OR OLD.kind IS DISTINCT FROM NEW.kind
        OR OLD.needs_control IS DISTINCT FROM NEW.needs_control OR OLD.note IS DISTINCT FROM NEW.note)
    EXECUTE FUNCTION catalog_stain_is_frozen();
DROP TRIGGER catalog_stainrevision_belongs ON catalog_stainrevision;
DROP FUNCTION catalog_check_stain_revision();
CREATE TRIGGER catalog_stainrevision_belongs BEFORE INSERT ON catalog_stainrevision
    FOR EACH ROW EXECUTE FUNCTION catalog_stain_revision_belongs();
DROP TRIGGER catalog_number_retirement ON catalog_stain;
DROP FUNCTION catalog_number_retirement();
DROP FUNCTION catalog_stain_checksum(catalog_stain);
DROP FUNCTION catalog_stain_content(catalog_stain);
"""

# Every edit, including a roster-only edit, must have one matching immutable revision and
# audit event. Check each parent transition, even if several are saved in one transaction.
MARKER_RULES = r"""
CREATE FUNCTION catalog_marker_step() RETURNS trigger AS $$
BEGIN
    IF (TG_OP = 'INSERT' AND (NEW.revision <> 1 OR NOT NEW.is_active))
        OR (TG_OP = 'UPDATE' AND NEW.revision <> OLD.revision + 1)
        OR normalize(NEW.name, NFKC) !~ '\S' THEN
        RAISE EXCEPTION 'Number each change to a named marker result or panel in order.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_marker_is_frozen() RETURNS trigger AS $$
BEGIN
    IF TG_TABLE_NAME = 'catalog_markerchoice' THEN
        PERFORM 1 FROM catalog_markerchoicerevision
            WHERE choice_id = NEW.id AND sequence = NEW.revision;
    ELSE
        PERFORM 1 FROM catalog_markerpanelrevision
            WHERE panel_id = NEW.id AND sequence = NEW.revision;
    END IF;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Save the attributed marker revision with each change.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION catalog_marker_agrees() RETURNS trigger AS $$
DECLARE
    kind text;
    parent jsonb;
    previous jsonb;
    expected jsonb;
    audit core_auditevent;
BEGIN
    SELECT * INTO audit FROM core_auditevent WHERE id = NEW.audit_event_id;
    IF TG_TABLE_NAME = 'catalog_markerchoicerevision' THEN
        kind := 'markerchoice';
        SELECT to_jsonb(c) INTO parent FROM catalog_markerchoice c
            WHERE id = NEW.choice_id AND position = NEW.position FOR UPDATE;
        SELECT a.after INTO previous FROM catalog_markerchoicerevision r
            JOIN core_auditevent a ON a.id = r.audit_event_id
            WHERE r.choice_id = NEW.choice_id AND r.sequence = NEW.sequence - 1;
        expected := parent;
    ELSE
        kind := 'markerpanel';
        SELECT to_jsonb(p) INTO parent FROM catalog_markerpanel p
            WHERE id = NEW.panel_id FOR UPDATE;
        SELECT a.after INTO previous FROM catalog_markerpanelrevision r
            JOIN core_auditevent a ON a.id = r.audit_event_id
            WHERE r.panel_id = NEW.panel_id AND r.sequence = NEW.sequence - 1;
        IF jsonb_typeof(audit.after->'members') IS DISTINCT FROM 'array'
            OR jsonb_array_length(audit.after->'members') <> NEW.member_count THEN
            RAISE EXCEPTION 'Record the entire marker roster in the panel history.'
                USING ERRCODE = 'check_violation';
        END IF;
        expected := parent || jsonb_build_object('members', audit.after->'members');
    END IF;
    IF NEW.sequence = 1 THEN
        previous := '{}'::jsonb;
    END IF;
    IF parent IS NULL OR previous IS NULL OR audit.id IS NULL
        OR NOT (parent @> jsonb_build_object(
            'revision', NEW.sequence, 'code', NEW.code, 'name', NEW.name, 'is_active', NEW.is_active
        ))
        OR audit.object_type <> 'catalog.' || kind OR audit.object_id <> parent->>'id'
        OR audit.action <> kind || (CASE WHEN NEW.sequence = 1 THEN '.created' ELSE '.updated' END)
        OR audit.actor_id <> NEW.created_by_id OR audit.occurred_at <> NEW.created_at
        OR audit.reason <> NEW.reason OR (NEW.sequence > 1 AND normalize(NEW.reason, NFKC) !~ '\S')
        OR audit.before IS DISTINCT FROM previous OR audit.after IS DISTINCT FROM expected
        OR (expected - 'revision') = (previous - 'revision') THEN
        RAISE EXCEPTION 'The change, marker revision, reason and attributed history must agree.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- The service has already locked all proposed stains together by id. Check each frozen
-- position on insertion. A retirement can retain the exact previous roster even if stale.
CREATE FUNCTION catalog_marker_position() RETURNS trigger AS $$
DECLARE
    panel catalog_markerpanelrevision;
    audit core_auditevent;
    s catalog_stain;
    latest catalog_stainrevision;
BEGIN
    SELECT * INTO panel FROM catalog_markerpanelrevision WHERE id = NEW.panel_revision_id;
    SELECT * INTO audit FROM core_auditevent WHERE id = panel.audit_event_id;
    IF panel.id IS NULL OR NEW.position NOT BETWEEN 1 AND panel.member_count
        OR (audit.after->'members'->(NEW.position - 1)) IS DISTINCT FROM
            jsonb_build_object('stain_revision_id', NEW.stain_revision_id,
                               'retirements', NEW.retirements) THEN
        RAISE EXCEPTION 'Keep each marker at exactly its recorded position.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF panel.is_active OR audit.after->'members' IS DISTINCT FROM audit.before->'members' THEN
        SELECT st.* INTO s FROM catalog_stain st
            JOIN catalog_stainrevision r ON r.stain_id = st.id
            WHERE r.id = NEW.stain_revision_id FOR SHARE OF st;
        SELECT * INTO latest FROM catalog_stainrevision
            WHERE stain_id = s.id ORDER BY sequence DESC LIMIT 1;
        IF latest.id IS DISTINCT FROM NEW.stain_revision_id
            OR NOT s.is_active OR s.kind NOT IN ('ihc', 'ish')
            OR s.retirements <> NEW.retirements
            OR latest.data::text IS DISTINCT FROM catalog_stain_content(s)::text
            OR latest.data_sha256 IS DISTINCT FROM catalog_stain_checksum(s) THEN
            RAISE EXCEPTION 'Select the current revision of an active marker.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER catalog_marker_position BEFORE INSERT ON catalog_markerpanelmember
    FOR EACH ROW EXECUTE FUNCTION catalog_marker_position();

CREATE FUNCTION catalog_marker_roster_complete() RETURNS trigger AS $$
BEGIN
    -- Positions are unique and bounded by the immutable member count.
    IF NEW.member_count <> (
        SELECT count(DISTINCT r.stain_id) FROM catalog_markerpanelmember m
            JOIN catalog_stainrevision r ON r.id = m.stain_revision_id
            WHERE m.panel_revision_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'A panel contains every selected marker exactly once.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER catalog_marker_roster_complete AFTER INSERT ON catalog_markerpanelrevision
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION catalog_marker_roster_complete();
CREATE TRIGGER catalog_marker_member_kept BEFORE UPDATE OR DELETE ON catalog_markerpanelmember
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""

TABLES = (("catalog_markerchoice", "marker result"), ("catalog_markerpanel", "marker panel"))
MARKER_RULES += "".join(
    f"""
CREATE TRIGGER {table}_identity BEFORE UPDATE OF id, code ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_identity_is_fixed('{noun}');
CREATE TRIGGER {table}_kept BEFORE DELETE ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_record_is_kept('{noun}');
CREATE TRIGGER {table}_step BEFORE INSERT OR UPDATE ON {table}
    FOR EACH ROW EXECUTE FUNCTION catalog_marker_step();
CREATE CONSTRAINT TRIGGER {table}_frozen AFTER INSERT OR UPDATE ON {table}
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION catalog_marker_is_frozen();
CREATE TRIGGER {table}_agrees BEFORE INSERT ON {table}revision
    FOR EACH ROW EXECUTE FUNCTION catalog_marker_agrees();
CREATE TRIGGER {table}_history BEFORE UPDATE OR DELETE ON {table}revision
    FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
"""
    for table, noun in TABLES
)
DROP_MARKER_RULES = (
    "".join(
        f"""
DROP TRIGGER {table}_history ON {table}revision;
DROP TRIGGER {table}_agrees ON {table}revision;
DROP TRIGGER {table}_frozen ON {table};
DROP TRIGGER {table}_step ON {table};
DROP TRIGGER {table}_kept ON {table};
DROP TRIGGER {table}_identity ON {table};
"""
        for table, _ in TABLES
    )
    + """
DROP TRIGGER catalog_marker_member_kept ON catalog_markerpanelmember;
DROP TRIGGER catalog_marker_roster_complete ON catalog_markerpanelrevision;
DROP FUNCTION catalog_marker_roster_complete();
DROP TRIGGER catalog_marker_position ON catalog_markerpanelmember;
DROP FUNCTION catalog_marker_position();
DROP FUNCTION catalog_marker_agrees();
DROP FUNCTION catalog_marker_is_frozen();
DROP FUNCTION catalog_marker_step();
"""
)

REVERSE_GUARD = """
DO $$
BEGIN
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying catalog.0006 requires READ COMMITTED.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE catalog_markerchoice, catalog_markerpanel, catalog_stain,
        catalog_markerchoicerevision, catalog_markerpanelrevision, catalog_markerpanelmember,
        catalog_stainrevision IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM catalog_markerchoice)
        OR EXISTS (SELECT FROM catalog_markerchoicerevision)
        OR EXISTS (SELECT FROM catalog_markerpanel)
        OR EXISTS (SELECT FROM catalog_markerpanelrevision)
        OR EXISTS (SELECT FROM catalog_markerpanelmember)
        OR EXISTS (SELECT FROM catalog_stain WHERE (clone, supplier, protocol_note) <> ('', '', ''))
        OR EXISTS (SELECT FROM catalog_stainrevision WHERE data->>'format' = 'pl.stain-revision/2')
        OR EXISTS (SELECT FROM core_auditevent
            WHERE starts_with(object_type, 'catalog.marker')
            OR (object_type = 'catalog.stain' AND (
                before->>'clone' <> '' OR before->>'supplier' <> '' OR before->>'protocol_note' <> ''
                OR after->>'clone' <> '' OR after->>'supplier' <> '' OR after->>'protocol_note' <> ''
            )))
    THEN
        RAISE EXCEPTION 'Refusing to unapply catalog.0006 while marker history exists.'
            USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0005_stain_catalog_rules"),
        ("core", "0010_audit_event_database_clock"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="MarkerChoice",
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
                        error_messages={"unique": "Another marker result already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example DEMO1.",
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
                        help_text="Clients can see this wording on reports. Leave out patient details.",
                        max_length=120,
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
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["position", "name", "pk"],
            },
        ),
        migrations.CreateModel(
            name="MarkerChoiceRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=120)),
                ("is_active", models.BooleanField()),
                ("created_at", models.DateTimeField()),
                ("reason", models.TextField(blank=True)),
                ("position", models.PositiveSmallIntegerField()),
            ],
            options={
                "ordering": ["choice_id", "-sequence"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="MarkerPanel",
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
                        error_messages={"unique": "Another marker panel already uses this code."},
                        help_text="The laboratory's short code. Letters are saved as capitals. It never changes once saved. For example DEMO2.",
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
                        help_text="The name staff see. Leave out patient details.", max_length=120
                    ),
                ),
                ("is_active", models.BooleanField(default=True, verbose_name="Active")),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "ordering": ["name", "pk"],
            },
        ),
        migrations.CreateModel(
            name="MarkerPanelMember",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                ("retirements", models.PositiveIntegerField()),
            ],
            options={
                "ordering": ["position"],
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="MarkerPanelRevision",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("sequence", models.PositiveIntegerField()),
                ("code", models.CharField(max_length=20)),
                ("name", models.CharField(max_length=120)),
                ("is_active", models.BooleanField()),
                ("created_at", models.DateTimeField()),
                ("reason", models.TextField(blank=True)),
                ("member_count", models.PositiveIntegerField()),
            ],
            options={
                "ordering": ["panel_id", "-sequence"],
                "default_permissions": (),
            },
        ),
        migrations.AddField(
            model_name="stain",
            name="clone",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                help_text="Optional for IHC and ISH. Leave out patient details.",
                max_length=120,
            ),
        ),
        migrations.AddField(
            model_name="stain",
            name="protocol_note",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                help_text="Optional staff note for IHC and ISH. Leave out patient details.",
                max_length=2000,
            ),
        ),
        migrations.AddField(
            model_name="stain",
            name="retirements",
            field=models.PositiveIntegerField(db_default=0, default=0, editable=False),
        ),
        migrations.AddField(
            model_name="stain",
            name="supplier",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                help_text="Optional for IHC and ISH. Leave out patient details.",
                max_length=120,
            ),
        ),
        migrations.AddConstraint(
            model_name="stain",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("kind__in", ("ihc", "ish")),
                    models.Q(("clone", ""), ("protocol_note", ""), ("supplier", "")),
                    _connector="OR",
                ),
                name="stain_marker_details",
                violation_error_message="Clear the clone, supplier and protocol note before choosing a kind other than IHC or ISH.",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerchoice",
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower("name"),
                condition=models.Q(("is_active", True)),
                name="markerchoice_active_name",
                violation_error_message="Another active marker result already has this name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerchoice",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                name="markerchoice_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerchoice",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="markerchoice_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerchoice",
            constraint=models.CheckConstraint(
                condition=models.Q(("position__lte", 999)), name="markerchoice_position"
            ),
        ),
        migrations.AddField(
            model_name="markerchoicerevision",
            name="audit_event",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.auditevent"
            ),
        ),
        migrations.AddField(
            model_name="markerchoicerevision",
            name="choice",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="revisions",
                to="catalog.markerchoice",
            ),
        ),
        migrations.AddField(
            model_name="markerchoicerevision",
            name="created_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanel",
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower("name"),
                condition=models.Q(("is_active", True)),
                name="markerpanel_active_name",
                violation_error_message="Another active marker panel already has this name.",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanel",
            constraint=models.CheckConstraint(
                condition=models.Q(("code__regex", "^[A-Z0-9][A-Z0-9_-]*$")),
                name="markerpanel_code_format",
                violation_error_message="Use capital letters, digits, hyphens and underscores in the code.",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanel",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="markerpanel_name"
            ),
        ),
        migrations.AddField(
            model_name="markerpanelmember",
            name="stain_revision",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="catalog.stainrevision",
            ),
        ),
        migrations.AddField(
            model_name="markerpanelrevision",
            name="audit_event",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="core.auditevent"
            ),
        ),
        migrations.AddField(
            model_name="markerpanelrevision",
            name="created_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="markerpanelrevision",
            name="panel",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="revisions",
                to="catalog.markerpanel",
            ),
        ),
        migrations.AddField(
            model_name="markerpanelmember",
            name="panel_revision",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="members",
                to="catalog.markerpanelrevision",
            ),
        ),
        migrations.AddConstraint(
            model_name="markerchoicerevision",
            constraint=models.UniqueConstraint(
                fields=("choice", "sequence"), name="markerchoice_revision_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanelrevision",
            constraint=models.UniqueConstraint(
                fields=("panel", "sequence"), name="markerpanel_revision_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanelrevision",
            constraint=models.CheckConstraint(
                condition=models.Q(("member_count__gte", 1)), name="markerpanel_not_empty"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanelmember",
            constraint=models.UniqueConstraint(
                fields=("panel_revision", "position"), name="markerpanel_member_position"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanelmember",
            constraint=models.UniqueConstraint(
                fields=("panel_revision", "stain_revision"), name="markerpanel_member_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="markerpanelmember",
            constraint=models.CheckConstraint(
                condition=models.Q(("position__gte", 1)), name="markerpanel_position"
            ),
        ),
        migrations.RunSQL(STAIN_RULES, RESTORE_STAINS),
        migrations.RunSQL(MARKER_RULES, DROP_MARKER_RULES),
        migrations.RunSQL(migrations.RunSQL.noop, REVERSE_GUARD),
    ]
