"""A relabelling confirmation applies to the received items as reviewed."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from catalog.models import CaseKind
from catalog.tests.kinds import CASE_TYPE
from clients.models import ClientContact
from consultations.models import ReceiptRevision
from consultations.selectors import correction_evidence, source_party
from consultations.services import correct_receipt, correct_source
from consultations.tests.arrivals import MARKING, item
from consultations.tests.test_corrections import receipt_details, source_details
from consultations.tests.test_intake import commit_checks
from core.audit import record_event, snapshot
from core.models import AuditEvent
from histology.tests.helpers import accession_case
from reports.tests.consultations import *  # noqa: F403 - synthetic consultation and directory
from reports.tests.test_review_round1_storage import (
    archive,
    historical_archive,
    migrate,
    restore_release,
)
from requisitions import selectors, services
from requisitions.models import Contact, Decision

from .helpers import contact, decided, deciding, raised
from .test_concurrency import in_order

pytestmark = pytest.mark.django_db
PRIOR = ("requisitions", "0003_report_guard")


@pytest.fixture
def sender(referring_lab):
    return ClientContact.objects.create(
        client=referring_lab, name="Example referring contact", phone="+000 555 0191"
    )


@pytest.fixture
def issue(arrived, accessioner, reason):
    return raised(accessioner, arrived, reason, arrived.parts.get())


def relabel_directly(actor, issue, confirmation):
    return Decision.objects.create(
        deficiency=issue,
        outcome="relabel",
        note="Example decision.",
        confirmation=confirmation,
        parts=["A"],
        decided_by=actor,
    )


@pytest.mark.parametrize("direct", [False, True], ids=["service", "database"])
def test_a_confirmation_cannot_be_reused_after_a_receipt_correction(
    arrived, issue, sender, accessioner, viewer_accessioner, direct
):
    earlier = contact(accessioner, issue, sender, result="confirmed")
    assert earlier.receipt_corrections == 0
    revision = correct_receipt(**receipt_details(viewer_accessioner, arrived))
    assert earlier.occurred_at < revision.recorded_at
    if direct:
        with pytest.raises(IntegrityError, match="confirmation"), transaction.atomic():
            relabel_directly(accessioner, issue, earlier)
    else:
        with pytest.raises(ValidationError, match="client's confirmation"):
            decided(accessioner, issue, "relabel", confirmation_id=earlier.pk)
    assert not Decision.objects.exists()
    assert not AuditEvent.objects.filter(action="deficiency.decided").exists()
    assert Contact.objects.get() == earlier
    current = contact(accessioner, issue, sender, result="confirmed")
    assert current.receipt_corrections == 1
    assert (
        decided(accessioner, issue, "relabel", confirmation_id=current.pk).confirmation == current
    )


@pytest.mark.parametrize("direct", [False, True], ids=["service", "database"])
def test_backdated_confirmation_but_not_an_ordinary_call_is_refused(
    arrived, issue, sender, accessioner, viewer_accessioner, direct
):
    earlier = issue.raised_at
    revision = correct_receipt(**receipt_details(viewer_accessioner, arrived))
    assert earlier < revision.recorded_at
    if direct:
        with pytest.raises(IntegrityError, match="confirm"), transaction.atomic():
            Contact.objects.create(
                deficiency=issue,
                staff=accessioner,
                staff_name=accessioner.username,
                client_contact=sender,
                client_name=sender.name,
                contact_revision=sender.revision,
                case_revision=arrived.revision,
                parts_revision=issue.part.revision,
                receipt_corrections=1,
                method="phone",
                result="confirmed",
                occurred_at=earlier,
                recorded_by=accessioner,
            )
    else:
        with pytest.raises(ValidationError, match="changed after this contact"):
            contact(accessioner, issue, sender, result="confirmed", occurred_at=earlier)
    assert not Contact.objects.exists()
    assert not AuditEvent.objects.filter(action="requisition.contact").exists()
    assert contact(accessioner, issue, occurred_at=earlier).occurred_at == earlier
    assert contact(accessioner, issue, sender, occurred_at=earlier).occurred_at == earlier
    # The actual conversation may be at the exact correction time, as with case history.
    current = contact(
        accessioner, issue, sender, result="confirmed", occurred_at=revision.recorded_at
    )
    assert (
        decided(accessioner, issue, "relabel", confirmation_id=current.pk).confirmation == current
    )


def test_a_later_correction_at_the_same_instant_invalidates_a_saved_confirmation(
    issue, sender, accessioner, viewer_accessioner
):
    # One PostgreSQL command gives both inserts the same real statement timestamp.
    # The contact's checks finish before the correction is recorded.
    original = ReceiptRevision.objects.get()
    with connection.cursor() as cursor:
        cursor.execute(
            """
            DO $$
            BEGIN
                INSERT INTO requisitions_contact
                    (deficiency_id, staff_id, staff_name, client_contact_id, client_name,
                     contact_revision, case_revision, parts_revision, method, result,
                     occurred_at, recorded_at, recorded_by_id)
                VALUES (%s, %s, %s, %s, %s, %s, 1, 1, 'phone', 'confirmed',
                        statement_timestamp(), statement_timestamp(), %s);
                INSERT INTO consultations_receiptrevision
                    (line_id, sequence, previous_id, actor_id, designation,
                     marking, description, unmarked, reason)
                VALUES (%s, 2, %s, %s, '', '', '', true, 'Corrected marking.');
            END;
            $$;
            """,
            [
                issue.pk,
                accessioner.pk,
                accessioner.username,
                sender.pk,
                sender.name,
                sender.revision,
                accessioner.pk,
                original.line_id,
                original.pk,
                viewer_accessioner.pk,
            ],
        )
    earlier = Contact.objects.get()
    revised = ReceiptRevision.objects.get(sequence=2)
    assert earlier.occurred_at == earlier.recorded_at == revised.recorded_at
    record_event(
        actor=accessioner, action="requisition.contact", obj=earlier, after=snapshot(earlier)
    )
    record_event(
        actor=viewer_accessioner,
        action="consultation.transcribed",
        obj=revised,
        reason=revised.reason,
        after={"line": revised.line_id, "sequence": 2, "previous": original.pk, "unmarked": True},
    )
    commit_checks()
    with pytest.raises(ValidationError, match="client's confirmation"):
        decided(accessioner, issue, "relabel", confirmation_id=earlier.pk)
    with pytest.raises(IntegrityError, match="confirmation"), transaction.atomic():
        relabel_directly(accessioner, issue, earlier)
    assert not Decision.objects.exists()


def test_referring_site_change_still_requires_a_current_confirmation(
    arrived, issue, sender, accessioner
):
    earlier = contact(accessioner, issue, sender, result="confirmed")
    change = source_details(accessioner, arrived)
    change["party"] = source_party(
        accessioner, arrived.client_id, None, arrived.ordering_clinician_id
    )
    assert correct_source(**change).correction_id is not None
    with pytest.raises(ValidationError, match="changed after this contact"):
        contact(accessioner, issue, sender, result="confirmed", occurred_at=earlier.occurred_at)
    with pytest.raises(ValidationError, match="client's confirmation"):
        decided(accessioner, issue, "relabel", confirmation_id=earlier.pk)


def test_an_item_correction_on_another_part_of_the_same_case_also_counts(
    consultation_args, accessioner, reason, sender, viewer_accessioner
):
    args = consultation_args(parts=[{}, {}], items=[item(), item("b", group=2)])
    case = accession_case(actor=accessioner, **args)
    issue = raised(accessioner, case, reason, case.parts.get(sequence=1))
    earlier = contact(accessioner, issue, sender, result="confirmed")
    line = case.consultation.lines.get(sequence=2)
    correct_receipt(
        actor=viewer_accessioner,
        case_id=case.pk,
        line_id=line.pk,
        shown=correction_evidence(viewer_accessioner, case.pk, line_id=line.pk),
        marking=MARKING,
        unmarked=False,
        description="Corrected item description.",
        designation="",
        reason="Transcription correction.",
    )
    with pytest.raises(ValidationError, match="client's confirmation"):
        decided(accessioner, issue, "relabel", confirmation_id=earlier.pk)
    with pytest.raises(IntegrityError, match="confirmation"), transaction.atomic():
        relabel_directly(accessioner, issue, earlier)


def test_a_correction_elsewhere_or_rolled_back_leaves_the_confirmation_current(
    arrived, issue, sender, accessioner, viewer_accessioner, consultation_args
):
    earlier = contact(accessioner, issue, sender, result="confirmed")
    decision = deciding(accessioner, issue, "relabel", confirmation_id=earlier.pk)
    other = accession_case(actor=accessioner, **consultation_args())
    correct_receipt(**receipt_details(viewer_accessioner, other))
    with transaction.atomic():
        correct_receipt(**receipt_details(viewer_accessioner, arrived))
        transaction.set_rollback(True)
    assert services.decide(**decision).confirmation == earlier


@pytest.mark.parametrize("action", ["contact", "decide"])
def test_a_correction_refreshes_the_open_form_without_disclosing_markings(
    action, arrived, issue, sender, accessioner, viewer_accessioner, client
):
    earlier = contact(accessioner, issue, sender, result="confirmed")
    client.force_login(accessioner)
    url = reverse(f"requisitions:{action}", args=[arrived.pk, issue.pk])
    page = client.get(url)
    shown = page.context["form"]["shown"].value()
    if action == "contact":
        data = {
            "staff_id": accessioner.pk,
            "client_contact_id": sender.pk,
            "when": "now",
            "method": "phone",
            "result": "confirmed",
        }
    else:
        data = {"outcome": "relabel", "confirmation_id": earlier.pk, "note": "Example review."}
    details = receipt_details(viewer_accessioner, arrived)
    correct_receipt(**details)
    response = client.post(url, {"shown": shown, **data})
    assert response.status_code == 200 and b"out of date" in response.content
    assert b"Review the corrected received items" in response.content
    assert "no-store" in response["Cache-Control"]
    assert b"data-vr-kept-fields=" not in response.content
    form = response.context["form"]
    assert form["shown"].value() != shown
    if action == "contact":
        assert not form["result"].value() and not form["when"].value()
        assert form["method"].value() == "phone"
    else:
        assert not form["confirmation_id"].value()
        assert list(form.fields["confirmation_id"].choices) == [("", "No confirmation selected")]
        assert form["note"].value() == data["note"]
    audit = str(list(AuditEvent.objects.values("before", "after", "reason")))
    for private in (MARKING.strip(), details["designation"], details["description"]):
        assert private.encode() not in page.content + response.content
        assert private not in audit
    assert Contact.objects.get() == earlier and not Decision.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("step", ["contact", "decide", "direct"])
def test_confirmation_waits_for_a_receipt_correction_to_commit(
    arrived, issue, sender, accessioner, viewer_accessioner, step
):
    if step == "contact":
        attempt = partial(
            services.record_contact,
            actor=accessioner,
            case_id=arrived.pk,
            deficiency_id=issue.pk,
            shown=selectors.evidence(accessioner, arrived.pk, "contact", issue.pk),
            staff_id=accessioner.pk,
            client_contact_id=sender.pk,
            method="phone",
            result="confirmed",
            occurred_at=None,
        )
    else:
        earlier = contact(accessioner, issue, sender, result="confirmed")
        attempt = (
            partial(relabel_directly, accessioner, issue, earlier)
            if step == "direct"
            else partial(
                services.decide,
                **deciding(accessioner, issue, "relabel", confirmation_id=earlier.pk),
            )
        )
    change = partial(correct_receipt, **receipt_details(viewer_accessioner, arrived))
    if step == "direct":
        assert "confirmation" in str(in_order(change, attempt, refusal=IntegrityError))
    else:
        assert in_order(change, attempt).code == "changed"
    assert Contact.objects.count() == (0 if step == "contact" else 1)
    assert not Decision.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_a_correction_waiting_for_a_confirmation_makes_that_confirmation_obsolete(
    arrived, issue, sender, accessioner, viewer_accessioner
):
    confirm = partial(contact, accessioner, issue, sender, result="confirmed")
    change = partial(correct_receipt, **receipt_details(viewer_accessioner, arrived))
    in_order(confirm, change, refusal=None)
    earlier = Contact.objects.get()
    with pytest.raises(ValidationError, match="client's confirmation"):
        decided(accessioner, issue, "relabel", confirmation_id=earlier.pk)
    assert not Decision.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_ordinary_contact_decision_and_attribution(
    case, reason, participant, accessioner, supervisor
):
    # A type switched after accession does not give the old case a received inventory.
    CASE_TYPE.change(supervisor, case.case_type, kind=CaseKind.CONSULTATION)
    issue = raised(accessioner, case, reason)
    contact(accessioner, issue, participant)
    confirmation = contact(accessioner, issue, participant, result="confirmed")
    decided(accessioner, issue, "relabel", confirmation_id=confirmation.pk)
    with restore_release():
        migrate(PRIOR)
        saved = historical_archive(PRIOR, Contact, Decision)
        events = archive(AuditEvent)
    assert archive(*saved) == saved
    assert archive(*events) == events
    assert Decision.objects.get().confirmation_id == confirmation.pk
    assert list(Contact.objects.values_list("receipt_corrections", flat=True)) == [0, 0]


@pytest.mark.django_db(transaction=True)
def test_reversal_keeps_a_confirmation_bound_to_corrected_receipts(
    arrived, issue, sender, accessioner, viewer_accessioner
):
    correct_receipt(**receipt_details(viewer_accessioner, arrived))
    confirmation = contact(accessioner, issue, sender, result="confirmed")
    with (
        restore_release(),
        pytest.raises(DatabaseError, match="Refusing to unapply requisitions.0004"),
    ):
        migrate(PRIOR)
    assert Contact.objects.get().receipt_corrections == 1
    assert (
        decided(accessioner, issue, "relabel", confirmation_id=confirmation.pk).confirmation
        == confirmation
    )
