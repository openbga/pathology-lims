"""Only the reviewed outside number, parties and local inventory leave staff review."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from consultations.models import ReceiptLine, SourceRevision
from consultations.services import correct_source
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
from consultations.tests.test_corrections import source_details
from consultations.tests.test_intake import commit_checks
from core import signoffs
from core.models import AccessKind, AccessRecord, AuditEvent, SignOff
from histology.tests.helpers import accession_case
from jobs.models import Notice
from reports import content, seen, selectors, services
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import part_ids, sign
from reports.tests.test_amendment_document import poppler
from signout.diagnosis import review_evidence, save_diagnosis
from signout.models import Diagnosis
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


def test_review_distinguishes_private_evidence_and_checks_every_read(
    client, ready, signer, viewer_signer, billing, accessioner, renderer
):
    correct_source(**(source_details(accessioner, ready) | {"reference": "Revised  α/18"}))
    commit_checks()
    sources = SourceRevision.objects.filter(consultation_id=ready.pk)
    ids = {str(pk) for pk in sources.values_list("pk", flat=True)}
    client.force_login(signer)
    draft = Diagnosis.objects.get(case=ready)
    for name, args in [
        ("signout:case", [ready.pk]),
        ("signout:diagnosis-edit", [ready.pk, draft.pk]),
        ("signout:diagnosis-remove", [ready.pk, draft.pk]),
        ("reports:sign", [ready.pk]),
    ]:
        page = client.get(reverse(name, args=args))
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        html = page.content.decode()
        assert "Example outside wording" in html and "Another outside example." in html
        assert "Revised  α/18" in html and MARKING not in html
        assert reverse("cases:consultation-source", args=[ready.pk]) in html
        assert (
            reverse("cases:consultation-receipt", args=[ready.pk, ReceiptLine.objects.get().pk])
            in html
        )
        assert "Not grossed yet" not in html and "report-gross-heading" not in html
        notes = AccessRecord.objects.filter(
            request_ref=page["X-Request-ID"],
            account_id=signer.pk,
            patient_at_read_id=ready.patient_id,
            kind=AccessKind.HISTORY,
            object_type="consultations.sourcerevision",
        )
        assert set(notes.values_list("object_id", flat=True)) == ids
    preview = (
        client.get(reverse("signout:preview", args=[ready.pk]))
        .content.decode()
        .split("<template data-vr-documentation-source>")[0]
    )
    assert "Example outside wording" not in preview and "Another outside example." not in preview
    assert "Revised  α/18" in preview and "Gross description" not in preview
    assert "Consultation on outside material" in preview
    client.force_login(billing)
    assert client.get(reverse("reports:sign", args=[ready.pk])).status_code == 403
    assert client.get(reverse("signout:preview", args=[ready.pk])).status_code == 403
    assert (
        b"Example outside wording"
        not in client.get(reverse("signout:case", args=[ready.pk])).content
    )
    released = sign(signer, ready)
    version = reverse("reports:version", args=[released.number])
    download = reverse("reports:download", args=[released.number])
    limited = client.get(version)
    assert "Revised  α/18" not in limited.content.decode()
    assert client.get(download).status_code == 403
    client.force_login(viewer_signer)
    page = client.get(version)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert "Revised  α/18" in page.content.decode()
    assert AccessRecord.objects.filter(
        request_ref=page["X-Request-ID"],
        kind=AccessKind.REVEALED,
        patient_at_read_id=ready.patient_id,
        object_type="reports.reportversion",
        object_id=str(released.pk),
    ).exists()
    response = client.get(download)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"],
        kind=AccessKind.FILE,
        patient_at_read_id=ready.patient_id,
        object_type="reports.reportversion",
        object_id=str(released.pk),
    ).exists()
    pdf = " ".join(poppler(response.content, "-layout").decode().split())
    for displayed in (
        page.content.decode().split("<template data-vr-documentation-source>")[0],
        pdf,
    ):
        assert "Consultation on outside material" in displayed
        assert "Outside case number" in displayed and "Revised α/18" in " ".join(displayed.split())
        assert f"{ready.number}-A-1" in displayed
        assert "Referring laboratory" in displayed and "Referring pathologist" in displayed
        assert (
            ready.client.name in displayed and ready.site.name in displayed and LOCAL in displayed
        )
        for private in (
            "Example outside wording",
            "Another outside example.",
            MARKING.strip(),
            "Compare with the original request.",
            REFERENCE,
            "Gross description",
        ):
            assert private not in displayed
