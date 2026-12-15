"""Only the reviewed outside number, parties and local inventory leave staff review."""

import pytest
from django.core.exceptions import PermissionDenied

from consultations.tests.arrivals import MARKING, REFERENCE
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from consultations.tests.test_intake import commit_checks
from core import signoffs
from core.models import AuditEvent, SignOff
from histology.tests.helpers import accession_case
from jobs.models import Notice
from reports import content, seen, selectors, services
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import part_ids, sign
from signout.diagnosis import review_evidence, save_diagnosis
from signout.services import assign_case

pytestmark = pytest.mark.django_db

LOCAL = "Example local wording."
REVISED = "Revised local wording."


def diagnose(case, signer, supervisor, *, parts=None):
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    return save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=parts or part_ids(case),
        text=LOCAL,
        expected_review=review_evidence(signer, case.pk),
    )


@pytest.fixture
def arrived(accessioner, consultation_args, lab):
    case = accession_case(actor=accessioner, **consultation_args())
    commit_checks()
    return case


@pytest.fixture
def ready(arrived, signer, supervisor):
    diagnose(arrived, signer, supervisor)
    return arrived


def test_slides_only_original_and_later_issues(
    ready, signer, viewer_signer, synthetic_pdf, billing, referring_pathologist
):
    preview = selectors.preview_content(signer, ready.pk)
    assert not preview.blockers
    assert preview.content["patient"]["family_name"] is None
    assert preview.content["consultation"] == {
        "format": "pl.consultation/1",
        "reference": REFERENCE,
        "source_revision": 1,
        "parts": [
            {
                "designator": "A",
                "items": [
                    {
                        "identifier": f"{ready.number}-A-1",
                        "kind": "Slide",
                        "status": "Received",
                        "revision": 1,
                    }
                ],
            }
        ],
    }
    assert preview.content["parts"][0]["gross"] == ""
    assert preview.content["diagnoses"][0]["diagnosis"] == LOCAL
    with pytest.raises(PermissionDenied):
        selectors.preview_content(billing, ready.pk)
    original = sign(signer, ready, seen=preview.seen)
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, original.number)
    first = selectors.version_content(viewer_signer, original.number)
    assert content.seen_claim(first) == seen.read(preview.seen).content
    assert first["clinician"] == referring_pathologist.display_name
    assert first["client"] == {"name": ready.client.name, "site": ready.site.name}
    later = addendum(viewer_signer, ready, original)
    corrected = amendment(
        viewer_signer,
        ready,
        later,
        reason="Example text correction.",
        values=[("diagnosis:A", REVISED)],
    )
    assert selectors.version_content(viewer_signer, original.number) == first
    for version in (original, later, corrected):
        body = selectors.version_content(viewer_signer, version.number)
        assert body["consultation"] == first["consultation"]
        assert body["diagnoses"][0]["diagnosis"] == (REVISED if version == corrected else LOCAL)
        off = SignOff.objects.get(record_id=version.pk, record_type="reports.reportversion")
        assert signoffs.intact(off)
        assert signoffs.signed(off)["record"]["content_sha256"] == content.checksum(
            content.canonical(body)
        )
        assert "Example outside wording" not in str(body) and MARKING not in str(body)
    events = list(AuditEvent.objects.filter(action__startswith="report.").values())
    assert any(event["action"] == services.AUDIT_ACTION for event in events)
    for text in ("Example outside wording", MARKING, REFERENCE, LOCAL):
        assert text not in str((preview.seen, events, list(Notice.objects.values())))
