"""The database protects the same reviewed version even for direct report writes."""

from copy import deepcopy

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from clients.clinicians import update_affiliation
from clients.models import ClinicianAffiliation
from consultations import reporting
from consultations.services import correct_receipt
from consultations.tests.test_corrections import REASON, receipt_details
from histology.checking import handoffs, send_back
from reports import selectors
from reports.models import AmendmentRevision, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import saved
from reports.tests.conftest import nothing_signed, sign
from reports.tests.consultations import *  # noqa: F403 - the consultation fixtures
from reports.tests.consultations import REVISED
from reports.tests.test_addendum_database import raw_addendum
from reports.tests.test_addendum_database import raw_document as added
from reports.tests.test_amendment_database import raw_document as replaced
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_cytology_database import changed, original_body
from reports.tests.test_database import at_commit, insert_file, insert_version
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised
from signout.services import assign_case

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

SECTION = ("consultation",)
GROUP = (*SECTION, "parts", 0)
ITEM = (*GROUP, "items", 0)


def test_original_requires_exact_party_grouping_and_received_items(ready, signer, viewer_signer):
    at = timezone.now()
    valid = original_body(ready, signer, at)
    malformed = (
        (SECTION, None),
        ((*SECTION, "format"), "pl.consultation/2"),
        ((*SECTION, "source_revision"), 1.0),
        ((*SECTION, "source_revision"), 2),
        ((*SECTION, "reference"), "Another number"),
        ((*SECTION, "diagnosis"), "Private outside text"),
        ((*SECTION, "parts"), []),
        ((*GROUP, "designator"), "B"),
        ((*GROUP, "items"), []),
        ((*GROUP, "items"), valid["consultation"]["parts"][0]["items"] * 2),
        ((*ITEM, "identifier"), f"{ready.number}-A1-1"),
        ((*ITEM, "kind"), "Block"),
        ((*ITEM, "status"), "Rejected"),
        ((*ITEM, "revision"), None),
        ((*ITEM, "revision"), 1.0),
        ((*ITEM, "marking"), "Private"),
        (("diagnoses",), []),
        (("parts", 0, "gross"), "Not recorded"),
        (("client", "name"), "Another office"),
        (("client", "site"), None),
        (("clinician",), "Another referrer"),
        (("signature", "signer", "id"), float(signer.pk)),
        (("version", "sequence"), 1.0),
        (("receipt",), "Private"),
    )
    for path, value in malformed:
        with pytest.raises(IntegrityError), transaction.atomic():
            insert_version(ready, signer, document=changed(valid, path, value), at=at)
    missing = deepcopy(valid)
    del missing["consultation"]
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(ready, signer, document=missing, at=at)
    assert nothing_signed()
    key, _ = insert_version(ready, signer, document=valid, at=at)
    insert_file(key)
    at_commit()
    assert selectors.version_content(viewer_signer, valid["version"]["number"]) == valid


@pytest.mark.parametrize(
    "change", ["assignment", "grant", "affiliation", "hold", "sendback", "clock"]
)
def test_held_state_is_rechecked_before_first_issue(
    ready, signer, viewer_signer, supervisor, accessioner, reason, change
):
    at = timezone.now()
    if change == "assignment":
        assign_case(
            actor=supervisor,
            case_id=ready.pk,
            pathologist=viewer_signer.pk,
            seen=ready.assignments.get().pk,
            reason=REASON,
        )
    elif change == "grant":
        signer.user_permissions.clear()
    elif change == "affiliation":
        link = ClinicianAffiliation.objects.get(client=ready.client)
        update_affiliation(
            actor=supervisor,
            affiliation_id=link.pk,
            expected_revision=link.revision,
            reason=REASON,
            is_active=False,
        )
    elif change == "hold":
        raised(accessioner, ready, reason)
    elif change == "sendback":
        send_back(actor=signer, case_id=ready.pk, seen_handoffs=handoffs(ready.pk), reason=REASON)
    else:
        correction = correct_receipt(**receipt_details(supervisor, ready))
        assert correction.recorded_at > at
    if change != "clock":
        at = timezone.now()
    document = original_body(ready, signer, at)
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(ready, signer, at=at, document=document)
    assert nothing_signed()


def test_later_signatures_inherit_the_exact_original_section(ready, signer, viewer_signer):
    first = sign(signer, ready)
    target = ReportVersion.objects.with_content().get(pk=first.pk)
    document = added(target, viewer_signer)
    changes = [
        ((*SECTION, "source_revision"), 1.0),
        ((*SECTION, "reference"), "Changed number"),
        ((*ITEM, "revision"), 1.0),
        ((*ITEM, "identifier"), f"{ready.number}-A-9"),
        ((*ITEM, "status"), "Rejected"),
        (("clinician",), "Changed doctor"),
    ]
    for path, value in changes:
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_addendum(target, viewer_signer, document=changed(document, path, value))
    head = saved(signer, ready, first, values=[("diagnosis:A", REVISED)])
    corrected = replaced(head, signer, head.saved_at)
    for path, value in changes:
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, signer, document=changed(corrected, path, value))
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=head.revision + 1, reason=REASON)
    for key in ("reference", "consultation", "identifier:A", "marking:A"):
        with pytest.raises(IntegrityError), transaction.atomic():
            AmendmentRevision.objects.create(**(row | {"amendment_values": {key: "Updated"}}))
    signer.user_permissions.clear()
    with pytest.raises(IntegrityError, match="permission"), transaction.atomic():
        AmendmentRevision.objects.create(**row)
    with pytest.raises(IntegrityError, match="permission"), transaction.atomic():
        raw_issue(head, signer, document=corrected)
    assert AmendmentRevision.objects.count() == 2 and ReportVersion.objects.count() == 1


def test_ordinary_cases_never_acquire_a_consultation_section(drafted, ready, signer):
    at = timezone.now()
    body = original_body(drafted, signer, at)
    reporting.check_document(body, drafted.pk)
    assert "consultation" not in body
    body["consultation"] = reporting.project(ready.pk)
    with pytest.raises(ValueError):
        reporting.check_document(body, drafted.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(drafted, signer, at=at, document=body)
    assert nothing_signed()


@pytest.mark.parametrize("kind", ["addendum", "amendment"])
def test_copied_signature_and_version_keep_the_exact_integer_tokens(
    ready, signer, viewer_signer, kind
):
    original = sign(signer, ready)
    if kind == "addendum":
        target = ReportVersion.objects.with_content().get(pk=original.pk)
        body = added(target, viewer_signer)
        copied = ("addition", "original")
        write = raw_addendum
    else:
        later = addendum(signer, ready, original)
        target = saved(viewer_signer, ready, later, values=[("diagnosis:A", REVISED)])
        body = replaced(target, viewer_signer, target.saved_at)
        copied = ("amendment", "preserved")
        write = raw_issue
    held = body[copied[0]][copied[1]]
    for path, value in [
        ((*copied, "signature", "signer", "id"), float(held["signature"]["signer"]["id"])),
        ((*copied, "version", "sequence"), float(held["version"]["sequence"])),
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            write(target, viewer_signer, document=changed(body, path, value))
