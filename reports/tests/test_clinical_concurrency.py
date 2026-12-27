"""A clinical case's sign-out against concurrent changes, on independent PostgreSQL connections:
whichever commits first, the other decides from what it committed. Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from catalog.services import update_specimen_type
from clinical.models import ClinicalOrder, ClinicalResult
from clinical.tests.test_orders import place
from clinical.tests.test_results import record
from reports import content
from reports.models import ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, cancel_with_result, review
from reports.tests.conftest import nothing_signed, seen_by, sign
from reports.tests.test_cytology_database import original_body
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def rename(supervisor, specimen_type):
    return update_specimen_type(
        actor=supervisor,
        specimen_type_id=specimen_type.pk,
        expected_revision=1,
        reason=WHY,
        name="Serum, spun",
    )


@pytest.mark.parametrize(
    ("first", "code"),
    [
        ("order", "unreviewed"),
        ("cancel", "changed"),
        ("correct", "unreviewed"),
        ("correct and review", "changed"),
        ("rename", "changed"),
    ],
)
def test_a_waiting_signature_decides_from_what_was_committed(
    accessioner,
    supervisor,
    recorder,
    reviewer,
    signer,
    ready,
    ordered,
    parts,
    protein,
    serum,
    first,
    code,
):
    def corrected():
        record(recorder, ordered[1], "Negative", expected=1, why=WHY)

    changes = {
        "order": lambda: place(accessioner, parts[0], protein),
        "cancel": lambda: cancel_with_result(accessioner, ordered[1]),
        "correct": corrected,
        "correct and review": lambda: (corrected(), review(reviewer, ordered[1], result=2)),
        "rename": lambda: rename(supervisor, serum),
    }
    seen = seen_by(signer, ready)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            changes[first]()
            pid, waiting = submit(pool, sign_claim, signer, ready, seen)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError) as refused:
            waiting.result(timeout=WAIT)
    assert refused.value.code == code
    assert nothing_signed()


@pytest.mark.parametrize("change", ["order", "cancel", "correct"])
def test_a_signature_under_way_closes_a_waiting_change(
    accessioner, recorder, signer, ready, ordered, parts, protein, monkeypatch, change
):
    waiting = {
        "order": partial(place, accessioner, parts[0], protein),
        "cancel": partial(cancel_with_result, accessioner, ordered[1]),
        "correct": partial(record, recorder, ordered[1], "Negative", expected=1, why=WHY),
    }[change]
    signing = partial(sign, signer, ready, seen=seen_by(signer, ready))
    issued = _release_first(monkeypatch, signing, waiting)
    assert ReportVersion.objects.get().pk == issued.pk
    assert ClinicalOrder.objects.filter(cancelled_at=None).count() == 2
    assert ClinicalResult.objects.count() == 2


def test_the_database_waits_for_the_case_and_checks_it_again(recorder, signer, ready, ordered):
    """A writer that skips the service: its document was right until the correction committed."""
    valid = original_body(ready, signer, timezone.now())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record(recorder, ordered[1], "Negative", expected=1, why=WHY)
            at = ClinicalResult.objects.latest("pk").recorded_at
            valid["signature"]["signed_at"] = content.local_instant(at)

            def write():
                with transaction.atomic():
                    key, _ = insert_version(ready, signer, document=valid, at=at)
                    insert_file(key)

            pid, waiting = submit(pool, write)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(IntegrityError) as refused:
            waiting.result(timeout=WAIT)
    constraint = refused.value.__cause__.diag.constraint_name
    assert constraint == "reports_reportversion_reviewed_clinical"
    assert nothing_signed()
