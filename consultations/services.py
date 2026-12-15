"""Reasoned corrections of the outside transcription, and single-value reveals.

Original receipt is part of cases.services.accession_receipt. Corrections use
the same actor, directory and case lock order, and check the exact version seen.
Both correction triggers need the writer FOR SHARE NOWAIT, so take that lock
before any directory or case row.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from accounts.models import User
from cases import corrections
from cases.models import Case
from cases.selectors import case_records
from cases.services import _pk, _read_committed, lock_case_parts
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation
from core import access, reveal_confirmation
from core.models import AccessKind
from core.patient_information import may_view
from custody.material import valid_id
from jobs.locks import share_lock

from . import intake, selectors
from .intake import ItemError as ItemError
from .models import PROTECTED_FIELDS, ReceiptLine, ReceiptRevision
from .permissions import require_corrector


def _hold_party(actor, source, party):
    client_id = source.client_id
    if client_id != party["client_id"]:
        raise ValidationError("A consultation keeps its original referring laboratory.")
    share_lock(Client, [client_id])
    share_lock(ClientSite, [source.site_id, party["site_id"]])
    share_lock(Clinician, [source.clinician_id, party["clinician_id"]])
    links = ClinicianAffiliation.objects.filter(
        client_id=client_id, clinician_id=party["clinician_id"]
    ).values_list("pk", flat=True)
    share_lock(ClinicianAffiliation, links)
    intake.check_party(actor, party, client_id, party["site_id"], party["clinician_id"])


@sensitive_variables()
@transaction.atomic
def correct_source(*, actor, case_id, shown, reason, reference, diagnosis, party):
    """Keep the current case and the outside source in agreement, also on a site change."""
    require_corrector(actor)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    party = intake.party_keys(party)
    reason = corrections._reason(reason)
    reference = intake.outside_number(reference)
    diagnosis = intake.diagnosis_text(diagnosis)
    with holding(actor) as current:
        share_lock(User, [actor.pk])
        require_corrector(current)
        prior = selectors.latest_source(current, case_id)
        if prior is None:
            raise ValidationError(selectors.REVIEW_AGAIN)
        _hold_party(current, prior, party)
        case = corrections._held_case(current, case_id)
        selectors.check_correction(current, shown, case.pk)
        before = corrections._case_values(case)
        case.site_id = party["site_id"]
        case.ordering_clinician_id = party["clinician_id"]
        case.submitter_reference = reference
        after = corrections._case_values(case)
        changes = [key for key in after if after[key] != before[key]]
        correction = None
        if changes:
            correction = corrections._save_details(current, case, before, after, changes, reason)
        elif diagnosis == prior.diagnosis and party["affiliation_id"] == prior.affiliation_id:
            raise ValidationError(corrections.NOTHING_CHANGED)
        return intake.save_source(
            current, case, party, diagnosis, prior=prior, reason=reason, correction=correction
        )


@sensitive_variables()
@transaction.atomic
def correct_receipt(
    *, actor, case_id, line_id, shown, reason, designation, marking, unmarked, description
):
    """Replace the transcription, leaving the received object and placement untouched."""
    require_corrector(actor, receipt=True)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    line_id = _pk(line_id, ReceiptLine, "line")
    reason = corrections._reason(reason)
    words = intake.transcription(
        dict(designation=designation, marking=marking, unmarked=unmarked, description=description)
    )
    with holding(actor) as current:
        share_lock(User, [actor.pk])
        require_corrector(current, receipt=True)
        lock_case_parts(actor=current, case_id=case_id)
        selectors.check_correction(current, shown, case_id, line_id)
        line = ReceiptLine.objects.get(pk=line_id, consultation_id=case_id)
        prior = ReceiptRevision.objects.filter(line=line).latest("sequence")
        if all(getattr(prior, key) == value for key, value in words.items()):
            raise ValidationError(corrections.NOTHING_CHANGED)
        row = intake.save_transcription(current, line, words, prior=prior, reason=reason)
        return ReceiptRevision.objects.defer(*PROTECTED_FIELDS).get(pk=row.pk)


@sensitive_variables()
@transaction.atomic
def reveal_receipt(*, request, case_id, revision_id, field):
    """Return one outside value, or None if the view must ask for confirmation."""
    with holding(request.user) as current:
        if not current or not may_view(current):
            raise PermissionDenied
        if field not in PROTECTED_FIELDS or not valid_id(case_id) or not valid_id(revision_id):
            raise ReceiptRevision.DoesNotExist
        revisions = ReceiptRevision.objects.filter(
            line__consultation_id=case_id, line__consultation_id__in=case_records(current)
        )
        if not reveal_confirmation.may_reveal(request):
            return None
        row = revisions.values(field, "line__consultation__case__patient_id").get(pk=revision_id)
        access.note(
            request,
            AccessKind.REVEALED,
            target=ReceiptRevision(pk=revision_id),
            patient_id=row["line__consultation__case__patient_id"],
        )
        return row[field]
