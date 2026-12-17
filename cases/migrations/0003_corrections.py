"""Corrections of a case (cases.corrections, CaseCorrection) and its cancellation.

A correction is history: the database refuses to change or delete one, and a part's correction names a
part of its own case. Every correctable detail of a case or a part (CASE_DETAILS, PART_DETAILS) changes
only with the correction that names it, recorded in the same transaction, whichever writer changes
it. A case's patient changes
only with a move recorded in the same transaction that names the patient it leaves and the one it
goes to, and its collection day only with a details correction recorded in the same transaction
that names it; the copied sex and age change only with one of the two, and are then copied again
from the patient on the collection day, as accessioning copies them (cases_case_copies_patient,
0002). A case is accessioned open, is cancelled once with a cancel correction recorded in the same
transaction, and stays cancelled. "The same transaction" is a correction whose transaction_id is the
id of the transaction making the change (txid_current()). A case's corrections take the next number
of its history (`sequence`, 1, 2, ...) and are dated at or after the one before
(cases_correction_in_order): the order the case's lock gave them.

cases.corrections refuses these earlier, with a message; the database refuses them whatever path
makes the change. Unapplying this migration is refused while a correction or a cancelled case, or
the history of a correction, exists (GUARD, the last operation, so it runs first when going down);
an empty database reverses cleanly.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import cases.models

FIXED_COLUMNS = (
    "id, submission_id, number, case_type_id, year, sequence, is_demonstration, created_at, "
    "created_by_id, patient_id, collected_on, sex_at_collection_id, sex_label, "
    "age_range_upper_years, age_value, age_unit, age_estimated"
)

RULES = f"""
CREATE TRIGGER cases_correction_immutable BEFORE UPDATE OR DELETE ON cases_casecorrection
FOR EACH ROW EXECUTE FUNCTION prevent_record_mutation();

CREATE OR REPLACE FUNCTION cases_case_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.submission_id IS DISTINCT FROM OLD.submission_id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.case_type_id IS DISTINCT FROM OLD.case_type_id
        OR NEW.year IS DISTINCT FROM OLD.year
        OR NEW.sequence IS DISTINCT FROM OLD.sequence
        OR NEW.is_demonstration IS DISTINCT FROM OLD.is_demonstration
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A case keeps its id, its number and type, whether it is a demonstration '
            'record and who accessioned it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.patient_id IS DISTINCT FROM OLD.patient_id AND NOT EXISTS (
        SELECT 1 FROM cases_casecorrection c
        WHERE c.case_id = NEW.id AND c.kind = 'move'
          AND c.from_patient_id = OLD.patient_id AND c.to_patient_id = NEW.patient_id
          AND c.transaction_id = txid_current()
    ) THEN
        RAISE EXCEPTION 'A case moves to another patient only with the record of the move.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.collected_on IS DISTINCT FROM OLD.collected_on AND NOT EXISTS (
        SELECT 1 FROM cases_casecorrection c
        WHERE c.case_id = NEW.id AND c.kind = 'details' AND c.fields ? 'collected_on'
          AND c.transaction_id = txid_current()
    ) THEN
        RAISE EXCEPTION 'A case''s collection day changes only with the record of its correction.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.patient_id IS NOT DISTINCT FROM OLD.patient_id
        AND NEW.collected_on IS NOT DISTINCT FROM OLD.collected_on
        AND (NEW.sex_at_collection_id IS DISTINCT FROM OLD.sex_at_collection_id
            OR NEW.sex_label IS DISTINCT FROM OLD.sex_label
            OR NEW.age_range_upper_years IS DISTINCT FROM OLD.age_range_upper_years
            OR NEW.age_value IS DISTINCT FROM OLD.age_value
            OR NEW.age_unit IS DISTINCT FROM OLD.age_unit
            OR NEW.age_estimated IS DISTINCT FROM OLD.age_estimated) THEN
        RAISE EXCEPTION 'A case''s copied sex and age change only with its patient or its '
            'collection day.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.cancelled_at IS NOT NULL AND NEW.cancelled_at IS DISTINCT FROM OLD.cancelled_at THEN
        RAISE EXCEPTION 'A cancelled case stays cancelled.' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.cancelled_at IS NULL AND NEW.cancelled_at IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM cases_casecorrection c
        WHERE c.case_id = NEW.id AND c.kind = 'cancel' AND c.transaction_id = txid_current()
    ) THEN
        RAISE EXCEPTION 'A case is cancelled only with the record of its cancellation.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER cases_case_is_fixed ON cases_case;
CREATE TRIGGER cases_case_is_fixed
    BEFORE UPDATE OF {FIXED_COLUMNS}, cancelled_at ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_is_fixed();

CREATE TRIGGER cases_case_recopies_patient
    BEFORE UPDATE ON cases_case
    FOR EACH ROW
    WHEN (NEW.patient_id IS DISTINCT FROM OLD.patient_id
        OR NEW.collected_on IS DISTINCT FROM OLD.collected_on)
    EXECUTE FUNCTION cases_case_copies_patient();

CREATE FUNCTION cases_case_born_open() RETURNS trigger AS $$
BEGIN
    IF NEW.cancelled_at IS NOT NULL THEN
        RAISE EXCEPTION 'A case is accessioned open.' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_born_open
    BEFORE INSERT ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_born_open();

CREATE FUNCTION cases_correction_in_order() RETURNS trigger AS $$
DECLARE
    last_sequence integer;
    last_at timestamptz;
BEGIN
    SELECT max(c.sequence), max(c.recorded_at) INTO last_sequence, last_at
    FROM cases_casecorrection c WHERE c.case_id = NEW.case_id;
    IF NEW.sequence IS DISTINCT FROM COALESCE(last_sequence, 0) + 1 THEN
        RAISE EXCEPTION 'A correction takes the next number in its case''s history.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF last_at IS NOT NULL AND NEW.recorded_at < last_at THEN
        RAISE EXCEPTION 'A correction is dated at or after the one before it in its case''s history.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.transaction_id IS DISTINCT FROM txid_current() THEN
        RAISE EXCEPTION 'A correction names the transaction that records it.'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.part_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM cases_part p WHERE p.id = NEW.part_id AND p.case_id = NEW.case_id
    ) THEN
        RAISE EXCEPTION 'A part''s correction names a part of its own case.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_correction_in_order
    BEFORE INSERT ON cases_casecorrection
    FOR EACH ROW EXECUTE FUNCTION cases_correction_in_order();
"""

# The rule of 0002, as it was.
RULES_REVERSE = f"""
DROP TRIGGER cases_correction_in_order ON cases_casecorrection;
DROP FUNCTION cases_correction_in_order();
DROP TRIGGER cases_case_born_open ON cases_case;
DROP FUNCTION cases_case_born_open();
DROP TRIGGER cases_case_recopies_patient ON cases_case;
DROP TRIGGER cases_case_is_fixed ON cases_case;
CREATE OR REPLACE FUNCTION cases_case_is_fixed() RETURNS trigger AS $$
BEGIN
    IF NEW.id IS DISTINCT FROM OLD.id
        OR NEW.submission_id IS DISTINCT FROM OLD.submission_id
        OR NEW.number IS DISTINCT FROM OLD.number
        OR NEW.case_type_id IS DISTINCT FROM OLD.case_type_id
        OR NEW.year IS DISTINCT FROM OLD.year
        OR NEW.sequence IS DISTINCT FROM OLD.sequence
        OR NEW.is_demonstration IS DISTINCT FROM OLD.is_demonstration
        OR NEW.patient_id IS DISTINCT FROM OLD.patient_id
        OR NEW.collected_on IS DISTINCT FROM OLD.collected_on
        OR NEW.sex_at_collection_id IS DISTINCT FROM OLD.sex_at_collection_id
        OR NEW.sex_label IS DISTINCT FROM OLD.sex_label
        OR NEW.age_range_upper_years IS DISTINCT FROM OLD.age_range_upper_years
        OR NEW.age_value IS DISTINCT FROM OLD.age_value
        OR NEW.age_unit IS DISTINCT FROM OLD.age_unit
        OR NEW.age_estimated IS DISTINCT FROM OLD.age_estimated
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
        RAISE EXCEPTION 'A case keeps its id, its number and type, whether it is a demonstration '
            'record, its received patient facts and who accessioned it when.'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_is_fixed
    BEFORE UPDATE OF {FIXED_COLUMNS} ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_is_fixed();
DROP TRIGGER cases_correction_immutable ON cases_casecorrection;
"""

# CC-11: every correctable detail of a case or a part changes only with the correction that names it,
# recorded in the same transaction, whichever writer makes the change. (column, the key a correction
# names it by in `fields`.)
CASE_DETAILS = (
    ("site_id", "site"),
    ("ordering_clinician_id", "ordering_clinician"),
    ("submitter_reference", "submitter_reference"),
    ("priority_id", "priority"),
    ("collected_time", "collected_time"),
    ("received_at", "received_at"),
    ("received_by_id", "received_by"),
    ("received_via", "received_via"),
    ("clinical_history", "clinical_history"),
    ("clinical_diagnosis", "clinical_diagnosis"),
    ("requisition_codes", "requisition_codes"),
)
PART_DETAILS = (
    ("site_text", "site_text"),
    ("laterality", "laterality"),
    ("procedure_id", "procedure"),
    ("fixative_id", "fixative"),
    ("containers", "containers"),
    ("pieces", "pieces"),
    ("removed_at", "removed_at"),
    ("fixed_at", "fixed_at"),
    ("container_label", "container_label"),
)


def _detail_checks(details, corrected):
    return "\n".join(
        f"""    IF NEW.{column} IS DISTINCT FROM OLD.{column} AND NOT {corrected.format(key=key)} THEN
        RAISE EXCEPTION 'A case''s or part''s detail changes only with the correction that names it.'
            USING ERRCODE = 'check_violation';
    END IF;"""
        for column, key in details
    )


DETAIL_RULES = f"""
CREATE FUNCTION cases_case_detail_needs_correction() RETURNS trigger AS $$
BEGIN
{_detail_checks(CASE_DETAILS, "EXISTS (SELECT 1 FROM cases_casecorrection c WHERE c.case_id = NEW.id AND c.kind = 'details' AND c.fields ? '{key}' AND c.transaction_id = txid_current())")}
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_case_detail_needs_correction
    BEFORE UPDATE OF {", ".join(column for column, _key in CASE_DETAILS)} ON cases_case
    FOR EACH ROW EXECUTE FUNCTION cases_case_detail_needs_correction();

CREATE FUNCTION cases_part_detail_needs_correction() RETURNS trigger AS $$
BEGIN
{_detail_checks(PART_DETAILS, "EXISTS (SELECT 1 FROM cases_casecorrection c WHERE c.case_id = NEW.case_id AND c.part_id = NEW.id AND c.kind = 'part' AND c.fields ? '{key}' AND c.transaction_id = txid_current())")}
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER cases_part_detail_needs_correction
    BEFORE UPDATE OF {", ".join(column for column, _key in PART_DETAILS)} ON cases_part
    FOR EACH ROW EXECUTE FUNCTION cases_part_detail_needs_correction();
"""

DETAIL_RULES_REVERSE = """
DROP TRIGGER cases_part_detail_needs_correction ON cases_part;
DROP FUNCTION cases_part_detail_needs_correction();
DROP TRIGGER cases_case_detail_needs_correction ON cases_case;
DROP FUNCTION cases_case_detail_needs_correction();
"""


GUARD = """
DO $$
BEGIN
    -- The count below must see what committed while this waited for the lock: READ COMMITTED.
    IF current_setting('transaction_isolation') NOT IN ('read committed', 'read uncommitted') THEN
        RAISE EXCEPTION 'Unapplying cases.0003_corrections requires READ COMMITTED isolation.'
            USING ERRCODE = 'restrict_violation';
    END IF;
    LOCK TABLE cases_case, cases_casecorrection IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT 1 FROM cases_casecorrection)
        OR EXISTS (SELECT 1 FROM cases_case WHERE cancelled_at IS NOT NULL)
    THEN
        RAISE EXCEPTION 'cases.0003_corrections stays applied: case corrections or cancelled '
            'cases are recorded. Run "manage.py migrate cases" if a migration is left unapplied.'
            USING ERRCODE = 'object_in_use';
    END IF;
END
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("cases", "0002_case_database_rules"),
        ("core", "0002_database_rules"),
        ("patients", "0002_patient_database_rules"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="case",
            name="cancelled_at",
            field=models.DateTimeField(
                blank=True, editable=False, null=True, verbose_name="Cancelled"
            ),
        ),
        migrations.CreateModel(
            name="CaseCorrection",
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
                        choices=[
                            ("details", "Case details corrected"),
                            ("part", "Part corrected"),
                            ("cancel", "Case cancelled"),
                            ("move", "Case moved to another patient"),
                        ],
                        max_length=12,
                    ),
                ),
                ("fields", models.JSONField(blank=True, default=list)),
                ("before", models.JSONField(blank=True, default=dict)),
                ("after", models.JSONField(blank=True, default=dict)),
                ("previous_container_label", models.CharField(blank=True, max_length=120)),
                ("previous_age_value", models.PositiveSmallIntegerField(blank=True, null=True)),
                (
                    "previous_age_unit",
                    models.CharField(
                        blank=True,
                        choices=[("years", "years"), ("months", "months"), ("days", "days")],
                        max_length=6,
                    ),
                ),
                (
                    "reason",
                    models.TextField(
                        help_text="Kept as written and shown in the change history. Do not repeat the patient's name or identifiers here.",
                        max_length=2000,
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
                ("sequence", models.PositiveIntegerField(editable=False)),
                (
                    "transaction_id",
                    models.BigIntegerField(db_default=cases.models.TransactionId(), editable=False),
                ),
                (
                    "request_ref",
                    models.CharField(blank=True, max_length=32, verbose_name="request ID"),
                ),
                (
                    "case",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="corrections",
                        to="cases.case",
                    ),
                ),
                (
                    "from_patient",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
                (
                    "part",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="corrections",
                        to="cases.part",
                    ),
                ),
                (
                    "recorded_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "to_patient",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="patients.patient",
                    ),
                ),
            ],
            options={
                "ordering": ["case", "sequence"],
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("case", "sequence"), name="case_correction_sequence_once"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("kind__in", ["details", "part", "cancel", "move"])),
                        name="case_correction_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason", ""), _negated=True),
                        name="case_correction_reason",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("kind", "part"), ("part__isnull", False)),
                            models.Q(
                                models.Q(("kind", "part"), _negated=True), ("part__isnull", True)
                            ),
                            _connector="OR",
                        ),
                        name="case_correction_part",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("kind", "move"),
                                ("from_patient__isnull", False),
                                ("to_patient__isnull", False),
                                models.Q(("from_patient", models.F("to_patient")), _negated=True),
                            ),
                            models.Q(
                                models.Q(("kind", "move"), _negated=True),
                                ("from_patient__isnull", True),
                                ("to_patient__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="case_correction_move",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("previous_age_unit", ""), ("previous_age_value__isnull", True)
                            ),
                            models.Q(
                                ("previous_age_unit__in", ["years", "months", "days"]),
                                ("previous_age_value__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="case_correction_age_whole",
                    ),
                ],
            },
        ),
        migrations.RunSQL(RULES, RULES_REVERSE),
        migrations.RunSQL(DETAIL_RULES, DETAIL_RULES_REVERSE),
        migrations.RunSQL(migrations.RunSQL.noop, GUARD),
    ]
