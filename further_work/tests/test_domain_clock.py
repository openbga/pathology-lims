"""A backwards database clock refuses the whole change, including work at the bench."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from further_work import services
from further_work.models import Event, EventKind, Order
from histology.models import Slide
from histology.tests.test_staining_services import check, recut, reject, stain
from reports.models import ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import sign
from signout import diagnosis

from .test_domain import action, placement

pytestmark = pytest.mark.django_db


def _advance_event_clock(kind):
    """Date one kind of synthetic event ahead of the next statement. The extra trigger
    runs after validation, only inside this test's rolled-back transaction. Every write
    still passes the real insert guards, including the exact statement time check."""
    with connection.cursor() as cursor:
        cursor.execute("""
            CREATE FUNCTION pg_temp.future_event() RETURNS trigger AS $$
            BEGIN
                NEW.recorded_at := NEW.recorded_at + interval '10 minutes';
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """)
        cursor.execute(
            """
            CREATE TRIGGER test_future_event BEFORE INSERT ON further_work_event
            FOR EACH ROW WHEN (NEW.kind = %s) EXECUTE FUNCTION pg_temp.future_event()
            """,
            [kind],
        )


def test_order_form_refuses_a_target_signed_ahead_of_the_clock(
    client, slide_case, signer, synthetic_pdf, monkeypatch
):
    case, slide = slide_case
    draft = case.diagnoses.get()
    ahead = timezone.now() + timedelta(minutes=10)
    with monkeypatch.context() as patch:
        patch.setattr(diagnosis, "_database_clock", lambda: ahead)
        diagnosis.save_diagnosis(
            actor=signer,
            case_id=case.pk,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
            parts=[slide.part_id],
            text="Revised synthetic findings.",
        )
    sign(signer, case)
    version = ReportVersion.objects.get()
    assert version.signed_at == ahead
    client.force_login(signer)
    fields = placement(case, slide, signer, target_id=version.pk)
    del fields["actor"], fields["case_id"]
    response = client.post(reverse("further_work:order", args=[case.pk]), fields)
    assert response.status_code == 200
    assert "The server clock is behind" in response.content.decode()
    form = response.context["form"]
    assert form.has_error("__all__", "time_order")
    assert form["reason"].value() == fields["reason"]
    assert form["token"].value() == fields["token"]
    assert not Order.objects.exists()
    assert not AuditEvent.objects.filter(action="further_work.ordered").exists()


def test_order_must_follow_the_cancellation_it_replaces(slide_case, signer):
    case, slide = slide_case
    _advance_event_clock(EventKind.CANCELLED)
    order = services.place(**placement(case, slide, signer))
    cancelled = services.cancel(**action(signer, order, "cancel"), reason="Wrong request.")
    assert order.ordered_at < timezone.now() < cancelled.recorded_at
    fields = placement(case, slide, signer, replaces_id=order.pk)
    with pytest.raises(ValidationError, match="server clock") as refusal:
        services.place(**fields)
    assert refusal.value.code == "time_order"
    assert Order.objects.get() == order
    assert Event.objects.get() == cancelled
    assert AuditEvent.objects.filter(action="further_work.ordered").count() == 1
    # The later cancellation is not a prerequisite for an unrelated request.
    assert services.place(**(fields | {"replaces_id": None})).sequence == 2


@pytest.mark.parametrize(
    ("ahead", "attempt"),
    [
        (EventKind.OUTPUT, check),
        (EventKind.COMPLETED, reject),
        (EventKind.REJECTED, recut),
    ],
)
def test_histology_clock_refusal_rolls_back_slide_events_and_audit(
    slide_case, signer, histotechnologist, ahead, attempt
):
    case, source = slide_case
    _advance_event_clock(ahead)
    order = services.place(**placement(case, source, signer))
    output = services.produce(**action(histotechnologist, order, "produce"))
    args = histotechnologist, case, output.slide
    stain(*args)
    if ahead != EventKind.OUTPUT:
        check(*args)
    if ahead == EventKind.REJECTED:
        reject(*args)
    assert order.events.get(kind=ahead).recorded_at > timezone.now()
    slides = list(Slide.objects.order_by("pk").values())
    steps = list(order.events.order_by("sequence"))
    audits = AuditEvent.objects.count()
    with pytest.raises(ValidationError, match="server clock") as refusal:
        attempt(*args)
    assert refusal.value.code == "time_order"
    assert list(Slide.objects.order_by("pk").values()) == slides
    assert list(order.events.order_by("sequence")) == steps
    assert AuditEvent.objects.count() == audits


def test_invalid_sequence_is_not_a_clock_refusal(slide_case, signer, monkeypatch):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    create = Event.objects.create

    def skip_sequence(**fields):
        return create(**(fields | {"sequence": 2}))

    monkeypatch.setattr(Event.objects, "create", skip_sequence)
    with pytest.raises(IntegrityError):
        services.cancel(**action(signer, order, "cancel"), reason="Wrong request.")
    assert not order.events.exists()
    assert not AuditEvent.objects.filter(action="further_work.cancelled").exists()
