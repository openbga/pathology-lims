"""Helpers of the histology tests."""

from cases.models import Case
from cases.services import accession_case as accession


def accession_case(**requisition):
    """Accession a case (cases.services.accession_case, which returns its issued identifier) and
    give the case itself, for tests that read its parts."""
    return Case.objects.get(pk=accession(**requisition).pk)
