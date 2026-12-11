"""The report's first identifier (review round 1, SO02) and its printed times (SO09), using
invented records.

The reviewer's module, adopted. A sign-out holds the patients' identifier lock in shared mode
before it reads the patient's identifiers, so an identifier added or reactivated before that lock
is read (and refuses the page's claim as changed), and one attempted after it waits for the
sign-out to commit and then changes what the case's next reading shows."""

import hashlib
import json
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from patients.models import PatientIdentifier
from patients.services import add_identifier, set_identifier_status
from reports import content
from reports.models import ReportFile, ReportVersion
from reports.render import render_html
from reports.tests.conftest import nothing_signed, seen_by, sign

pytestmark = pytest.mark.django_db(transaction=True)


def identifier(actor, patient, scheme, value):
    return add_identifier(
        actor=actor,
        patient_id=patient.pk,
        scheme=scheme.pk,
        issuer="Synthetic accession desk",
        value=value,
    )


def activate(actor, item, on):
    return set_identifier_status(
        actor=actor,
        identifier_id=item.pk,
        expected_revision=item.revision,
        is_active=on,
        reason="Synthetic identifier reconciliation.",
    )


def first_active(patient):
    return PatientIdentifier.objects.filter(patient=patient, is_active=True).order_by("pk").first()


def stored_identifier(version_pk):
    return json.loads(ReportVersion.objects.get(pk=version_pk).content)["patient"]["identifier"]


@pytest.fixture
def change(drafted, supervisor, mrn):
    """change(kind) prepares the patient for `kind` ("add-first" or "restore-earlier") and returns
    the change to make later, on its own connection."""

    def prepare(kind):
        patient = drafted.patient
        earlier = None
        if kind == "restore-earlier":
            early = identifier(supervisor, patient, mrn, "SYN-EARLIEST")
            earlier = activate(supervisor, early, False)
            identifier(supervisor, patient, mrn, "SYN-SECOND")

        def run():
            try:
                if kind == "restore-earlier":
                    activate(supervisor, earlier, True)
                else:
                    identifier(supervisor, patient, mrn, "SYN-ADDED")
            finally:
                connections.close_all()

        return run

    return prepare


@pytest.mark.parametrize("when", ["before-lookup", "during-lookup"])
@pytest.mark.parametrize("kind", ["add-first", "restore-earlier"])
def test_changed_first_identifier_requires_a_new_preview(
    when, kind, drafted, signer, change, renderer, monkeypatch
):
    update = change(kind)
    original_preview = seen_by(signer, drafted)
    if when == "before-lookup":
        with ThreadPoolExecutor(max_workers=1) as thread:
            thread.submit(update).result(timeout=25)
    else:
        # After the sign-out read the case, before it takes the identifier lock.
        take_lock = content._hold_identifier_lock

        def late():
            with ThreadPoolExecutor(max_workers=1) as thread:
                thread.submit(update).result(timeout=25)
            take_lock()

        monkeypatch.setattr(content, "_hold_identifier_lock", late)
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted, seen=original_preview)
    assert refused.value.code == "changed" and nothing_signed()
    monkeypatch.undo()
    issued = sign(signer, drafted)
    assert stored_identifier(issued.pk)["value"] == first_active(drafted.patient).value


@pytest.mark.parametrize("kind", ["add-first", "restore-earlier"])
def test_an_identifier_change_after_the_lock_waits_for_the_sign_out(
    kind, drafted, signer, change, renderer, monkeypatch
):
    update = change(kind)
    shown = seen_by(signer, drafted)
    before = first_active(drafted.patient)
    started, finished = threading.Event(), threading.Event()
    worker = None
    original = content.sources_of

    def under_the_locks(case_pk):
        # Called once the case is locked: the change starts and must wait for the sign-out.
        nonlocal worker

        def attempt():
            started.set()
            update()
            finished.set()

        worker = threading.Thread(target=attempt)
        worker.start()
        started.wait(5)
        time.sleep(0.5)
        assert not finished.is_set(), "The change did not wait for the sign-out's lock."
        return original(case_pk)

    monkeypatch.setattr(content, "sources_of", under_the_locks)
    issued = sign(signer, drafted, seen=shown)
    worker.join(25)
    assert finished.is_set()
    expected = before.value if before is not None else None
    signed = stored_identifier(issued.pk)
    assert (signed or {}).get("value") == expected
    assert first_active(drafted.patient).value != expected


# --- SO09: a frozen version's times are shown as it recorded them -----------------------------


def frozen_issue(drafted, signer):
    """Sign `drafted` in New York: the version, its two recorded times as displayed, its PDF."""
    with override_settings(TIME_ZONE="America/New_York"):
        issued = sign(signer, drafted)
        version = ReportVersion.objects.get(pk=issued.pk)
        frozen = json.loads(version.content)
        times = [
            content.laboratory_display(frozen[key][field])
            for key, field in (("case", "received_at"), ("signature", "signed_at"))
        ]
        return version, frozen, times, bytes(ReportFile.objects.get(version=version).pdf)


def test_frozen_version_shows_the_time_and_offset_it_recorded(
    drafted, signer, supervisor, client, renderer
):
    version, frozen, times, _pdf = frozen_issue(drafted, signer)
    # The document the PDF was rendered from prints both, offset included.
    with override_settings(TIME_ZONE="Pacific/Auckland"):
        printed = " ".join(strip_tags(render_html(frozen)).split())
    assert all(t in printed for t in times)
    client.force_login(supervisor)
    address = reverse("reports:version", args=[version.number])
    with override_settings(TIME_ZONE="America/New_York"):
        first = client.get(address)
        assert first.status_code == 200
        # The Report panel prints the receipt including its offset. The version metadata
        # uses a different display for the signature, down to seconds.
        assert times[0] in first.content.decode()
    with override_settings(TIME_ZONE="Pacific/Auckland"):
        reopened = client.get(address)
        assert reopened.status_code == 200
        assert hashlib.sha256(
            bytes(ReportFile.objects.get(version=version).pdf)
        ).hexdigest() == issued_pdf_hash(version)
        assert times[0] in reopened.content.decode(), (
            "The version page changed the receipt time while its PDF retained the issued time."
        )


def test_frozen_version_shows_the_time_and_offset_on_the_issued_pdf(drafted, signer, renderer):
    extractor = shutil.which("pdftotext")
    if not extractor:
        pytest.skip("Poppler pdftotext is needed to read the issued PDF's text")
    _version, _frozen, times, pdf = frozen_issue(drafted, signer)
    printed = subprocess.run(
        [extractor, "-", "-"], input=pdf, capture_output=True, check=True
    ).stdout.decode()
    assert all(t in " ".join(printed.split()) for t in times)


def issued_pdf_hash(version):
    return ReportFile.objects.get(version=version).pdf_sha256
