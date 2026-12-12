"""The original single-slide form is a handling observation, separate from station work."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from core.models import AuditEvent
from custody import events
from custody.models import CustodyEvent
from custody.selectors import history
from custody.tests.helpers import location, move, scope
from histology.checking import record_checked, record_stained
from stations.models import Scan

pytestmark = pytest.mark.django_db


def test_only_successful_single_slide_form_adds_custody(
    client, case, material, supervisor, histotechnologist
):
    place = location(supervisor)
    prior = move(supervisor, case, material.slide, place)
    client.force_login(histotechnologist)
    url = reverse("histology:scan", args=[case.pk])
    for value in ["unknown", "A1-1"]:
        assert client.post(url, {"identifier": value}).status_code == 200
    assert CustodyEvent.objects.count() == 1
    record_stained(
        actor=supervisor, case_id=case.pk, slides=[material.slide.pk, material.direct.pk]
    )
    assert client.post(url, {"identifier": "a1-1"}).status_code == 302
    assert client.post(url, {"identifier": "A1-1"}).status_code == 200
    checked = CustodyEvent.objects.get(action="checked")
    assert checked.previous == prior and checked.handler == histotechnologist
    assert checked.destination == checked.source == prior.destination
    assert checked.checked_slide == material.slide
    assert checked.checked_slide.checked_at == checked.occurred_at
    assert checked.checked_slide.checked_by_id == checked.actor_id
    assert not Scan.objects.exists()
    record_checked(actor=supervisor, case_id=case.pk, slides=[material.direct.pk])
    assert not history(supervisor, **scope(case, material.direct)).events
    assert CustodyEvent.objects.count() == 2


def test_no_fabricated_batch_observation_or_rollback_gap(
    case, material, supervisor, billing, monkeypatch
):
    slides = [material.slide.pk, material.direct.pk]
    record_stained(actor=supervisor, case_id=case.pk, slides=slides)
    with pytest.raises(PermissionDenied):
        record_checked(actor=billing, case_id=case.pk, slides=slides[:1], by_scan=True)
    with pytest.raises(ValidationError, match="one slide"):
        record_checked(actor=supervisor, case_id=case.pk, slides=slides, by_scan=True)

    def fail(**kwargs):
        raise RuntimeError("Synthetic custody failure")

    monkeypatch.setattr(events, "record_event", fail)
    with pytest.raises(RuntimeError, match="custody failure"):
        record_checked(actor=supervisor, case_id=case.pk, slides=slides[:1], by_scan=True)
    material.slide.refresh_from_db()
    assert (
        not material.slide.checked_at
        and not AuditEvent.objects.filter(action="slide.checked").exists()
    )
    record_checked(actor=supervisor, case_id=case.pk, slides=slides)
    assert not CustodyEvent.objects.exists()
