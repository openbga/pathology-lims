import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

RULES = r"""
CREATE TRIGGER referrals_source_kept BEFORE UPDATE OR DELETE ON referrals_source
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_sourcelocation_kept BEFORE UPDATE OR DELETE ON referrals_sourcelocation
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_sourcereview_kept BEFORE UPDATE OR DELETE ON referrals_sourcereview
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();
CREATE TRIGGER referrals_sourcewithdrawal_kept BEFORE UPDATE OR DELETE ON referrals_sourcewithdrawal
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

-- Also used while deciding a cancellation or a void in 0002. A withdrawal retains evidence.
CREATE OR REPLACE FUNCTION referrals_has_source(bigint) RETURNS boolean AS $$
    SELECT EXISTS (SELECT FROM referrals_source WHERE dispatch_id = $1);
$$ LANGUAGE sql STABLE;

CREATE UNIQUE INDEX referrals_source_file_once ON attachments_attachment(owner_id)
    WHERE owner_type = 'referrals.source';

-- Checking the stored file is independent of eligibility for a new issue.
CREATE FUNCTION referrals_source_verified(bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM referrals_source s
        JOIN attachments_attachment a ON a.owner_type = 'referrals.source'
                                     AND a.owner_id = s.id::text
        JOIN attachments_attachmentblob b ON b.attachment_id = a.id
        WHERE s.id = $1 AND a.uploaded_by_id = s.actor_id
          AND a.content_type = 'application/pdf' AND a.extension = 'pdf'
          AND a.size = octet_length(b.data) AND a.sha256 = encode(sha256(b.data), 'hex')
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION referrals_latest_move(bigint) RETURNS bigint AS $$
    SELECT id FROM cases_casecorrection WHERE case_id = $1 AND kind = 'move'
        ORDER BY sequence DESC LIMIT 1;
$$ LANGUAGE sql STABLE;

-- For the release writer under the case lock. A withdrawn latest original does not
-- make an older one current. A return to an earlier patient is a new move too.
CREATE FUNCTION referrals_source_current(bigint) RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM referrals_source s
        JOIN referrals_dispatch d ON d.id = s.dispatch_id
        JOIN cases_case c ON c.id = d.case_id
        WHERE s.id = $1 AND c.cancelled_at IS NULL
          AND NOT EXISTS (SELECT FROM referrals_source later
                          WHERE later.dispatch_id = d.id AND later.sequence > s.sequence)
          AND NOT EXISTS (SELECT FROM referrals_dispatchrevision
                          WHERE dispatch_id = d.id AND action IN ('voided', 'cancelled'))
          AND ((s.patient_id = c.patient_id
                AND s.move_id IS NOT DISTINCT FROM referrals_latest_move(c.id))
               OR EXISTS (SELECT FROM referrals_sourcereview r
                          WHERE r.source_id = s.id AND r.patient_id = c.patient_id
                            AND r.move_id = referrals_latest_move(c.id)))
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION referrals_source_ready(bigint) RETURNS boolean AS $$
    SELECT referrals_source_current($1) AND EXISTS (
        SELECT FROM attachments_attachment a
        WHERE a.owner_type = 'referrals.source' AND a.owner_id = $1::text
          AND a.withdrawn_at IS NULL
    );
$$ LANGUAGE sql STABLE;

-- Only for an explicit correction of an earlier issue. The reason stays private.
-- An edit to dispatch details after withdrawal does not change the recorded decision.
CREATE FUNCTION referrals_source_withdrawn(bigint) RETURNS boolean AS $$
    SELECT referrals_source_current($1) AND EXISTS (
        SELECT FROM referrals_sourcewithdrawal w
        JOIN referrals_source s ON s.id = w.source_id
        JOIN referrals_dispatchrevision r ON r.id = w.dispatch_revision_id
        JOIN referrals_dispatch d ON d.id = s.dispatch_id AND r.dispatch_id = d.id
        JOIN cases_case c ON c.id = d.case_id
        JOIN attachments_attachment a ON a.owner_type = 'referrals.source'
                                     AND a.owner_id = s.id::text
        WHERE w.source_id = $1 AND w.patient_id = c.patient_id
          AND w.move_id IS NOT DISTINCT FROM referrals_latest_move(c.id)
          AND a.withdrawn_at = w.recorded_at AND a.withdrawn_by_id = w.actor_id
    );
$$ LANGUAGE sql STABLE;

-- Accession authority, or a supervisor for withdrawal. Neither role carries the
-- patient permission. Check its direct expiry on the same clock as accounts.roles.
CREATE FUNCTION referrals_source_authority(person bigint, withdrawing boolean)
RETURNS boolean AS $$
    SELECT EXISTS (
        SELECT FROM accounts_user u
        JOIN accounts_user_groups m ON m.user_id = u.id
        JOIN auth_group g ON g.id = m.group_id
        WHERE u.id = person AND u.client_id IS NULL AND u.is_active
          AND (g.name IN ('supervisor', 'admin') OR (NOT withdrawing AND g.name = 'client_services'))
    ) AND EXISTS (
        SELECT FROM auth_permission p JOIN django_content_type t ON t.id = p.content_type_id
        WHERE t.app_label = 'accounts' AND p.codename = 'view_patient_information'
          AND (EXISTS (
              SELECT FROM accounts_user_user_permissions a
              WHERE a.user_id = person AND a.permission_id = p.id AND NOT EXISTS (
                  SELECT FROM accounts_capabilityend e
                  WHERE e.user_id = person AND e.permission_id = p.id
                    AND e.ends_at <= transaction_timestamp()
              )
          ) OR EXISTS (
              SELECT FROM auth_group_permissions a JOIN accounts_user_groups m
                  ON a.group_id = m.group_id
              WHERE m.user_id = person AND a.permission_id = p.id
          ))
    );
$$ LANGUAGE sql STABLE;

-- The same bytes can correct a number or a set of performing locations. Reordering
-- alone changes nothing. Only a supervisor can restore a withdrawn file by re-entry.
CREATE FUNCTION referrals_distinct_original(bigint, text) RETURNS boolean AS $$
    SELECT NOT EXISTS (
        SELECT FROM referrals_source s CROSS JOIN LATERAL (
            SELECT p.id, p.sequence, p.report_number, a.withdrawn_at
            FROM referrals_source p JOIN attachments_attachment a
              ON a.owner_type = 'referrals.source' AND a.owner_id = p.id::text
            WHERE p.dispatch_id = s.dispatch_id AND p.sequence < s.sequence AND a.sha256 = $2
            ORDER BY p.sequence DESC LIMIT 1
        ) old
        WHERE s.id = $1 AND (
            (old.withdrawn_at IS NOT NULL AND NOT referrals_source_authority(s.actor_id, true))
            OR (old.withdrawn_at IS NULL AND old.sequence = s.sequence - 1
                AND old.report_number = s.report_number AND
                ARRAY(SELECT laboratory_revision_id FROM referrals_sourcelocation
                      WHERE source_id = old.id ORDER BY laboratory_revision_id)
                = ARRAY(SELECT laboratory_revision_id FROM referrals_sourcelocation
                        WHERE source_id = s.id ORDER BY laboratory_revision_id))
        )
    );
$$ LANGUAGE sql STABLE;

CREATE FUNCTION referrals_source_step() RETURNS trigger AS $$
DECLARE
    request bigint;
    subject bigint;
    latest referrals_source;
    head referrals_dispatchrevision;
    target reports_reportversion;
    original referrals_source;
    confirming boolean;
BEGIN
    PERFORM cases_require_read_committed();
    SELECT d.id, d.case_id INTO request, subject FROM referrals_dispatch d
        JOIN referrals_dispatchrevision r ON r.dispatch_id = d.id
        WHERE r.id = NEW.dispatch_revision_id;
    PERFORM FROM patients_patient WHERE id = NEW.patient_id AND revision = NEW.patient_revision
        FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Review the current patient.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM cases_case WHERE id = subject AND patient_id = NEW.patient_id
        AND revision = NEW.case_revision AND cancelled_at IS NULL FOR UPDATE;
    IF NOT FOUND OR NEW.move_id IS DISTINCT FROM referrals_latest_move(subject) THEN
        RAISE EXCEPTION 'Review the active case.' USING ERRCODE = 'check_violation';
    END IF;
    PERFORM FROM referrals_dispatch WHERE id = request FOR UPDATE;
    SELECT * INTO head FROM referrals_dispatchrevision WHERE dispatch_id = request
        ORDER BY sequence DESC LIMIT 1;
    SELECT * INTO latest FROM referrals_source WHERE dispatch_id = request
        ORDER BY sequence DESC LIMIT 1;
    SELECT v.* INTO target FROM reports_reportversion v JOIN reports_report r ON r.id = v.report_id
        WHERE r.case_id = subject ORDER BY v.sequence DESC LIMIT 1;
    IF NEW.recorded_at <> statement_timestamp() OR NEW.recorded_at < head.recorded_at
       OR NEW.recorded_at < latest.recorded_at OR NEW.recorded_at < target.signed_at
       OR NEW.target_id IS DISTINCT FROM target.id
       OR NEW.dispatch_revision_id IS DISTINCT FROM head.id
       OR head.action IN ('cancelled', 'voided')
       OR NOT referrals_source_authority(NEW.actor_id, TG_TABLE_NAME = 'referrals_sourcewithdrawal')
    THEN
        RAISE EXCEPTION 'Check the send-out, staff authority and latest signature.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_TABLE_NAME = 'referrals_source' THEN
        confirming := (SELECT patient_id <> NEW.patient_id FROM referrals_dispatchrevision
                       WHERE dispatch_id = request AND sequence = 1)
                      OR (latest.id IS NOT NULL AND latest.move_id IS DISTINCT FROM NEW.move_id);
        IF NEW.dispatch_id <> request OR NEW.sequence <> coalesce(latest.sequence, 0) + 1
           OR NEW.patient_confirmed IS DISTINCT FROM confirming THEN
            RAISE EXCEPTION 'Record each original in order and check any patient change.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        SELECT * INTO original FROM referrals_source
            WHERE id = NEW.source_id AND dispatch_id = request FOR UPDATE;
        PERFORM FROM attachments_attachment WHERE owner_type = 'referrals.source'
            AND owner_id = original.id::text AND withdrawn_at IS NULL FOR UPDATE;
        IF NOT FOUND OR (TG_TABLE_NAME = 'referrals_sourcereview' AND (
            original.id <> latest.id OR original.move_id IS NOT DISTINCT FROM NEW.move_id
            OR NOT referrals_source_verified(original.id)
        )) THEN
            RAISE EXCEPTION 'Review the selected original and the current case.'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_source_step BEFORE INSERT ON referrals_source
FOR EACH ROW EXECUTE FUNCTION referrals_source_step();
CREATE TRIGGER referrals_sourcereview_step BEFORE INSERT ON referrals_sourcereview
FOR EACH ROW EXECUTE FUNCTION referrals_source_step();
CREATE TRIGGER referrals_sourcewithdrawal_step BEFORE INSERT ON referrals_sourcewithdrawal
FOR EACH ROW EXECUTE FUNCTION referrals_source_step();

-- The service holds all laboratory and custody rows in key order before the case.
-- A direct writer must not wait for those locks in reverse order.
CREATE FUNCTION referrals_source_place() RETURNS trigger AS $$
DECLARE
    lab referrals_laboratory;
BEGIN
    SELECT l.* INTO lab FROM referrals_laboratory l
        JOIN referrals_laboratoryrevision r ON r.laboratory_id = l.id
        WHERE r.id = NEW.laboratory_revision_id FOR SHARE OF l NOWAIT;
    PERFORM FROM custody_location WHERE id = lab.location_id FOR SHARE NOWAIT;
    IF NOT EXISTS (
        SELECT FROM referrals_laboratoryrevision r
        JOIN custody_locationrevision p ON p.id = r.location_revision_id
        JOIN custody_location c ON c.id = p.location_id
        WHERE r.id = NEW.laboratory_revision_id AND r.revision = lab.revision
          AND r.is_active AND lab.is_active AND p.id = lab.location_revision_id
          AND c.id = lab.location_id AND c.revision = p.revision
          AND c.is_active AND c.kind = 'external'
    ) OR NOT EXISTS (
        SELECT FROM referrals_source s WHERE s.id = NEW.source_id
          AND s.xmin = NEW.xmin AND NEW.position <= s.location_count
    ) THEN
        RAISE EXCEPTION 'Record each current performing location with the original.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_source_place AFTER INSERT ON referrals_sourcelocation
FOR EACH ROW EXECUTE FUNCTION referrals_source_place();

CREATE FUNCTION referrals_attachment_step() RETURNS trigger AS $$
DECLARE
    original referrals_source;
    decision referrals_sourcewithdrawal;
BEGIN
    SELECT * INTO original FROM referrals_source WHERE id::text = NEW.owner_id;
    IF original.id IS NULL THEN
        RAISE EXCEPTION 'Choose a recorded original.' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.uploaded_by_id <> original.actor_id OR NEW.withdrawn_at IS NOT NULL
           OR NEW.original_name <> 'original.pdf' OR NEW.content_type <> 'application/pdf'
           OR NEW.extension <> 'pdf' OR NEW.scan_status <> 'not_scanned' THEN
            RAISE EXCEPTION 'Record one distinct PDF with the original.'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.uploaded_at := original.recorded_at;
    ELSE
        SELECT * INTO decision FROM referrals_sourcewithdrawal WHERE source_id = original.id;
        IF decision.id IS NULL OR NEW.withdrawn_by_id IS DISTINCT FROM decision.actor_id
           OR NEW.withdrawn_at IS NULL OR NEW.withdrawal_reason !~ '\S'
           OR length(NEW.withdrawal_reason) > 1000 THEN
            RAISE EXCEPTION 'Record a reviewed withdrawal with a reason.'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.withdrawn_at := decision.recorded_at;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER referrals_attachment_step BEFORE INSERT OR UPDATE ON attachments_attachment
FOR EACH ROW WHEN (NEW.owner_type = 'referrals.source')
EXECUTE FUNCTION referrals_attachment_step();

CREATE FUNCTION referrals_attachment_complete() RETURNS trigger AS $$
DECLARE
    person bigint;
    step text;
    metadata jsonb;
BEGIN
    metadata := jsonb_build_object('owner_id', NEW.owner_id, 'owner_type', NEW.owner_type);
    IF TG_OP = 'INSERT' THEN
        person := NEW.uploaded_by_id;
        step := 'attachment.added';
        IF NOT EXISTS (
            SELECT FROM referrals_source s JOIN attachments_attachmentblob b ON b.attachment_id = NEW.id
            WHERE s.id::text = NEW.owner_id AND s.xmin = NEW.xmin AND b.xmin = NEW.xmin
              AND referrals_source_verified(s.id)
              AND referrals_distinct_original(s.id, NEW.sha256)
              AND substring(b.data FROM 1 FOR 5) = convert_to('%PDF-', 'UTF8')
              AND position(convert_to('%%EOF', 'UTF8') IN
                  substring(b.data FROM greatest(1, NEW.size - 2047))) > 0
              AND position(convert_to('startxref', 'UTF8') IN
                  substring(b.data FROM greatest(1, NEW.size - 4095))) > 0
              AND position(convert_to('endobj', 'UTF8') IN b.data) > 0
              AND position(convert_to('/Root', 'UTF8') IN b.data) > 0
              AND encode(b.data, 'escape') ~ '\d+\s+\d+\s+obj\M'
        ) THEN
            RAISE EXCEPTION 'The original needs its exact PDF and verified bytes.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        person := NEW.withdrawn_by_id;
        step := 'attachment.withdrawn';
        metadata := metadata || '{"withdrawn":true}'::jsonb;
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a WHERE a.object_type = 'attachments.attachment'
          AND a.object_id = NEW.id::text AND a.actor_id = person AND a.action = step
          AND a.xmin = NEW.xmin AND a.after = metadata AND a.reason = ''
          AND a.before = CASE WHEN TG_OP = 'INSERT' THEN '{}'::jsonb ELSE '{"withdrawn":false}'::jsonb END
    ) THEN
        RAISE EXCEPTION 'Record a private file audit with the change.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_attachment_complete AFTER INSERT OR UPDATE ON attachments_attachment
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.owner_type = 'referrals.source')
EXECUTE FUNCTION referrals_attachment_complete();

CREATE FUNCTION referrals_source_complete() RETURNS trigger AS $$
DECLARE
    original referrals_source;
    step text;
BEGIN
    IF TG_TABLE_NAME = 'referrals_source' THEN
        original := NEW;
        step := 'referrals.source';
        IF original.location_count <> (
            SELECT count(*) FROM referrals_sourcelocation WHERE source_id = original.id
        ) OR NOT EXISTS (
            SELECT FROM attachments_attachment a WHERE a.owner_type = 'referrals.source'
              AND a.owner_id = original.id::text
        ) THEN
            RAISE EXCEPTION 'Record every performing location and the PDF together.'
                USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        SELECT * INTO original FROM referrals_source WHERE id = NEW.source_id;
        step := 'referrals.source_review';
        IF TG_TABLE_NAME = 'referrals_sourcewithdrawal' THEN
            step := 'referrals.source_withdrawal';
            IF NOT EXISTS (
                SELECT FROM attachments_attachment a WHERE a.owner_type = 'referrals.source'
                  AND a.owner_id = original.id::text AND a.withdrawn_at = NEW.recorded_at
                  AND a.withdrawn_by_id = NEW.actor_id
            ) THEN
                RAISE EXCEPTION 'Withdraw the file with its decision.' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
    END IF;
    IF NOT EXISTS (
        SELECT FROM core_auditevent a JOIN referrals_dispatch d ON d.id = original.dispatch_id
        WHERE a.object_type = replace(TG_TABLE_NAME, 'referrals_', 'referrals.')
          AND a.object_id = NEW.id::text AND a.actor_id = NEW.actor_id AND a.action = step
          AND a.xmin = NEW.xmin AND a.before = '{}'::jsonb AND a.reason = ''
          AND a.after = jsonb_build_object('case', d.case_id, 'dispatch', d.id,
                                          'source', original.id, 'sequence', original.sequence)
    ) THEN
        RAISE EXCEPTION 'Record the original and its audit event together.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
CREATE CONSTRAINT TRIGGER referrals_source_complete AFTER INSERT ON referrals_source
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_source_complete();
CREATE CONSTRAINT TRIGGER referrals_sourcereview_complete AFTER INSERT ON referrals_sourcereview
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_source_complete();
CREATE CONSTRAINT TRIGGER referrals_sourcewithdrawal_complete AFTER INSERT ON referrals_sourcewithdrawal
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION referrals_source_complete();
"""

REVERSE = """
DO $$
BEGIN
    PERFORM cases_require_read_committed();
    LOCK TABLE referrals_dispatch, referrals_source, referrals_sourcelocation,
        referrals_sourcereview, referrals_sourcewithdrawal, attachments_attachment
        IN ACCESS EXCLUSIVE MODE;
    LOCK TABLE core_auditevent IN SHARE MODE;
    IF EXISTS (SELECT FROM referrals_source)
       OR EXISTS (SELECT FROM attachments_attachment WHERE owner_type = 'referrals.source')
       OR EXISTS (SELECT FROM core_auditevent WHERE object_type IN
                  ('referrals.source', 'referrals.sourcewithdrawal', 'referrals.sourcereview'))
    THEN
        RAISE EXCEPTION 'Send-out originals must be retained.' USING ERRCODE = 'restrict_violation';
    END IF;
END;
$$;
DROP TRIGGER referrals_sourcewithdrawal_complete ON referrals_sourcewithdrawal;
DROP TRIGGER referrals_sourcereview_complete ON referrals_sourcereview;
DROP TRIGGER referrals_source_complete ON referrals_source;
DROP FUNCTION referrals_source_complete();
DROP TRIGGER referrals_attachment_complete ON attachments_attachment;
DROP FUNCTION referrals_attachment_complete();
DROP TRIGGER referrals_attachment_step ON attachments_attachment;
DROP FUNCTION referrals_attachment_step();
DROP TRIGGER referrals_source_place ON referrals_sourcelocation;
DROP FUNCTION referrals_source_place();
DROP TRIGGER referrals_sourcewithdrawal_step ON referrals_sourcewithdrawal;
DROP TRIGGER referrals_sourcereview_step ON referrals_sourcereview;
DROP TRIGGER referrals_source_step ON referrals_source;
DROP FUNCTION referrals_source_step();
DROP FUNCTION referrals_distinct_original(bigint,text);
DROP FUNCTION referrals_source_authority(bigint,boolean);
DROP FUNCTION referrals_source_withdrawn(bigint);
DROP FUNCTION referrals_source_ready(bigint);
DROP FUNCTION referrals_source_current(bigint);
DROP FUNCTION referrals_latest_move(bigint);
DROP FUNCTION referrals_source_verified(bigint);
DROP INDEX referrals_source_file_once;
CREATE OR REPLACE FUNCTION referrals_has_source(bigint) RETURNS boolean AS $$
    SELECT false;
$$ LANGUAGE sql STABLE;
DROP TRIGGER referrals_sourcewithdrawal_kept ON referrals_sourcewithdrawal;
DROP TRIGGER referrals_sourcereview_kept ON referrals_sourcereview;
DROP TRIGGER referrals_sourcelocation_kept ON referrals_sourcelocation;
DROP TRIGGER referrals_source_kept ON referrals_source;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("attachments", "0002_database_rules"),
        ("cases", "0005_merge_received_index_and_correction_merge"),
        ("patients", "0003_patient_merges"),
        ("referrals", "0003_internal_work"),
        ("reports", "0015_marker_results"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Source",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("patient_revision", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                ("sequence", models.PositiveIntegerField()),
                ("report_number", models.CharField(max_length=160)),
                ("location_count", models.PositiveIntegerField()),
                ("patient_confirmed", models.BooleanField(default=False)),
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
                    "dispatch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="sources",
                        to="referrals.dispatch",
                    ),
                ),
                (
                    "dispatch_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="referrals.dispatchrevision",
                    ),
                ),
                (
                    "move",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.casecorrection",
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "target",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
                "base_manager_name": "objects",
            },
        ),
        migrations.CreateModel(
            name="SourceLocation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                (
                    "laboratory_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="referrals.laboratoryrevision",
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="locations",
                        to="referrals.source",
                    ),
                ),
            ],
            options={
                "ordering": ("position",),
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SourceReview",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("patient_revision", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                ("reason", models.CharField(max_length=1000)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "dispatch_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="referrals.dispatchrevision",
                    ),
                ),
                (
                    "move",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.casecorrection",
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "source",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="reviews",
                        to="referrals.source",
                    ),
                ),
                (
                    "target",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.CreateModel(
            name="SourceWithdrawal",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("case_revision", models.PositiveIntegerField()),
                ("patient_revision", models.PositiveIntegerField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("submission_id", models.UUIDField(unique=True)),
                (
                    "actor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "dispatch_revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="referrals.dispatchrevision",
                    ),
                ),
                (
                    "move",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cases.casecorrection",
                    ),
                ),
                (
                    "patient",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "source",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="withdrawal",
                        to="referrals.source",
                    ),
                ),
                (
                    "target",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="reports.reportversion",
                    ),
                ),
            ],
            options={
                "abstract": False,
                "default_permissions": (),
            },
        ),
        migrations.AddConstraint(
            model_name="source",
            constraint=models.UniqueConstraint(
                fields=("dispatch", "sequence"), name="referrals_source_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="source",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("location_count__gt", 0),
                    ("report_number__regex", "\\S"),
                    models.Q(
                        models.Q(("reason", ""), ("sequence", 1)),
                        models.Q(("reason__regex", "\\S"), ("sequence__gt", 1)),
                        _connector="OR",
                    ),
                ),
                name="referrals_source_details",
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocation",
            constraint=models.UniqueConstraint(
                fields=("source", "position"), name="referrals_source_position_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocation",
            constraint=models.UniqueConstraint(
                fields=("source", "laboratory_revision"), name="referrals_source_place_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcelocation",
            constraint=models.CheckConstraint(
                condition=models.Q(("position__gt", 0)), name="referrals_source_position"
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcereview",
            constraint=models.UniqueConstraint(
                fields=("source", "move"), name="referrals_source_move_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="sourcereview",
            constraint=models.CheckConstraint(
                condition=models.Q(("move__isnull", False), ("reason__regex", "\\S")),
                name="referrals_source_review_reason",
            ),
        ),
        migrations.RunSQL(RULES, REVERSE),
    ]
