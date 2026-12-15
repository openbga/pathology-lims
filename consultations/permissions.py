"""The existing accession role corrects an intake. Protected labels also need the grant."""

from django.core.exceptions import PermissionDenied

from cases.permissions import can_accession
from core.patient_information import may_view


def can_correct(user, *, receipt=False):
    return can_accession(user) and (not receipt or may_view(user))


def require_corrector(user, *, receipt=False):
    if not user or not can_correct(user, receipt=receipt):
        raise PermissionDenied("Your account cannot correct this consultation record.")
