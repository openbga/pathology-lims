"""Scoped consultation reads for callers already responsible for recording displayed access.

Supply the account from the page reading or mutation. Use the full inventory
for return obligations and a separate, active view for ongoing work.
"""

import json

from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import F, OuterRef, Q, Subquery
from django.utils.crypto import salted_hmac

from cases.corrections import EVIDENCE_MAX_AGE
from cases.permissions import require_accessioner
from cases.selectors import case_records, readable_cases
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, OrganizationType
from custody.models import LocationKind, LocationRevision
from requisitions.status import issue_sequence

from .models import Consultation, ReceiptLine, ReceiptRevision, SourceRevision
from .permissions import require_corrector

PARTY_SALT = "consultations.party"
CORRECTION_SALT = "consultations.correction"
REVIEW_PARTY = "Review the current referring laboratory, site and pathologist."
REVIEW_AGAIN = "The consultation changed. Review the current record before correcting it."


def referring_clients(user):
    require_accessioner(user)
    return Client.objects.filter(is_active=True, organization_type=OrganizationType.REFERRING_LAB)


def _affiliations(user, client_id, site_id):
    clients = referring_clients(user)
    if site_id is not None:
        clients = clients.filter(sites__pk=site_id, sites__is_active=True)
    return ClinicianAffiliation.objects.filter(
        Q(site_id=site_id) | Q(site=None),
        client_id=client_id,
        client__in=clients,
        is_active=True,
        clinician__is_active=True,
    )


def referring_clinicians(user, client_id, site_id=None):
    return Clinician.objects.filter(
        pk__in=_affiliations(user, client_id, site_id).values("clinician_id")
    ).order_by("family_name", "given_names", "pk")


def source_party(user, client_id, site_id, clinician_id):
    """Prefer the exact site link, then one covering the whole organization.

    Read the site's revision even for a whole-organization link. The submitted
    site remains the scope of this order in either case.
    """
    sites = ClientSite.objects.filter(pk=site_id, client_id=client_id, is_active=True)
    row = (
        _affiliations(user, client_id, site_id)
        .filter(clinician_id=clinician_id)
        .order_by(F("site_id").asc(nulls_last=True), "pk")
        .values(
            "client_id",
            "clinician_id",
            affiliation_id=F("pk"),
            client_revision=F("client__revision"),
            site_revision=Subquery(sites.values("revision")),
            clinician_revision=F("clinician__revision"),
            affiliation_revision=F("revision"),
        )
        .first()
    )
    return {**row, "site_id": site_id} if row else None


def party_evidence(user, client_id, site_id, clinician_id):
    """Issue with the party the accessioner reviews before submission."""
    party = source_party(user, client_id, site_id, clinician_id)
    if party is None:
        raise ValidationError({"ordering_clinician": REVIEW_PARTY})
    return signing.dumps([user.pk, party], salt=PARTY_SALT)


def read_party(user, token):
    require_accessioner(user)
    if not isinstance(token, str):
        raise ValidationError({"ordering_clinician": REVIEW_PARTY})
    try:
        actor_id, party = signing.loads(token, salt=PARTY_SALT, max_age=EVIDENCE_MAX_AGE)
    except signing.BadSignature, TypeError, ValueError:
        raise ValidationError({"ordering_clinician": REVIEW_PARTY}) from None
    if actor_id != user.pk:
        raise ValidationError({"ordering_clinician": REVIEW_PARTY})
    return party


def intake_locations(user):
    require_accessioner(user)
    return (
        LocationRevision.objects.filter(is_active=True, revision=F("location__revision"))
        .exclude(kind=LocationKind.EXTERNAL)
        .order_by("name", "pk")
    )


def is_consultation(user, case_id):
    return Consultation.objects.filter(case__in=case_records(user), pk=case_id).exists()


def source_revisions(user, case_id):
    """Revision numbers and wording are historical. Names belong to today's directory."""
    return (
        SourceRevision.objects.filter(
            consultation_id=case_id, consultation_id__in=case_records(user)
        )
        .select_related("client", "site", "clinician", "actor", "affiliation")
        .defer("submission_digest")
        .order_by("sequence")
    )


def latest_source(user, case_id):
    return source_revisions(user, case_id).last()


def receipt_lines(user, case_id, *, active=False):
    scope = readable_cases(user) if active else case_records(user)
    lines = ReceiptLine.objects.filter(consultation_id=case_id, consultation_id__in=scope)
    if active:
        lines = lines.filter(
            part__rejection__isnull=True,
            block__withdrawn_at=None,
            slide__rejected_at=None,
            slide__block__withdrawn_at=None,
        )
    latest = ReceiptRevision.objects.filter(line_id=OuterRef("pk")).order_by("-sequence")
    return (
        lines.select_related("part__case", "block", "slide__block", "placement__destination")
        .defer("part__container_label", "part__case__age_value", "part__case__age_unit")
        .annotate(
            revision_id=Subquery(latest.values("pk")[:1]),
            revision_sequence=Subquery(latest.values("sequence")[:1]),
            unmarked=Subquery(latest.values("unmarked")[:1]),
        )
        .order_by("sequence")
    )


def receipt_revisions(user, case_id, line_id):
    """Metadata for each version. A separate request reveals a single marked value."""
    return (
        ReceiptRevision.objects.filter(
            line_id=line_id,
            line__consultation_id=case_id,
            line__consultation_id__in=case_records(user),
        )
        .order_by("sequence")
        .values("pk", "line_id", "sequence", "unmarked", "actor_id", "recorded_at", "reason")
    )


def intake_evidence(user, case_id):
    """Immutable version keys for a claim, including a correction subsequently undone."""
    source = source_revisions(user, case_id).values_list("pk", flat=True).last()
    if source is None:
        return None
    return source, tuple(receipt_lines(user, case_id).values_list("pk", "revision_id"))


def _correction_state(user, case_id, line_id):
    require_corrector(user, receipt=line_id is not None)
    case = case_records(user).filter(pk=case_id).values_list("revision", "patient_id").first()
    if not case:
        raise ValidationError(REVIEW_AGAIN)
    source = source_revisions(user, case_id).values_list("pk", flat=True).last()
    lines = list(
        receipt_lines(user, case_id).values_list(
            "pk", "revision_id", "part__revision", "block__revision", "slide__revision"
        )
    )
    if not source or (line_id is not None and not any(row[0] == line_id for row in lines)):
        raise ValidationError(REVIEW_AGAIN)
    facts = (user.pk, case_id, case, line_id, source, lines, issue_sequence(case_id))
    return salted_hmac(CORRECTION_SALT, json.dumps(facts), algorithm="sha256").hexdigest()


def correction_evidence(user, case_id, *, line_id=None):
    return signing.dumps(_correction_state(user, case_id, line_id), salt=CORRECTION_SALT)


def check_correction(user, shown, case_id, line_id=None):
    if not isinstance(shown, str):
        raise ValidationError(REVIEW_AGAIN)
    try:
        original = signing.loads(shown, salt=CORRECTION_SALT, max_age=EVIDENCE_MAX_AGE)
    except signing.BadSignature, TypeError, ValueError:
        raise ValidationError(REVIEW_AGAIN) from None
    if original != _correction_state(user, case_id, line_id):
        raise ValidationError(REVIEW_AGAIN)
