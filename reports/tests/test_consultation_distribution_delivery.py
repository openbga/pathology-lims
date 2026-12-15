"""Consultation issues, report delivery and physical custody are independent facts."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from clients.models import ClientSite, Responsibility
from clients.services import add_contact, set_portal_access
from consultations import return_selectors, returns
from consultations.models import ReturnBatch
from consultations.tests.arrivals import item
from consultations.tests.return_helpers import outside as outside
from consultations.tests.return_helpers import submit
from consultations.tests.test_intake import commit_checks
from core import demo
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from custody.tests.helpers import location, move
from histology.models import Slide
from histology.tests.helpers import accession_case
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.registry import REPORT_READY, REPORT_READY_EVENT
from jobs.tests.conftest import locmem as locmem
from reports import delivery
from reports import delivery_selectors as delivery_read
from reports.models import DeliveryMethod, ManualDelivery, ReportFile
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.consultations import *  # noqa: F403 - consultation accession fixtures
from reports.tests.consultations import LOCAL, REVISED, diagnose
from reports.tests.test_delivery import ENDPOINT, add, recording
from reports.tests.test_delivery import link as link

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer", "locmem")]


@pytest.mark.parametrize("demonstration", [False, True], ids=["ordinary", "demonstration"])
def test_consultation_uses_the_ordinary_case_number_notice_for_each_issue(
    demonstration,
    accessioner,
    consultation_args,
    signer,
    supervisor,
    lab,
    make_user,
    link,
    settings,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    case = accession_case(actor=accessioner, **consultation_args(demonstration=demonstration))
    diagnose(case, signer, supervisor)
    add(accessioner, case, link)
    other_site = ClientSite.objects.create(client=case.client, code="OTHER", name="Other office")

    def reader(name, site):
        account = make_user(name, client=site.client)
        set_portal_access(
            actor=supervisor,
            user_id=account.pk,
            expected_client_id=site.client_id,
            sites=[site],
        )
        return account

    ordered = reader("consultation-order-notice", case.site)
    copied = reader("consultation-copy-notice", link.site)
    reader("consultation-outside-site-notice", other_site)
    results = add_contact(
        actor=supervisor,
        client_id=case.client_id,
        name="Synthetic results desk",
        email="consultation-results@example.invalid",
        responsibilities=[Responsibility.RESULTS],
        sites=[case.site],
    )
    assert case.is_demonstration == demonstration and not demo.is_sealed(lab)
    with django_capture_on_commit_callbacks(execute=True):
        first = sign(signer, case)
        assert not mailoutbox
    with django_capture_on_commit_callbacks(execute=True):
        revised = amendment(signer, case, first, values=[("diagnosis:A", REVISED)])
    commit_checks()

    for issued in (first, revised):
        notices = list(Notice.objects.filter(object_id=issued.pk, topic=REPORT_READY))
        assert {(row.recipient_id, row.contact_id, row.report_client_id) for row in notices} == {
            (ordered.pk, None, ordered.client_id),
            (copied.pk, None, copied.client_id),
            (None, results.pk, results.client_id),
        }
        for row in notices:
            assert (row.reference, row.events, row.data) == (case.number, [REPORT_READY_EVENT], {})
            if demonstration:
                assert (row.status, row.not_sent_reason, row.attempts) == (
                    NoticeStatus.NOT_SENT,
                    NotSentReason.MAIL_OFF,
                    0,
                )
            else:
                assert row.status == NoticeStatus.SENT and row.attempts == 1

    if demonstration:
        assert not mailoutbox
    else:
        sign_in = f"Sign in to the portal at {settings.PUBLIC_URL}{reverse('portal:home')}\n"
        assert len(mailoutbox) == 6
        for label, opening in (
            ("Report ready", "A report is ready"),
            ("Report amended", "A report was amended"),
        ):
            messages = [mail for mail in mailoutbox if mail.subject == f"{lab.name} — {label}"]
            assert sorted(mail.to for mail in messages) == sorted(
                [[ordered.email], [copied.email], [results.email]]
            )
            for mail in messages:
                assert mail.body == f"{opening} for case {case.number}.\n\n{sign_in}"
                assert not mail.attachments and not mail.cc and not mail.bcc


def test_print_delivery_history_is_independent_of_handover_return_and_amendment(
    client, accessioner, consultation_args, outside, link, signer, supervisor, billing, lab
):
    case = accession_case(
        actor=accessioner,
        **consultation_args(items=[item("first"), item("second", marking="Synthetic second mark")]),
    )
    recipient = add(accessioner, case, link, DeliveryMethod.PRINT)
    first_receipt, second_receipt = return_selectors.owed(supervisor, case.pk)
    first_slide = Slide.objects.get(pk=first_receipt.item_id)
    office = location(supervisor, "INTERNAL", "office")
    handled = move(supervisor, case, first_slide, office, receiver=accessioner)
    assert handled.action == Action.HANDED and not ManualDelivery.objects.exists()

    diagnose(case, signer, supervisor)
    custody = CustodyEvent.objects.filter(case_id=case.pk)
    events_before_signing = set(custody.values_list("pk", flat=True))
    original = sign(signer, case)
    file = ReportFile.objects.with_pdf().get(version_id=original.pk)
    assert set(custody.values_list("pk", flat=True)) == events_before_signing
    assert not ReturnBatch.objects.exists() and not ManualDelivery.objects.exists()
    [printed] = delivery_read.delivery_destinations(accessioner, original.pk)
    assert printed.recipient_id == recipient.pk and printed.pending and not printed.history

    returned = returns.record(**submit(supervisor, case, outside, first_receipt))
    assert returned.confirmed_client_id == case.client_id
    assert returned.lines.get().sent.previous_id == handled.pk
    assert delivery_read.pending_versions(accessioner).get().pk == original.pk
    assert not ManualDelivery.objects.exists()

    request = recording(accessioner, original, printed)
    client.force_login(billing)
    record_page = reverse("reports:delivery_record", args=[original.number, printed.pk])
    assert client.get(record_page).status_code == 403
    with pytest.raises(PermissionDenied):
        delivery.record_delivery(**(request | {"actor": billing}))
    assert not ManualDelivery.objects.exists()

    delivered = delivery.record_delivery(**request)
    assert delivered.recorded_by == delivered.sender == accessioner
    assert not delivery_read.pending_versions(accessioner).exists()
    assert return_selectors.owed(supervisor, case.pk).get().pk == second_receipt.pk

    returns.record(**submit(supervisor, case, outside, second_receipt))
    assert not return_selectors.owed(supervisor, case.pk).exists()
    assert ManualDelivery.objects.get() == delivered
    revised = amendment(signer, case, original, values=[("diagnosis:A", REVISED)])
    [later_print] = delivery_read.delivery_destinations(accessioner, revised.pk)
    assert later_print.recipient_id == recipient.pk and later_print.party == printed.party
    assert later_print.pk != printed.pk and later_print.pending and not later_print.history
    assert delivery_read.pending_versions(accessioner).get().pk == revised.pk
    with pytest.raises(ValidationError):
        delivery.record_delivery(
            **(
                recording(accessioner, revised, later_print)
                | {
                    "destination_id": printed.pk,
                }
            )
        )

    corrected_endpoint = "Synthetic corrected print desk"
    correction = delivery.record_delivery(
        **(
            recording(supervisor, original, printed)
            | {
                "supersedes_id": delivered.pk,
                "endpoint": corrected_endpoint,
                "reason": "Correct the synthetic desk description.",
            }
        )
    )
    assert correction.recorded_by == supervisor and correction.supersedes == delivered
    [history] = delivery_read.delivery_destinations(accessioner, original.pk)
    assert [entry.endpoint for entry in history.history] == [ENDPOINT, corrected_endpoint]
    assert (
        not history.pending and delivery_read.pending_versions(accessioner).get().pk == revised.pk
    )
    client.force_login(accessioner)
    page = client.get(reverse("reports:delivery", args=[original.number]))
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert ENDPOINT.encode() in page.content and corrected_endpoint.encode() in page.content
    assert (
        case.patient.family_name.encode() not in page.content and LOCAL.encode() not in page.content
    )

    assert ReturnBatch.objects.count() == custody.filter(action=Action.SENT).count() == 2
    replacement_file = ReportFile.objects.with_pdf().get(version_id=original.pk)
    assert replacement_file.pdf_sha256 == file.pdf_sha256 and replacement_file.pdf == file.pdf
    event = AuditEvent.objects.get(action="report.delivery_corrected", object_id=str(original.pk))
    assert event.actor == supervisor and event.after["supersedes"] == delivered.pk
    assert corrected_endpoint not in str(event.after)
    commit_checks()
