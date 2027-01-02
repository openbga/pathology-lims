"""One ordered stream of safe facts, including reads whose account no longer exists.

The sources have independent keys (including UUIDs) and generic targets. UNION ALL retains
every event. Resolve its patient references once for the patient filter and displayed evidence.
From audit details read only explicit keys for a case correction, a copy recipient,
a call log entry, a stain result's counted case, the cases a paper receipt was matched to
before and after a change, the case accessioned from a portal order, an identifier's recorded
patient, or a transfer. The database checks marker, referral, cytology and consultation evidence
without returning the payload. Never fetch the JSON, reason, explanation, filename, diagnosis,
report content or a checksum. An audited record type that no join below names is listed with the
reason in access_review.records.
"""

from contextlib import contextmanager
from datetime import date, timedelta

from django.apps import apps
from django.db import connection, transaction

from histology.rejections import day_start
from patients.models import PatientCorrection, PatientIdentifier, PatientMerge
from signout.models import PreviousCaseRelation

from .permissions import require_reviewer

SOURCES = {
    "read": "Reads",
    "emergency": "Emergency uses",
    "change": "Changes",
}


CONSULTATION_RECORDS = {
    "consultations.sourcerevision": "Consultation source revision",
    "consultations.receiptline": "Consultation receipt",
    "consultations.receiptrevision": "Consultation receipt revision",
    "consultations.returnrevision": "Consultation return revision",
    "intraoperative.entry": "Intraoperative consultation",
    "intraoperative.receipt": "Intraoperative receipt revision",
    "intraoperative.result": "Intraoperative preliminary result revision",
    "intraoperative.correlation": "Intraoperative correlation revision",
}


def record_label(label):
    if label in CONSULTATION_RECORDS:
        return CONSULTATION_RECORDS[label]
    try:
        return str(apps.get_model(label)._meta.verbose_name).capitalize()
    except LookupError, ValueError:
        return label


def _table(model):
    return connection.ops.quote_name(model._meta.db_table)


def _id(expression):
    """Only fixed column expressions here. Out-of-range or nonnumeric keys cannot join
    an integer primary key. Cast the reference so the primary key can use its index."""
    return f"""CASE WHEN ({expression}) ~ '^[1-9][0-9]{{0,17}}$'
                      OR (({expression}) ~ '^[1-9][0-9]{{18}}$'
                          AND ({expression}) <= '9223372036854775807')
                 THEN ({expression})::bigint END"""


# Keep keys as text outside the joins: a record type may legitimately use non-numeric keys.
# For a marked read the linked use must belong to the reader. Changes to a use (including an
# administrator's review) instead belong to the actor of the change.
ENTRIES = f"""
WITH entries AS (
    SELECT 'read' AS source, id::text AS entry_id, id AS serial, occurred_at AS at,
           account_id AS person_id, kind AS operation, capacity, object_type, object_id,
           request_ref, emergency_use_id AS marked_use, patient_at_read_id AS recorded_patient,
           NULL::bigint AS correction, NULL::bigint AS transfer, NULL::bigint AS recipient,
           NULL::bigint AS result_case,
           NULL::bigint AS call_entry, NULL::text AS call_kind,
           NULL::bigint AS named_case, NULL::bigint AS left_case,
           assistant_connection_id AS marked_assistant
    FROM core_accessrecord
    WHERE (%(read_ids)s::bigint[] IS NULL OR id = ANY(%(read_ids)s::bigint[]))
      AND (%(last_read)s::bigint IS NULL OR id <= %(last_read)s)
      AND (%(patient)s::bigint IS NULL OR patient_at_read_id IS NULL
           OR patient_at_read_id = %(patient)s)
    UNION ALL
    SELECT 'change', id::text, 0, occurred_at, actor_id, action, '', object_type, object_id,
           request_ref, NULL,
           CASE WHEN object_type = 'patients.patientidentifier'
                     AND NOT starts_with(action, 'referrals.')
                     AND action NOT IN ('patient_identifier.moved_by_merge',
                                        'patient_identifier.retired_by_merge')
                THEN {_id("after ->> 'patient'")} END,
           CASE WHEN action IN ('case.moved', 'case.corrected') AND object_type = 'cases.case'
                THEN {_id("after ->> 'correction'")} END,
           CASE WHEN object_type = 'patients.patientidentifier'
                     AND action IN ('patient_identifier.moved_by_merge',
                                    'patient_identifier.retired_by_merge')
                THEN {_id("after ->> 'merge'")} END,
           CASE WHEN object_type = 'cases.case'
                     AND action IN ('case.copy_added', 'case.copy_withdrawn')
                THEN {_id("after ->> 'recipient'")} END,
           CASE WHEN object_type = 'stain_runs.result'
                     AND action IN ('stain_runs.ended', 'stain_runs.abandoned')
                     AND jsonb_typeof(after -> 'case') = 'number'
                THEN {_id("after ->> 'case'")} END,
           CASE WHEN object_type = 'cases.case' THEN {_id("after ->> 'entry'")} END,
           CASE action WHEN 'case.finding_raised' THEN 'raised'
                       WHEN 'case.finding_retracted' THEN 'retracted'
                       WHEN 'case.call_recorded' THEN 'recorded'
                       WHEN 'case.call_corrected' THEN 'corrected'
                       WHEN 'case.call_voided' THEN 'voided' END,
           CASE WHEN object_type = 'outages.paperreceipt'
                     OR (object_type = 'portal_orders.portalorder'
                         AND action IN ('portal_order.accessioned', 'portal_order.linked'))
                THEN {_id("after ->> 'case'")}
                WHEN object_type = 'portal_orders.portalorder'
                     AND action = 'portal_order.unlinked'
                THEN {_id("before ->> 'case'")} END,
           CASE WHEN object_type = 'outages.paperreceipt'
                THEN {_id("before ->> 'case'")} END,
           NULL::bigint
    FROM core_auditevent
    WHERE (%(change_ids)s::uuid[] IS NULL OR id = ANY(%(change_ids)s::uuid[]))
      AND (%(last_change)s::timestamptz IS NULL OR occurred_at <= %(last_change)s)
    UNION ALL
    SELECT 'emergency', id::text, id, started_at, user_id, 'emergency.started', 'laboratory',
           'emergency.emergencyuse', id::text, request_ref, NULL, patient_at_start_id,
           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
    FROM emergency_emergencyuse
    WHERE (%(use_ids)s::bigint[] IS NULL OR id = ANY(%(use_ids)s::bigint[]))
      AND (%(last_use)s::bigint IS NULL OR id <= %(last_use)s)
      AND (%(patient)s::bigint IS NULL OR patient_at_start_id IS NULL
           OR patient_at_start_id = %(patient)s)
), filtered AS (
    -- An unrelated record key cannot supply a case or patient for these changes.
    SELECT entries.*, CASE
        WHEN (NOT starts_with(operation, 'referrals.') OR starts_with(object_type, 'referrals.'))
         AND (NOT starts_with(operation, 'cytology.')
              OR object_type IN ('cytology.partrecord', 'cytology.screening',
                                 'cytology.gynecologyhistory', 'cytology.gynecologyscreen',
                                 'cytology.rescreenmark', 'cytology.rescreenresult',
                                 'cytology.rescreendecision', 'cytology.correlationreview'))
         AND (NOT starts_with(operation, 'consultation.')
              OR object_type IN ('consultations.sourcerevision', 'consultations.receiptline',
                                 'consultations.receiptrevision', 'consultations.returnrevision'))
         AND (NOT starts_with(operation, 'intraoperative.')
              OR object_type IN ('intraoperative.receipt', 'intraoperative.result',
                                 'intraoperative.correlation'))
        THEN {_id("object_id")} END AS target
    FROM entries
    WHERE (%(person)s::bigint IS NULL OR person_id = %(person)s)
      AND (%(source)s::text IS NULL OR source = %(source)s)
      AND (%(kind)s::text IS NULL OR (source = 'read' AND operation = %(kind)s))
      AND (%(type)s::text IS NULL OR object_type = %(type)s)
      AND (%(record)s::text IS NULL OR object_id = %(record)s)
      AND (%(start)s::timestamptz IS NULL OR at >= %(start)s)
      AND (%(end)s::timestamptz IS NULL OR at < %(end)s)
)
"""

# A send-out can span patient moves. Match each change to the record made at that
# step, including a linked handover. A void preserves the original handler and time,
# but belongs to the patient at the void. Observations keep the ordinary custody rules.
# Prefer a sole candidate in the same transaction. Otherwise require a sole candidate
# across transactions. In either case require exact facts and count incomplete candidates
# too, since a logical restore can give the original and a later copy one transaction ID.
# A number reveal and a file download refer to receipt of the original, regardless of
# later reviews. The file changes once on withdrawal, so its current xmin can identify
# the withdrawal audit but only the immutable source retains the upload's transaction.
REFERRALS = """
    LEFT JOIN referrals_dispatchline shipment
      ON shipment.sent_id = CASE WHEN custody.action = 'sent' THEN custody.id
                                 WHEN custody.action IN ('corrected', 'returned')
                                 THEN custody.previous_id END
    LEFT JOIN referrals_sourcereview confirmed
      ON s.object_type = 'referrals.sourcereview' AND confirmed.id = s.target
    LEFT JOIN referrals_waitstop stopped
      ON s.object_type = 'referrals.waitstop' AND stopped.id = s.target
    LEFT JOIN referrals_sourcewithdrawal withdrawn
      ON withdrawn.id = CASE WHEN s.object_type = 'referrals.sourcewithdrawal' THEN s.target
                             ELSE stopped.withdrawal_id END
    LEFT JOIN referrals_source original
      ON original.id = coalesce(confirmed.source_id, withdrawn.source_id,
           CASE WHEN s.object_type = 'referrals.source' THEN s.target
                WHEN f.owner_type = 'referrals.source' THEN f.owner END)
     AND (f.id IS NULL OR (f.uploaded_by_id = original.actor_id
                           AND f.uploaded_at = original.recorded_at))
    LEFT JOIN LATERAL (
        SELECT d.case_id, r.patient_id, r.actor_id, r.xmin AS written,
               'referrals.' || r.action AS action, '' AS reason,
               jsonb_build_object('case', d.case_id, 'dispatch', d.id, 'sequence', r.sequence,
                   'laboratory_revision', d.laboratory_revision_id, 'items', d.item_count) AS facts
        FROM referrals_dispatchrevision r
        JOIN referrals_dispatch d ON d.id = r.dispatch_id
        WHERE s.object_type = 'referrals.dispatchrevision' AND r.id = s.target
        UNION ALL
        SELECT d.case_id, t.patient_id, t.actor_id, t.xmin, 'referrals.' || t.outcome, '',
               jsonb_build_object('case', d.case_id, 'dispatch', d.id, 'line', l.id,
                   'returned', t.returned_id)
        FROM referrals_returnattempt t
        JOIN referrals_dispatchline l ON l.id = t.line_id
        JOIN referrals_dispatch d ON d.id = l.dispatch_id
        WHERE s.object_type = 'referrals.returnattempt' AND t.id = s.target
        UNION ALL
        SELECT d.case_id, coalesce(r.patient_id, t.patient_id), custody.actor_id, custody.xmin,
               'custody.recorded', custody.reason,
               jsonb_build_object('case', custody.case_id, 'kind', custody.kind,
                   'item', custody.item_id, 'action', custody.action,
                   'previous', custody.previous_id, 'source_revision', custody.source_id,
                   'destination_revision', custody.destination_id, 'scan', custody.scan_id,
                   'checked_slide', custody.checked_slide_id)
        FROM referrals_dispatch d
        LEFT JOIN referrals_dispatchrevision r
          ON r.dispatch_id = d.id AND r.action = CASE custody.action WHEN 'sent' THEN 'sent'
                                                   WHEN 'corrected' THEN 'voided' END
        LEFT JOIN referrals_returnattempt t
          ON t.line_id = shipment.id AND t.returned_id = custody.id
        WHERE d.id = shipment.dispatch_id AND d.case_id = custody.case_id
          AND coalesce(r.actor_id, t.actor_id) = custody.actor_id
        UNION ALL
        SELECT d.case_id,
               coalesce(stopped.patient_id, confirmed.patient_id, withdrawn.patient_id,
                        original.patient_id),
               coalesce(stopped.actor_id, confirmed.actor_id, withdrawn.actor_id,
                        original.actor_id),
               coalesce(stopped.xmin, confirmed.xmin, withdrawn.xmin, original.xmin),
               CASE WHEN stopped.id IS NOT NULL THEN 'referrals.wait_stopped'
                    WHEN confirmed.id IS NOT NULL THEN 'referrals.source_review'
                    WHEN withdrawn.id IS NOT NULL THEN 'referrals.source_withdrawal'
                    ELSE 'referrals.source' END, '',
               jsonb_build_object('case', d.case_id, 'dispatch', d.id,
                   'source', original.id, 'sequence', original.sequence)
        FROM referrals_dispatch d
        WHERE d.id = original.dispatch_id AND f.id IS NULL
        UNION ALL
        SELECT d.case_id, original.patient_id, original.actor_id, original.xmin,
               'attachment.added', '',
               jsonb_build_object('owner_type', f.owner_type, 'owner_id', original.id::text)
        FROM referrals_dispatch d
        WHERE d.id = original.dispatch_id AND f.owner_type = 'referrals.source'
        UNION ALL
        SELECT d.case_id, w.patient_id, w.actor_id, f.written, 'attachment.withdrawn', '',
               jsonb_build_object('owner_type', f.owner_type, 'owner_id', original.id::text,
                   'withdrawn', true)
        FROM referrals_dispatch d
        JOIN referrals_sourcewithdrawal w ON w.source_id = original.id
        WHERE d.id = original.dispatch_id AND f.owner_type = 'referrals.source'
          AND w.actor_id = f.withdrawn_by_id AND w.recorded_at = f.withdrawn_at
    ) referral ON (
        s.source = 'read' AND s.capacity = 'laboratory' AND s.marked_use IS NULL
        AND s.recorded_patient = referral.patient_id
        AND ((s.operation = 'revealed' AND referral.action = 'referrals.source')
          OR (s.operation = 'file' AND referral.action = 'attachment.added'))
    ) OR (
        s.source = 'change' AND referral.actor_id = s.person_id
        AND referral.action = s.operation AND s.entry_id = (
            SELECT CASE WHEN count(*) FILTER (WHERE same_write) = 1
                        THEN min(exact_id) FILTER (WHERE same_write)
                        WHEN count(*) = 1 THEN min(exact_id) END
            FROM (
                SELECT a.xmin = referral.written AS same_write,
                       CASE WHEN a.reason = referral.reason AND a.after = referral.facts
                             AND a.before = CASE WHEN s.operation = 'attachment.withdrawn'
                                   THEN '{"withdrawn": false}'::jsonb ELSE '{}'::jsonb END
                            THEN a.id::text END AS exact_id
                FROM core_auditevent a
                WHERE a.object_type = s.object_type AND a.object_id = s.object_id
                  AND a.actor_id = s.person_id AND a.action = s.operation
            ) candidates
        )
    )
"""

# Each cytology revision keeps its patient and author. Match the evidence
# required by its audit trigger inside the database.
# Prefer a sole candidate in the same transaction. After a logical restore, a sole
# candidate across transactions can still match. Count incomplete candidates too,
# so a later copy cannot supply evidence missing from the original.
CYTOLOGY = """
    LEFT JOIN LATERAL (
        SELECT p.case_id, p.patient_id
        FROM (
            SELECT part.case_id, part.patient_id, part.recorded_by_id, part.xmin AS written,
                   CASE WHEN part.number = 1 THEN 'cytology.part_recorded'
                        ELSE 'cytology.part_corrected' END AS action,
                   part.reason, jsonb_build_object(
                       'case', part.case_id, 'case_revision', part.case_revision,
                       'part', part.part_id, 'part_revision', part.part_revision,
                       'number', part.number, 'previous', part.previous_id,
                       'volume', part.volume, 'adequacy', part.adequacy
                   ) AS facts
            FROM cytology_partrecord part
            WHERE s.object_type = 'cytology.partrecord' AND part.id = s.target
            UNION ALL
            SELECT screening.case_id, screening.patient_id, screening.recorded_by_id,
                   screening.xmin,
                   CASE screening.action WHEN 'screen' THEN 'cytology.screened'
                        WHEN 'correct' THEN 'cytology.screening_corrected'
                        WHEN 'void' THEN 'cytology.screening_voided' END,
                   '', jsonb_build_object(
                       'case', screening.case_id, 'part', screening.part_id,
                       'part_record', screening.part_record_id, 'slide', screening.slide_id,
                       'block', screening.block_id, 'number', screening.number,
                       'previous', screening.previous_id
                   )
            FROM cytology_screening screening
            WHERE s.object_type = 'cytology.screening' AND screening.id = s.target
            UNION ALL
            SELECT h.case_id, h.patient_id, h.recorded_by_id, h.xmin,
                   CASE WHEN h.number = 1 THEN 'cytology.gynecology_recorded'
                        ELSE 'cytology.gynecology_corrected' END,
                   h.reason, jsonb_build_object(
                       'case', h.case_id, 'case_revision', h.case_revision,
                       'number', h.number, 'previous', h.previous_id,
                       'last_menstrual_period', h.last_menstrual_period,
                       'prior_abnormal_reports', h.prior_abnormal_reports,
                       'treatment', h.treatment, 'biopsy', h.biopsy,
                       'adjunct_tests', h.adjunct_tests,
                       'other_history', h.other_history, 'preparations', h.preparations
                   )
            FROM cytology_gynecologyhistory h
            WHERE s.object_type = 'cytology.gynecologyhistory' AND h.id = s.target
            UNION ALL
            SELECT primary_screen.case_id, primary_screen.patient_id, primary_screen.recorded_by_id,
                   primary_screen.xmin,
                   CASE primary_screen.action WHEN 'screen' THEN 'cytology.primary_screened'
                        WHEN 'correct' THEN 'cytology.primary_corrected'
                        WHEN 'void' THEN 'cytology.primary_voided' END,
                   primary_screen.reason, jsonb_build_object(
                       'case', primary_screen.case_id, 'number', primary_screen.number,
                       'previous', primary_screen.previous_id
                   )
            FROM cytology_gynecologyscreen primary_screen
            WHERE s.object_type = 'cytology.gynecologyscreen' AND primary_screen.id = s.target
        ) p
        WHERE s.source = 'change' AND p.recorded_by_id = s.person_id AND p.action = s.operation
          AND s.entry_id = (
            SELECT CASE WHEN count(*) FILTER (WHERE same_write) = 1
                        THEN min(exact_id) FILTER (WHERE same_write)
                        WHEN count(*) = 1 THEN min(exact_id) END
            FROM (
                -- The non-gynecologic screening trigger compares JSONB without its spelling.
                SELECT a.xmin = p.written AS same_write,
                       CASE WHEN a.reason = p.reason AND a.before = '{}'::jsonb
                            AND CASE WHEN s.object_type = 'cytology.screening'
                                THEN a.after = p.facts ELSE a.after::text = p.facts::text END
                            THEN a.id::text END AS exact_id
                FROM core_auditevent a
                WHERE a.object_type = s.object_type AND a.object_id = s.object_id
                  AND a.actor_id = s.person_id AND a.action = s.operation
            ) candidates
          )
    ) cytology ON TRUE
"""

# Rescreening rows keep the exact audit key, including after a logical restore.
# Resolve only the three case records. Draws and enrollments have no patient link here.
RESCREENING = """
    LEFT JOIN LATERAL (
        SELECT p.case_id, p.patient_id, p.activity
        FROM (
            SELECT m.case_id, m.patient_id, m.recorded_by_id, m.audit_event_id,
                   'Recorded rescreen mark' AS activity, 1 AS number, NULL::bigint AS previous_id
            FROM cytology_rescreenmark m
            WHERE s.object_type = 'cytology.rescreenmark' AND m.id = s.target
            UNION ALL
            SELECT r.case_id, r.patient_id, r.recorded_by_id, r.audit_event_id,
                   CASE r.action WHEN 'rescreen' THEN 'Recorded rescreen result'
                                 WHEN 'correct' THEN 'Corrected rescreen result'
                                 WHEN 'void' THEN 'Voided rescreen result' END,
                   r.number, r.previous_id
            FROM cytology_rescreenresult r
            WHERE s.object_type = 'cytology.rescreenresult' AND r.id = s.target
            UNION ALL
            SELECT d.case_id, d.patient_id, d.recorded_by_id, d.audit_event_id,
                   CASE WHEN predecessor.result_id = d.result_id
                        THEN 'Corrected supervisory rescreen decision'
                        ELSE 'Recorded supervisory rescreen decision' END,
                   d.number, d.previous_id
            FROM cytology_rescreendecision d
            LEFT JOIN cytology_rescreendecision predecessor ON predecessor.id = d.previous_id
            WHERE s.object_type = 'cytology.rescreendecision' AND d.id = s.target
        ) p
        JOIN core_auditevent a ON a.id = p.audit_event_id
        WHERE s.source = 'change' AND s.operation = s.object_type
          AND p.recorded_by_id = s.person_id AND a.id::text = s.entry_id
          AND a.before = '{}'::jsonb AND a.reason = ''
          AND a.after::text = jsonb_build_object(
              'case', p.case_id, 'number', p.number, 'previous', p.previous_id
          )::text
    ) rescreen ON TRUE
"""


# One exact review event can belong to both patient numbers. Keep both action-time
# links on the same row, even if a later merge changes their family's survivor.
CORRELATION = """
    LEFT JOIN LATERAL (
        SELECT review.trigger_case_id, review.trigger_patient_id,
               review.peer_case_id, NULLIF(review.peer_patient_id, review.trigger_patient_id)
                   AS peer_patient_id,
               (CASE WHEN review.number = 1 THEN 'Recorded ' ELSE 'Corrected ' END
                || CASE review.kind WHEN 'histology' THEN 'histology correlation'
                                    WHEN 'lookback' THEN 'five-year review' END) AS activity
        FROM cytology_correlationreview review
        JOIN core_auditevent a ON a.id = review.audit_event_id
        WHERE s.source = 'change' AND s.object_type = 'cytology.correlationreview'
          AND s.operation = s.object_type AND review.id = s.target
          AND review.recorded_by_id = s.person_id AND a.id::text = s.entry_id
          AND a.before = '{}'::jsonb AND a.reason = ''
          AND a.after::text = cytology_correlation_after(review)::text
    ) correlation ON TRUE
"""


# Match immutable source, receipt and return rows to their audit events. This uses the
# same facts as the write guards. Keep suspect events searchable without attributing
# them to a patient. The initial rows share the accession patient. Later intake changes
# follow case history and returns have their own patient. Reads name the patient seen
# on that visit, including when revealing an old revision after a move.
CONSULTATIONS = f"""
    LEFT JOIN consultations_sourcerevision outside_source
      ON s.object_type = 'consultations.sourcerevision' AND outside_source.id = s.target
    LEFT JOIN consultations_receiptrevision outside_revision
      ON s.object_type = 'consultations.receiptrevision' AND outside_revision.id = s.target
    LEFT JOIN consultations_receiptline outside_receipt
      ON outside_receipt.id = coalesce(outside_revision.line_id,
             CASE WHEN s.object_type = 'consultations.receiptline' THEN s.target END)
    LEFT JOIN consultations_sourcerevision paired_source
      ON s.operation = 'case.corrected' AND paired_source.correction_id = s.correction
    LEFT JOIN cases_casecorrection outside_order ON outside_order.id = outside_source.correction_id
    LEFT JOIN consultations_returnline outside_sent
      ON outside_sent.sent_id = CASE custody.action WHEN 'sent' THEN custody.id
                                      WHEN 'corrected' THEN custody.previous_id END
    LEFT JOIN LATERAL (
        SELECT coalesce(outside_source.consultation_id, outside_receipt.consultation_id) AS case_id,
               s.recorded_patient AS patient_id
        WHERE s.source = 'read' AND s.capacity = 'laboratory'
          AND s.marked_use IS NULL AND s.recorded_patient IS NOT NULL
          AND ((outside_source.id IS NOT NULL AND s.operation = 'history')
            OR (outside_revision.id IS NOT NULL AND s.operation IN ('history', 'revealed'))
            OR (s.object_type = 'consultations.receiptline' AND outside_receipt.id IS NOT NULL
                AND s.operation = 'record'))
    ) consultation_read ON TRUE
    LEFT JOIN LATERAL (
        SELECT e.case_id, e.patient_id, e.recorded_at, e.accession, e.case_sequence, e.activity
        FROM (
            SELECT outside_source.consultation_id AS case_id, NULL::bigint AS patient_id,
                   outside_source.recorded_at, outside_source.sequence = 1 AS accession,
                   outside_order.sequence AS case_sequence, outside_source.actor_id,
                   outside_source.xmin AS written, 'consultation.source' AS action,
                   CASE WHEN outside_source.sequence = 1 THEN 'Recorded consultation source'
                        ELSE 'Corrected consultation source' END AS activity,
                   outside_source.reason, '{{}}'::jsonb AS before,
                   jsonb_build_object('case', outside_source.consultation_id,
                       'sequence', outside_source.sequence, 'previous', outside_source.previous_id,
                       'correction', outside_source.correction_id,
                       'client', outside_source.client_id,
                       'site', outside_source.site_id, 'clinician', outside_source.clinician_id,
                       'affiliation', outside_source.affiliation_id) AS after
            WHERE outside_source.id IS NOT NULL
            UNION ALL
            SELECT outside_receipt.consultation_id, NULL, outside_receipt.recorded_at, true, NULL,
                   outside_receipt.actor_id, outside_receipt.xmin,
                   'consultation.received', 'Recorded received consultation item', '', '{{}}',
                   jsonb_build_object('case', outside_receipt.consultation_id,
                       'part', outside_receipt.part_id, 'kind', outside_receipt.kind,
                       'item', coalesce(outside_receipt.block_id, outside_receipt.slide_id,
                                        outside_receipt.part_id),
                       'placement', outside_receipt.placement_id,
                       'sequence', outside_receipt.sequence)
            WHERE s.object_type = 'consultations.receiptline' AND outside_receipt.id IS NOT NULL
            UNION ALL
            SELECT outside_receipt.consultation_id, NULL, outside_revision.recorded_at,
                   outside_revision.sequence = 1, NULL, outside_revision.actor_id,
                   outside_revision.xmin, 'consultation.transcribed',
                   CASE WHEN outside_revision.sequence = 1
                        THEN 'Recorded consultation transcription'
                        ELSE 'Corrected consultation transcription' END, outside_revision.reason,
                   '{{}}', jsonb_build_object('line', outside_revision.line_id,
                       'sequence', outside_revision.sequence,
                       'previous', outside_revision.previous_id,
                       'unmarked', outside_revision.unmarked)
            WHERE outside_revision.id IS NOT NULL
            UNION ALL
            SELECT source.consultation_id, r.patient_id, r.recorded_at, false, NULL, r.actor_id,
                   r.xmin, CASE r.action WHEN 'returned' THEN 'consultation.returned'
                       WHEN 'corrected' THEN 'consultation.return_corrected'
                       WHEN 'voided' THEN 'consultation.return_voided' END,
                   CASE r.action WHEN 'returned' THEN 'Recorded consultation return'
                       WHEN 'corrected' THEN 'Corrected consultation return'
                       WHEN 'voided' THEN 'Voided consultation return' END, '', '{{}}',
                   jsonb_build_object('case', source.consultation_id, 'batch', b.id,
                       'sequence', r.sequence, 'source', b.source_id,
                       'client', b.confirmed_client_id,
                       'location_revision', b.location_revision_id, 'items', b.item_count)
            FROM consultations_returnrevision r
            JOIN consultations_returnbatch b ON b.id = r.batch_id
            JOIN consultations_sourcerevision source ON source.id = b.source_id
            WHERE s.object_type = 'consultations.returnrevision' AND r.id = s.target
            UNION ALL
            SELECT receipt.consultation_id, r.patient_id, r.recorded_at, false, NULL, r.actor_id,
                   custody.xmin, 'custody.recorded', NULL, custody.reason, '{{}}',
                   jsonb_build_object('case', custody.case_id, 'kind', custody.kind,
                       'item', custody.item_id, 'action', custody.action,
                       'previous', custody.previous_id, 'source_revision', custody.source_id,
                       'destination_revision', custody.destination_id,
                       'scan', NULL, 'checked_slide', NULL)
            FROM consultations_returnrevision r
            JOIN consultations_receiptline receipt ON receipt.id = outside_sent.receipt_id
            WHERE outside_sent.batch_id = r.batch_id AND custody.case_id = receipt.consultation_id
              AND custody.actor_id = r.actor_id AND custody.scan_id IS NULL
              AND custody.checked_slide_id IS NULL
              AND ((custody.action = 'sent' AND r.sequence = 1)
                OR (custody.action = 'corrected' AND r.action = 'voided'
                    AND r.reason = custody.reason))
            UNION ALL
            SELECT corrected.case_id, NULL, corrected.recorded_at, false, corrected.sequence,
                   corrected.recorded_by_id, corrected.xmin, 'case.corrected',
                   'Consultation order corrected', corrected.reason, corrected.before,
                   corrected.after || jsonb_build_object('correction', corrected.id)
            FROM cases_casecorrection corrected
            WHERE corrected.id = paired_source.correction_id AND corrected.case_id = s.target
        ) e
        WHERE s.source = 'change' AND e.actor_id = s.person_id AND e.action = s.operation
          AND s.entry_id = (
              SELECT CASE WHEN count(*) FILTER (WHERE same_write) = 1
                          THEN min(exact_id) FILTER (WHERE same_write)
                          WHEN count(*) = 1 THEN min(exact_id) END
              FROM (
                  SELECT a.xmin = e.written AS same_write,
                         CASE WHEN a.reason = e.reason AND (
                             (paired_source.id IS NULL
                              AND a.before = e.before AND a.after = e.after)
                             OR (paired_source.id IS NOT NULL AND a.before - 'revision' = e.before
                                 AND a.after - 'revision' = e.after
                                 AND jsonb_typeof(a.before -> 'revision') = 'number'
                                 AND a.after -> 'revision'
                                     = to_jsonb(({_id("a.before ->> 'revision'")})::numeric + 1))
                         ) THEN a.id::text END AS exact_id
                  FROM core_auditevent a
                  WHERE a.object_type = s.object_type AND a.object_id = s.object_id
                    AND a.actor_id = s.person_id AND a.action = s.operation
                    AND (paired_source.id IS NULL
                         OR a.after -> 'correction' = to_jsonb(paired_source.correction_id))
              ) candidates
          )
    ) consultation_change ON TRUE
"""

# Use the exact revision and the facts enforced by intraoperative_audit. A copied or
# unmatched audit event remains visible to reviewers without a case or a patient link.
# Prefer a sole event in the revision's transaction. A logical restore can change xmin,
# so also allow a sole matching event across transactions.
# An entry read uses the first receipt's patient even after a move, a later void,
# or a return to the same patient under a different ordering boundary.
# A separate history read of a void follows that exact receipt revision.
INTRAOPERATIVE = """
    LEFT JOIN LATERAL (
        SELECT e.case_id, e.number, r.revision, r.patient_id, r.activity
        FROM (
            SELECT receipt.entry_id, receipt.patient_id, NULL::integer AS revision,
                   NULL::text AS activity
            FROM intraoperative_receipt receipt
            WHERE s.source = 'read' AND s.object_type = 'intraoperative.entry'
              AND s.capacity = 'laboratory' AND s.marked_use IS NULL
              AND s.operation IN ('history', 'record')
              AND receipt.entry_id = s.target AND receipt.revision = 1
              AND receipt.patient_id = s.recorded_patient AND receipt.recorded_at <= s.at
            UNION ALL
            SELECT receipt.entry_id, receipt.patient_id, receipt.revision, NULL::text
            FROM intraoperative_receipt receipt
            WHERE s.source = 'read' AND s.object_type = 'intraoperative.receipt'
              AND s.capacity = 'laboratory' AND s.marked_use IS NULL
              AND s.operation = 'history' AND receipt.id = s.target AND receipt.voided
              AND receipt.patient_id = s.recorded_patient AND receipt.recorded_at <= s.at
            UNION ALL
            SELECT revision.entry_id, revision.patient_id, revision.revision, revision.activity
            FROM (
                SELECT r.entry_id, r.patient_id, r.revision, r.supersedes_id, r.recorded_by_id,
                       r.xmin AS written, r.reason,
                       CASE WHEN r.voided THEN 'intraoperative.voided'
                            WHEN r.revision = 1 THEN 'intraoperative.received'
                            ELSE 'intraoperative.corrected' END AS action,
                       CASE WHEN r.voided THEN 'Voided intraoperative consultation'
                            WHEN r.revision = 1 THEN 'Recorded intraoperative receipt'
                            ELSE 'Corrected intraoperative receipt' END AS activity,
                       jsonb_build_object('kind', r.kind, 'received_by', r.received_by_id,
                           'received_at', to_char(r.received_at AT TIME ZONE 'UTC',
                                                  'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"')) AS facts
                FROM intraoperative_receipt r
                WHERE s.object_type = 'intraoperative.receipt' AND r.id = s.target
                UNION ALL
                SELECT r.entry_id, receipt.patient_id, r.revision, r.supersedes_id,
                       r.recorded_by_id, r.xmin, r.reason,
                       CASE WHEN r.revision = 1 THEN 'intraoperative.reported'
                            ELSE 'intraoperative.report_corrected' END,
                       CASE WHEN r.revision = 1 THEN 'Recorded intraoperative preliminary result'
                            ELSE 'Corrected intraoperative preliminary result' END,
                       jsonb_build_object('receipt', r.receipt_id, 'call', r.call_id,
                           'preliminary', r.preliminary, 'deferred', r.deferred,
                           'blocks', ARRAY(SELECT block_id FROM intraoperative_material
                                           WHERE result_id = r.id AND block_id IS NOT NULL
                                           ORDER BY block_id),
                           'slides', ARRAY(SELECT slide_id FROM intraoperative_material
                                           WHERE result_id = r.id AND slide_id IS NOT NULL
                                           ORDER BY slide_id))
                FROM intraoperative_result r
                JOIN intraoperative_receipt receipt ON receipt.id = r.receipt_id
                WHERE s.object_type = 'intraoperative.result' AND r.id = s.target
                UNION ALL
                SELECT r.entry_id, receipt.patient_id, r.revision, r.supersedes_id,
                       r.recorded_by_id, r.xmin, r.reason,
                       CASE WHEN r.revision = 1 THEN 'intraoperative.correlated'
                            ELSE 'intraoperative.correlation_corrected' END,
                       CASE WHEN r.revision = 1 THEN 'Recorded intraoperative correlation'
                            ELSE 'Corrected intraoperative correlation' END,
                       jsonb_build_object('receipt', r.receipt_id, 'result', r.result_id,
                           'diagnosis_revision', r.diagnosis_revision_id, 'outcome', r.outcome)
                FROM intraoperative_correlation r
                JOIN intraoperative_receipt receipt ON receipt.id = r.receipt_id
                WHERE s.object_type = 'intraoperative.correlation' AND r.id = s.target
            ) revision
            WHERE s.source = 'change' AND revision.recorded_by_id = s.person_id
              AND revision.action = s.operation AND s.entry_id = (
                  SELECT CASE WHEN count(*) FILTER (WHERE same_write) = 1
                              THEN min(exact_id) FILTER (WHERE same_write)
                              WHEN count(*) = 1 THEN min(exact_id) END
                  FROM (
                      SELECT a.xmin = revision.written AS same_write,
                             CASE WHEN a.reason = revision.reason AND a.before = '{}'::jsonb
                                   AND a.after = revision.facts || jsonb_build_object(
                                       'entry', revision.entry_id, 'revision', revision.revision,
                                       'supersedes', revision.supersedes_id)
                                  THEN a.id::text END AS exact_id
                      FROM core_auditevent a
                      WHERE a.object_type = s.object_type AND a.object_id = s.object_id
                        AND a.actor_id = s.person_id AND a.action = s.operation
                  ) candidates
              )
        ) r
        JOIN intraoperative_entry e ON e.id = r.entry_id
    ) intraoperative ON TRUE
"""

# Changes to records that keep one case or one report version for good. Only changes: the
# pages of these workflows already record their reads against the case or its patient. A
# registry entry and a message follow their signed version. An order names its case only when
# it is accessioned, linked or unlinked, and can take another case later, or the same one again. A
# paper receipt belongs to the case it was matched to at that change: read both sides of the
# change from its audit entry, never the receipt's match today, and only a case the receipt's own
# kept changes name. A new match keeps the earlier case beside it, on the same row.
CASE_RECORDS = {
    "archive.loan": "archive_loan",
    "billing.billingdetails": "billing_billingdetails",
    "billing.chargeline": "billing_chargeline",
    "codes.codedvalue": "codes_codedvalue",
    "external_systems.caseidentifier": "external_systems_caseidentifier",
    "retention.retentionhold": "retention_retentionhold",
    "signout.secondreview": "signout_secondreview",
}
VERSION_RECORDS = {
    "outbound.outboundmessage": "outbound_outboundmessage",
    "reportable.queuedreport": "reportable_queuedreport",
}
KEPT = "\n        UNION ALL\n        ".join(
    f"SELECT {columns} FROM {table} kept WHERE s.object_type = '{label}' AND kept.id = s.target"
    for columns, tables in (
        ("kept.case_id, NULL::bigint AS earlier_case_id, NULL::bigint AS version_id", CASE_RECORDS),
        ("NULL, NULL, kept.version_id", VERSION_RECORDS),
    )
    for label, table in tables.items()
)
RECORDS = f"""
    LEFT JOIN LATERAL (
        {KEPT}
        UNION ALL
        SELECT loan.case_id, NULL, NULL
        FROM archive_loanitem lent JOIN archive_loan loan ON loan.id = lent.loan_id
        WHERE s.object_type = 'archive.loanitem' AND lent.id = s.target
        UNION ALL
        SELECT part.case_id, NULL, NULL
        FROM archive_filing filing
        LEFT JOIN histology_block block ON block.id = filing.block_id
        LEFT JOIN histology_slide slide ON slide.id = filing.slide_id
        JOIN cases_part part ON part.id = coalesce(block.part_id, slide.part_id)
        WHERE s.object_type = 'archive.filing' AND filing.id = s.target
        UNION ALL
        SELECT part.case_id, NULL, NULL
        FROM external_systems_slideimage image
        JOIN histology_slide slide ON slide.id = image.slide_id
        JOIN cases_part part ON part.id = slide.part_id
        WHERE s.object_type = 'external_systems.slideimage' AND image.id = s.target
        UNION ALL
        SELECT DISTINCT accession.case_id, NULL::bigint, NULL::bigint
        FROM portal_orders_orderaccession accession
        WHERE s.object_type = 'portal_orders.portalorder' AND accession.order_id = s.target
          AND accession.case_id = s.named_case
        UNION ALL
        SELECT coalesce(matched.after_id, matched.before_id),
               CASE WHEN matched.after_id <> matched.before_id THEN matched.before_id END, NULL
        FROM (
            SELECT max(change.case_id) FILTER (WHERE change.case_id = s.named_case) AS after_id,
                   max(change.case_id) FILTER (WHERE change.case_id = s.left_case) AS before_id
            FROM outages_paperreceiptchange change
            WHERE s.object_type = 'outages.paperreceipt' AND change.receipt_id = s.target
        ) matched
        WHERE coalesce(matched.after_id, matched.before_id) IS NOT NULL
    ) record ON s.source = 'change'
"""

# A disposal and a charge export cover the cases of the items and lines they took, which never
# change. They stay one row: the laboratory's list counts the cases (COVERED below), and a
# patient's report names only that patient's.
COVERING_RECORDS = {
    "archive.disposal": """SELECT part.case_id
            FROM archive_disposalitem item
            LEFT JOIN histology_block block ON block.id = item.block_id
            LEFT JOIN histology_slide slide ON slide.id = item.slide_id
            JOIN cases_part part ON part.id = coalesce(block.part_id, slide.part_id)
            WHERE l.object_type = 'archive.disposal' AND item.disposal_id = l.target""",
    "billing.chargeexport": """SELECT line.case_id FROM billing_chargeline line
            WHERE l.object_type = 'billing.chargeexport' AND line.export_id = l.target""",
}
COVERING = ", ".join(f"'{label}'" for label in COVERING_RECORDS)
HELD = " UNION ALL ".join(COVERING_RECORDS.values())

# Walk only a target's immutable relationships to its case. Follow each attachment through
# its actual owner, a contact through its one subject and a label issue through its item.
# A scan belongs to the selected case (the resolved case for a general lookup). A mismatch
# shown from another case leaves a separate read of that case under the same request ID.
# Custody follows the resolved case only. A lookup or mismatch can observe an item before
# a patient move but have its audit inserted afterward. Use the observation's database
# time for this link, leaving the audit time for display, paging and older lookups.
# A run scan follows the expected cassette or slide, even on a mismatch. Starting or
# ending a processing run covers its entire roster and has no single case.
# A stain run writes a result event per counted case. Validate the event's case key
# against the actual members without multiplying rows for several slides of one case.
# A case number stays fixed. The case's patient can change. An identifier can transfer many
# times. Its changes name the actual patient or merge. For an older read without that key,
# only a read written before the first transfer can reliably name the original patient.
# Match the first transfer in lock order, once, so repeated transfers never multiply a row.
# Markers use the immutable revision's case and patient at recording. Match the same
# audit evidence as signout_marker_audited. Prefer the transaction match if duplicates
# exist. After a logical restore, which can replace xmin, a sole exact match still binds.
LINKS = f"""
, files AS (
    SELECT id, owner_type, {_id("owner_id")} AS owner, uploaded_by_id, uploaded_at,
           withdrawn_by_id, withdrawn_at, xmin AS written
    FROM attachments_attachment
), linked AS (
    SELECT s.*, u.id AS use_id,
           s.source = 'change' AND s.object_type IN ({COVERING}) AS covers,
           coalesce(u.started_at, consultation_change.recorded_at,
                    CASE WHEN s.operation = 'custody.recorded' THEN custody.occurred_at
                         WHEN s.operation = 'stations.scanned' AND scan.station = 'lookup'
                         THEN (SELECT occurred_at FROM custody_custodyevent WHERE scan_id = scan.id)
                    END,
                    s.at) AS link_at,
           r.id IS NOT NULL AS signed_case,
           s.source = 'change' AND s.operation IN ('case.copy_added', 'case.copy_withdrawn')
             AS copy_change,
           first_move.event_id IS NOT NULL AS identifier_history,
           CASE WHEN s.operation = 'patient_identifier.retired_by_merge'
                THEN transfer.kept_id
                ELSE coalesce(transfer.merged_id, nullif(rel.prior_patient_id, rel.case_patient_id),
                              correlation.peer_patient_id)
           END AS counterpart_id,
           rel.prior_id AS prior_case_id,
           coalesce(correlation.peer_case_id, record.earlier_case_id) AS peer_case_id,
           record.earlier_case_id,
           coalesce(rescreen.activity, correlation.activity, consultation_change.activity,
                    intraoperative.activity)
               AS change_activity,
           intraoperative.number AS consultation_number,
           intraoperative.revision AS consultation_revision,
           coalesce(consultation_change.accession, false) AS consultation_accession,
           consultation_change.case_sequence AS consultation_case_sequence,
           coalesce(ordinary.recorded_patient,
                    CASE WHEN s.object_type = 'patients.patient' THEN s.target END,
                    u.patient_at_start_id, p.patient_id, rel.case_patient_id,
                    work_step.patient_id, work_order.patient_id, marker.patient_id,
                    referral.patient_id, cytology.patient_id, rescreen.patient_id,
                    correlation.trigger_patient_id,
                    consultation_read.patient_id, consultation_change.patient_id,
                    intraoperative.patient_id,
                    CASE WHEN s.operation = 'patient_identifier.moved_by_merge'
                           THEN transfer.kept_id
                         WHEN s.operation = 'patient_identifier.retired_by_merge'
                           THEN transfer.merged_id
                         WHEN first_move.event_id IS NULL THEN i.patient_id
                         WHEN s.at < first_move.recorded_at THEN first_move.merged_id
                    END) AS direct_patient,
           coalesce(CASE WHEN s.object_type = 'cases.case' AND paired_source.id IS NULL
                         THEN s.target END,
                    consultation_read.case_id, consultation_change.case_id, intraoperative.case_id,
                    u.case_id, part.case_id, deficiency.case_id, oral.case_id,
                    scan.case_id, inventory.case_id, referral.case_id,
                    CASE WHEN shipment.id IS NULL AND outside_sent.id IS NULL
                         THEN custody.case_id END,
                    cassette.case_id, embedding.case_id, stain_slide.case_id,
                    CASE WHEN stain_result.id IS NOT NULL THEN s.result_case END,
                    work_order.case_id, marker.case_id, cytology.case_id, rescreen.case_id,
                    correlation.trigger_case_id,
                    back.case_id, a.case_id, d.case_id, rel.case_id, r.case_id, record.case_id,
                    CASE WHEN f.owner_type = 'cases.case' THEN f.owner END) AS case_id
    FROM selected s
    LEFT JOIN {_table(PatientIdentifier)} i
      ON s.object_type = 'patients.patientidentifier' AND i.id = s.target
    LEFT JOIN {_table(PatientMerge)} transfer ON transfer.id = s.transfer
    LEFT JOIN LATERAL (
        SELECT event.id AS event_id, m.merged_id, m.recorded_at
        FROM core_auditevent event
        LEFT JOIN {_table(PatientMerge)} m ON m.id = {_id("event.after ->> 'merge'")}
        WHERE i.id IS NOT NULL AND s.recorded_patient IS NULL AND s.transfer IS NULL
          AND event.object_type = 'patients.patientidentifier' AND event.object_id = s.object_id
          AND event.action = 'patient_identifier.moved_by_merge'
        ORDER BY m.id NULLS FIRST LIMIT 1
    ) first_move ON TRUE
    LEFT JOIN {_table(PatientCorrection)} p
      ON s.object_type = 'patients.patientcorrection' AND p.id = s.target
    LEFT JOIN files f
      ON s.object_type = 'attachments.attachment' AND f.id = s.target
    -- A known original requires a matching receipt and cannot use emergency access.
    -- An older file read still has its own evidence even if its file no longer resolves.
    -- Cytology pages record reads against the case, never a cytology revision.
    LEFT JOIN LATERAL (
        SELECT s.recorded_patient, s.marked_use
        WHERE NOT starts_with(s.object_type, 'referrals.')
          AND NOT starts_with(s.object_type, 'cytology.')
          AND NOT starts_with(s.object_type, 'consultations.')
          AND NOT starts_with(s.object_type, 'intraoperative.')
          AND NOT starts_with(s.operation, 'cytology.')
          AND NOT starts_with(s.operation, 'intraoperative.')
          AND f.owner_type IS DISTINCT FROM 'referrals.source'
    ) ordinary ON TRUE
    LEFT JOIN emergency_emergencyuse u
      ON u.id = CASE WHEN s.object_type = 'emergency.emergencyuse' THEN s.target
                     ELSE ordinary.marked_use END
     AND (s.source <> 'read' OR u.user_id = s.person_id)
    LEFT JOIN requisitions_contact contact
      ON s.object_type = 'requisitions.contact' AND contact.id = s.target
    LEFT JOIN requisitions_decision decision
      ON s.object_type = 'requisitions.decision' AND decision.id = s.target
    LEFT JOIN requisitions_deficiency deficiency
      ON deficiency.id = coalesce(CASE WHEN s.object_type = 'requisitions.deficiency'
                                       THEN s.target END,
                                  contact.deficiency_id, decision.deficiency_id)
    LEFT JOIN requisitions_oralrequest oral
      ON oral.id = CASE WHEN s.object_type = 'requisitions.oralrequest' THEN s.target
                        WHEN f.owner_type = 'requisitions.oralrequest' THEN f.owner
                        ELSE contact.oral_request_id END
    LEFT JOIN requisitions_rejectedpart rejected
      ON s.object_type = 'requisitions.rejectedpart' AND rejected.id = s.target
    LEFT JOIN stations_scan scan
      ON s.object_type = 'stations.scan' AND scan.id = s.target
    LEFT JOIN stations_inventory inventory
      ON s.object_type = 'stations.inventory' AND inventory.id = s.target
    LEFT JOIN custody_custodyevent custody
      ON s.object_type = 'custody.custodyevent' AND custody.id = s.target
    {REFERRALS}
    {CYTOLOGY}
    {RESCREENING}
    {CORRELATION}
    {CONSULTATIONS}
    {INTRAOPERATIVE}
    {RECORDS}
    LEFT JOIN processing_attempt attempt
      ON s.object_type = 'processing.attempt' AND attempt.id = s.target
    LEFT JOIN processing_member member
      ON s.object_type = 'processing.member' AND member.id = s.target
    LEFT JOIN processing_expected cassette
      ON cassette.id = coalesce(attempt.expected_id, member.expected_id,
                                CASE WHEN s.object_type = 'processing.expected' THEN s.target END)
    LEFT JOIN processing_embedding embedding
      ON s.object_type = 'processing.embedding' AND embedding.id = s.target
    LEFT JOIN stain_runs_attempt stain_attempt
      ON s.object_type = 'stain_runs.attempt' AND stain_attempt.id = s.target
    LEFT JOIN stain_runs_member stain_member
      ON s.object_type = 'stain_runs.member' AND stain_member.id = s.target
    LEFT JOIN stain_runs_expected stain_slide
      ON stain_slide.id = coalesce(stain_attempt.expected_id, stain_member.expected_id,
                                   CASE WHEN s.object_type = 'stain_runs.expected'
                                        THEN s.target END)
    LEFT JOIN stain_runs_result stain_result
      ON stain_result.id = s.target AND s.result_case IS NOT NULL
     AND (s.operation = 'stain_runs.abandoned') = (stain_result.outcome = 'abandoned')
     AND EXISTS (
         SELECT 1 FROM stain_runs_expected e JOIN stain_runs_member m ON m.expected_id = e.id
         WHERE e.run_id = stain_result.run_id AND e.case_id = s.result_case
     )
    -- A request and its later steps can belong to different patients. Resolve
    -- each from the key recorded at that step, never from today's case owner.
    LEFT JOIN further_work_event work_step
      ON s.source = 'change' AND s.object_type = 'further_work.event'
     AND work_step.id = s.target AND work_step.actor_id = s.person_id
     AND s.operation = 'further_work.' || work_step.kind
    LEFT JOIN further_work_order work_order
      ON work_order.id = coalesce(work_step.order_id,
          CASE WHEN s.source = 'change' AND s.object_type = 'further_work.order'
                AND s.operation = 'further_work.ordered' THEN s.target END)
     AND (work_step.id IS NOT NULL OR work_order.ordered_by_id = s.person_id)
    LEFT JOIN signout_markerresultrevision marker
      ON s.source = 'change' AND s.object_type = 'signout.markerresultrevision'
     AND marker.id = s.target AND marker.recorded_by_id = s.person_id
     AND s.operation = CASE WHEN marker.withdrawn THEN 'marker.withdrawn'
                            WHEN marker.number = 1 THEN 'marker.recorded'
                            ELSE 'marker.changed' END
     AND s.entry_id = (
         SELECT CASE WHEN count(*) FILTER (WHERE a.xmin = marker.xmin) = 1
                     THEN min(a.id::text) FILTER (WHERE a.xmin = marker.xmin)
                     WHEN count(*) = 1 THEN min(a.id::text) END
         FROM core_auditevent a
         WHERE a.object_type = s.object_type AND a.object_id = s.object_id
           AND a.actor_id = s.person_id AND a.action = s.operation AND a.reason = marker.reason
           AND a.before = '{{}}'::jsonb AND a.after = jsonb_build_object(
             'case', marker.case_id, 'part', marker.part_id, 'slide', marker.slide_id,
             'completion', marker.completion_id, 'assignment', marker.assignment_id,
             'target', marker.target_id, 'stain_revision', marker.stain_revision_id,
             'case_sequence', marker.case_sequence, 'number', marker.number,
             'previous', marker.previous_id, 'withdrawn', marker.withdrawn,
             'choice_revision', marker.choice_revision_id, 'narrative', marker.narrative,
             'intensity', marker.intensity, 'intensity_unit', marker.intensity_unit,
             'proportion', marker.proportion, 'proportion_unit', marker.proportion_unit
           )
     )
    LEFT JOIN labels_labelissue issue
      ON s.object_type = 'labels.labelissue' AND issue.id = s.target
    LEFT JOIN histology_grossing g
      ON g.id = CASE WHEN s.object_type = 'histology.grossing' THEN s.target
                     WHEN f.owner_type = 'histology.grossing' THEN f.owner END
    LEFT JOIN histology_block b
      ON b.id = CASE WHEN s.object_type = 'histology.block' THEN s.target ELSE issue.block_id END
    LEFT JOIN histology_slide sl
      ON sl.id = CASE WHEN s.object_type = 'histology.slide' THEN s.target ELSE issue.slide_id END
    LEFT JOIN clinical_clinicalresult test_result
      ON s.object_type = 'clinical.clinicalresult' AND test_result.id = s.target
    LEFT JOIN clinical_clinicalorder test_order
      ON test_order.id = CASE WHEN s.object_type = 'clinical.clinicalorder' THEN s.target
                              ELSE test_result.order_id END
    LEFT JOIN cases_part part
      ON part.id = coalesce(CASE WHEN s.object_type = 'cases.part' THEN s.target END,
                            test_order.part_id,
                            g.part_id, b.part_id, sl.part_id, rejected.part_id, issue.part_id)
    LEFT JOIN histology_sendback back ON s.object_type = 'histology.sendback' AND back.id = s.target
    LEFT JOIN signout_assignment a ON s.object_type = 'signout.assignment' AND a.id = s.target
    LEFT JOIN signout_diagnosis d ON s.object_type = 'signout.diagnosis' AND d.id = s.target
    LEFT JOIN {_table(PreviousCaseRelation)} rel
      ON s.object_type = 'signout.previouscaserelation' AND rel.id = s.target
    LEFT JOIN reports_amendmentdraft draft
      ON s.object_type = 'reports.amendmentdraft' AND draft.id = s.target
    LEFT JOIN reports_reportversion v
      ON v.id = CASE WHEN s.object_type = 'reports.reportversion' THEN s.target
                     ELSE coalesce(draft.target_id, record.version_id) END
    LEFT JOIN reports_report r
      ON r.id = coalesce(v.report_id, CASE WHEN s.object_type = 'reports.report' THEN s.target END)
)
"""


# The earlier match of a paper receipt and each case of a disposal or an export are dated the
# same way, one case at a time (_patient_then). In a patient's report start from the patient's
# few cases, however many the change covers.
def _patient_then(case):
    """The patient `case` had at the change, or none when a move has exactly its time."""
    return f"""
        SELECT CASE WHEN earlier.recorded_at = l.link_at THEN NULL
                    ELSE coalesce(later.from_patient_id, earlier.to_patient_id, {case}.patient_id)
               END AS patient_id,
               earlier.recorded_at IS NOT NULL OR later.recorded_at IS NOT NULL AS inferred
        FROM (SELECT 1) one
        LEFT JOIN LATERAL (
            SELECT recorded_at, to_patient_id FROM cases_casecorrection
            WHERE case_id = {case}.id AND kind = 'move' AND recorded_at <= l.link_at
            ORDER BY sequence DESC LIMIT 1
        ) earlier ON TRUE
        LEFT JOIN LATERAL (
            SELECT recorded_at, from_patient_id FROM cases_casecorrection
            WHERE case_id = {case}.id AND kind = 'move' AND recorded_at > l.link_at
            ORDER BY sequence LIMIT 1
        ) later ON TRUE"""


COVERED = f"""
    LEFT JOIN LATERAL (
        SELECT nullif(count(DISTINCT held.case_id), 0) AS total
        FROM ({HELD}) held
    ) covered ON %(patient)s::bigint IS NULL AND l.covers
    LEFT JOIN LATERAL (
        SELECT array_agg(own.id ORDER BY own.number) AS ids,
               array_agg(own.number ORDER BY own.number) AS numbers,
               array_agg(own.is_demonstration ORDER BY own.number) AS demos,
               bool_or(own.inferred) AS inferred
        FROM (
            SELECT kept.id, kept.number, kept.is_demonstration, dated.inferred
            FROM cases_case kept
            JOIN LATERAL ({_patient_then("kept")}) dated ON dated.patient_id = %(patient)s
            WHERE kept.id IN (SELECT id FROM patient_cases)
              AND kept.id IN ({HELD})
        ) own
    ) own_cases ON %(patient)s::bigint IS NOT NULL AND l.covers
"""


# The database timestamps an ordinary read when its answer is written. An older read dated
# after a move may have been drawn before that move: leave its patient unknown. A change
# recorded at exactly a move's time is ambiguous too. Move events have the correction's key
# and belong to both patients. A withdrawal may be recorded after a move, so both copy
# changes use the original selection's patient or stay unknown if it cannot be matched.
# A call log entry carries the patient at recording even if a move ties its time.
# A missing or mismatched entry never falls back to the case's current patient.
# An emergency use and its end share the start's patient. A report cannot predate sign-out,
# which closes the case to moves: it can safely follow the signed case even if the case moved
# before signing. Other temporal links are labeled.
ATTRIBUTION = f"""
, patient_cases AS MATERIALIZED (
    SELECT id FROM cases_case WHERE patient_id = %(patient)s
    UNION
    SELECT case_id FROM cases_casecorrection
    WHERE kind = 'move' AND %(patient)s IN (from_patient_id, to_patient_id)
)
, attributed AS (
    SELECT l.*, c.number AS case_number, c.is_demonstration AS demo_case,
           prior.number AS prior_case_number, prior.is_demonstration AS prior_demo_case,
           peer.number AS peer_case_number, peer.is_demonstration AS peer_demo_case,
           coalesce(moved.from_patient_id, l.counterpart_id, earlier_match.patient_id) AS other_id,
           covered.total AS covered_total,
           own_cases.ids AS covered_ids, own_cases.numbers AS covered_numbers,
           own_cases.demos AS covered_demos,
           CASE WHEN own_cases.ids IS NOT NULL THEN %(patient)s::bigint
                WHEN l.operation = 'case.moved' THEN moved.to_patient_id
                WHEN l.copy_change THEN recipient.patient_id
                WHEN l.call_kind IS NOT NULL THEN logged.patient_id
                WHEN l.direct_patient IS NOT NULL THEN l.direct_patient
                WHEN l.signed_case THEN c.patient_id
                WHEN preceding.recorded_at = l.link_at
                     AND l.consultation_case_sequence IS NULL THEN NULL
                WHEN l.source = 'read' AND l.use_id IS NULL
                     AND preceding.recorded_at IS NOT NULL THEN NULL
                ELSE coalesce(following.from_patient_id, preceding.to_patient_id, c.patient_id)
           END AS patient_id,
           (l.identifier_history OR
             (l.direct_patient IS NULL AND NOT l.signed_case AND moved.id IS NULL
              AND l.call_kind IS NULL AND
              (preceding.recorded_at IS NOT NULL OR following.recorded_at IS NOT NULL))
             OR coalesce(own_cases.inferred, false)) AS inferred,
           earlier_match.inferred AS earlier_inferred
    FROM linked l
    LEFT JOIN cases_case c ON c.id = l.case_id
    LEFT JOIN cases_case prior ON prior.id = l.prior_case_id
    LEFT JOIN cases_case peer ON peer.id = l.peer_case_id
    LEFT JOIN reports_copyrecipient recipient
      ON recipient.id = l.recipient AND recipient.case_id = c.id
    LEFT JOIN reports_callentry logged
      ON logged.id = l.call_entry AND logged.case_id = c.id
     AND logged.kind = l.call_kind AND logged.recorded_by_id = l.person_id
    LEFT JOIN cases_casecorrection moved
      ON moved.case_id = c.id AND moved.kind = 'move' AND moved.id = l.correction
    LEFT JOIN LATERAL (
        SELECT recorded_at, to_patient_id FROM cases_casecorrection
        WHERE case_id = c.id AND kind = 'move' AND NOT l.consultation_accession
          AND CASE WHEN l.consultation_case_sequence IS NOT NULL
                   THEN sequence < l.consultation_case_sequence
                   ELSE recorded_at <= l.link_at END
        ORDER BY sequence DESC LIMIT 1
    ) preceding ON l.direct_patient IS NULL AND NOT l.copy_change AND l.call_kind IS NULL
    LEFT JOIN LATERAL (
        SELECT recorded_at, from_patient_id FROM cases_casecorrection
        WHERE case_id = c.id AND kind = 'move'
          AND CASE WHEN l.consultation_accession THEN true
                   WHEN l.consultation_case_sequence IS NOT NULL
                   THEN sequence > l.consultation_case_sequence
                   ELSE recorded_at > l.link_at END
        ORDER BY sequence LIMIT 1
    ) following ON l.direct_patient IS NULL AND NOT l.copy_change AND l.call_kind IS NULL
    LEFT JOIN LATERAL ({_patient_then("peer")}) earlier_match ON l.earlier_case_id IS NOT NULL
    {COVERED}
)
"""

PATIENT = " WHERE patient_id = %(patient)s OR other_id = %(patient)s"
ORDER = {
    "time": " ORDER BY at, source, serial, entry_id",
    "-time": " ORDER BY at DESC, source, serial DESC, entry_id DESC",
}
LIMIT = " LIMIT %(limit)s OFFSET %(offset)s"


def _params(scope, keys=None):
    # Rechecking a selection uses each source's indexed primary key. Empty lists exclude
    # that source entirely. None means an ordinary initial page rather than specific keys.
    selected = {source: [] for source in SOURCES}
    for key in keys or ():
        source, entry_id = key.split(":", 1)
        selected[source].append(entry_id)
    first, last = (
        date.fromisoformat(scope[k]) if k in scope else None for k in ("date_from", "date_to")
    )
    upper = scope.get("snapshot", {})
    changes = selected["change"] if keys is not None else None
    if upper and not upper["change"]:
        changes = []
    return {
        "source": scope.get("source"),
        "person": scope.get("person"),
        "patient": scope.get("patient"),
        "type": scope.get("record_type"),
        "record": scope.get("record"),
        "kind": scope.get("kind"),
        "start": day_start(first) if first and first != date.min else None,
        "end": day_start(last + timedelta(days=1)) if last and last != date.max else None,
        "read_ids": selected["read"] if keys is not None else None,
        "change_ids": changes,
        "use_ids": selected["emergency"] if keys is not None else None,
        "last_read": upper.get("read"),
        "last_change": upper.get("change"),
        "last_use": upper.get("use"),
    }


@contextmanager
def _cursor():
    """A cursor whose query PostgreSQL does not compile first. The query joins every kind of
    record, so its estimated cost passes the compiler's thresholds for a handful of entries,
    and compiling it can take longer than the request may."""
    with transaction.atomic(savepoint=False), connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = off")
        yield cursor


def count(reader, scope):
    return count_and_snapshot(reader, scope)[0]


# The same reading supplies the count and three unfiltered upper bounds. Filtering
# can then change without admitting the visits that paging this report records.
# Reads and uses have serial keys, including uses dated in the past. Changes have
# UUIDs and an indexed, server-assigned creation time. An empty source stays empty.
BOUNDS = """
    , (SELECT coalesce(max(id), 0) FROM core_accessrecord)
    , (SELECT max(occurred_at) FROM core_auditevent)
    , (SELECT coalesce(max(id), 0) FROM emergency_emergencyuse)
    , statement_timestamp()
"""


def count_and_snapshot(reader, scope):
    require_reviewer(reader)
    extra = "" if "snapshot" in scope else BOUNDS
    query = ENTRIES + ", selected AS (SELECT * FROM filtered)"
    if "patient" in scope:
        query += LINKS + ATTRIBUTION + " SELECT COUNT(*)" + extra + " FROM attributed" + PATIENT
    else:
        query += " SELECT COUNT(*)" + extra + " FROM selected"
    with _cursor() as cursor:
        cursor.execute(query, _params(scope))
        result = cursor.fetchone()
    if not extra:
        return result[0], scope["snapshot"]
    total, read, change, use, started = result
    return total, {
        "read": read,
        "change": change.isoformat() if change else None,
        "use": use,
        "started": started.isoformat(),
    }


def rows(reader, scope, *, keys=None):
    """A page or the same specific keys again at signing. Only the patient report needs
    attribution before paging. All SQL fragments are fixed, including the sort choices."""
    require_reviewer(reader)
    params = _params(scope, keys)
    params["limit"] = scope["per_page"]
    params["offset"] = 0 if keys else (scope["page"] - 1) * params["limit"]
    order = ORDER[scope["sort"]]
    if "patient" in scope:
        query = (
            ENTRIES
            + ", selected AS (SELECT * FROM filtered)"
            + LINKS
            + ATTRIBUTION
            + " SELECT * FROM attributed"
            + PATIENT
            + order
            + LIMIT
        )
    else:
        query = (
            ENTRIES
            + ", selected AS MATERIALIZED (SELECT * FROM filtered"
            + order
            + LIMIT
            + ")"
            + LINKS
            + ATTRIBUTION
            + " SELECT * FROM attributed"
            + order
        )
    with _cursor() as cursor:
        cursor.execute(query, params)
        columns = [item.name for item in cursor.description]
        return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
