"""A report version is permanently tied to the patient of the signed case."""

import pytest
from django.urls import reverse

from access_review import selectors
from cases.tests.test_patient_merges import merge
from emergency import services as emergency
from emergency.models import EndCause
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403 - a synthetic case ready to sign
from reports.tests.conftest import sign

from .test_activity import DEFAULT

pytestmark = pytest.mark.django_db


def test_report_signed_after_a_move_keeps_version_reads_on_the_signed_patient(
    client,
    reader,
    supervisor,
    signer,
    drafted,
    renderer,
    patient,
    other_patient,
    user_with_emergency,
    lab_settings,
):
    move(supervisor, drafted.pk, other_patient)
    sign(signer, drafted)
    version = ReportVersion.objects.get()
    client.force_login(supervisor)
    for route in ("version", "download"):
        response = client.get(reverse(f"reports:{route}", args=[version.number]))
        assert response.status_code == 200
    scope = DEFAULT | {"record_type": "reports.reportversion", "source": "read"}
    current = selectors.selection(reader, scope | {"patient": other_patient.pk})
    assert len(current["rows"]) == 3
    assert not selectors.selection(reader, scope | {"patient": patient.pk})["rows"]
    for row in current["rows"]:
        assert row["case_number"] == drafted.number and not row["inferred"]
    for secret in (other_patient.family_name, version.content_sha256, "Compound melanocytic"):
        assert secret not in str(current)

    use = emergency.start(
        actor=user_with_emergency,
        case_id=drafted.pk,
        reason=lab_settings.reasons[0],
        explanation="Checking a synthetic signed case.",
        settings_revision=lab_settings.revision,
    )
    merge(supervisor, patient, other_patient)
    assert selectors.selection(reader, scope | {"patient": other_patient.pk}) == current
    assert not selectors.selection(reader, scope | {"patient": patient.pk})["rows"]
    uses = DEFAULT | {"source": "emergency"}
    (row,) = selectors.selection(reader, uses | {"patient": other_patient.pk})["rows"]
    assert row["id"] == str(use.pk) and row["emergency"]["status"] == EndCause.MERGE.label
    assert use.explanation not in str(row)
    assert not selectors.selection(reader, uses | {"patient": patient.pk})["rows"]
