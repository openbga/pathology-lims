"""Invented local cases signed through the ordinary confirmation and amendment routes."""

from types import SimpleNamespace

import pytest

from catalog.models import CaseKind
from catalog.services import update_case_type
from consultations.models import Consultation
from histology.tests.helpers import accession_case
from reports.models import ReportVersion
from reports.tests.conftest import sign
from reports.tests.gynecology_helpers import issue, supervise
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all

from .primary_helpers import choices, ready_case, revise, screen
from .rescreen_helpers import complete_review


@pytest.fixture
def correlation_cases(
    supervisor,
    signer,
    screener,
    accessioner,
    accession_args,
    histotechnologist,
    he,
    lab,
    synthetic_pdf,
    make_user,
):
    """Each method returns a signed original. All three share one patient by default."""
    supervise(signer)
    selected, adequacy = choices(supervisor, is_negative=False, allow_release=False)
    flagged = revise(supervisor, selected, requires_correlation=True)
    negative, _ = choices(supervisor, suffix="N", allow_release=False)

    def assign(case):
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)

    def examined(**overrides):
        def build(**args):
            return accession_args(**(args | overrides))

        return ready_case(accessioner, build, screener, histotechnologist, he, parts=1)

    def gynecology(interpretation, **overrides):
        case = examined(**overrides)
        screen(screener, case, interpretation, adequacy)
        if interpretation.is_negative:
            complete_review(make_user, case)
        assign(case)
        return ReportVersion.objects.get(pk=issue(signer, case).pk)

    def surgery(*, legacy_consultation=None, **overrides):
        if legacy_consultation is not None:
            overrides["case_type"] = legacy_consultation
        case = accession_case(actor=accessioner, **accession_args(**overrides))
        if legacy_consultation is not None:
            # Before the first signature this dedicated type can still change kind.
            # The case keeps the earlier route, without a received inventory.
            update_case_type(
                actor=supervisor,
                case_type_id=legacy_consultation.pk,
                expected_revision=legacy_consultation.revision,
                kind=CaseKind.CONSULTATION,
                reason="Record the earlier consultation kind.",
            )
            legacy_consultation.refresh_from_db()
            assert legacy_consultation.kind == CaseKind.CONSULTATION
            assert not Consultation.objects.filter(case=case).exists()
        gross_all(supervisor, case)
        assign(case)
        save_diagnosis(
            actor=signer,
            case_id=case.pk,
            parts=[part.pk for part in case.parts.all()],
            text="Synthetic description.",
        )
        return ReportVersion.objects.get(pk=sign(signer, case).pk)

    return SimpleNamespace(
        flagged=lambda **kwargs: gynecology(flagged, **kwargs),
        negative=lambda **kwargs: gynecology(negative, **kwargs),
        surgery=surgery,
        examined=examined,
        assign=assign,
        flagged_choice=flagged,
        negative_choice=negative,
        adequacy=adequacy,
    )
