"""Historical evidence never authorizes new handling of a rejected item."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

import pytest
from django.db import IntegrityError, OperationalError, connection, transaction

from cases.tests.test_cancellation_and_files_take_turns import other_connection
from custody import events
from custody.models import CustodyEvent
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, raised
from requisitions.tests.test_concurrency import in_order
from stations.models import Scan

from .helpers import location, move, scope
from .test_storage import _copy

pytestmark = pytest.mark.django_db


@transaction.atomic
def _place(user, case, item, destination):
    selected = scope(case, item)
    return events.append(
        actor=user,
        **selected,
        action="placed",
        seen=events.position(**selected),
        destination_id=destination.pk,
        handler_id=user.pk,
        submission_id=uuid4(),
    )


def test_direct_handling_and_late_verification_cannot_use_a_rejected_part(
    case, material, supervisor, accessioner, reason
):
    bench = location(supervisor)
    place = bench.revisions.get()
    prior = move(supervisor, case, material.uncut, location(supervisor, "ORIGINAL"))
    selected = scope(case, material.block)
    seen = events.position(**selected)
    matched = Scan.objects.create(
        actor=supervisor,
        station="embedding",
        scanned_at=seen.occurred_at,
        case=case,
        submission_id=uuid4(),
        source_kind="block",
        source_id=material.block.pk,
        material="f" * 64,
        scanned_case_id=case.pk,
        scanned_kind="block",
        scanned_id=material.block.pk,
        outcome="matched",
    )
    issue = raised(accessioner, case, reason, material.part)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        events.scanned(
            actor=supervisor,
            scan=matched,
            seen=seen,
            proposed_location_id=bench.pk,
            placement=place,
        )
    for item in (material.part, material.block, material.slide, material.direct):
        with pytest.raises(IntegrityError, match="rejected part"):
            _place(supervisor, case, item, place)
    correction = _copy(prior) | dict(
        previous_id=prior.pk,
        source_id=prior.destination_id,
        destination_id=place.pk,
        action="corrected",
        reason="Correct the location.",
    )
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        CustodyEvent.objects.create(**correction)
    assert CustodyEvent.objects.get() == prior
    assert _place(supervisor, case, case.parts.last(), place).action == "placed"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("reject_first", [True, False])
def test_direct_placement_and_rejection_take_turns(
    case, material, supervisor, accessioner, reason, reject_first
):
    place = location(supervisor).revisions.get()
    write = partial(_place, supervisor, case, material.direct, place)
    issue = raised(accessioner, case, reason, material.part)
    reject = partial(decide, **deciding(accessioner, issue, "reject", reviewed_material=True))
    if reject_first:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                reject()
                with pytest.raises(OperationalError) as busy:
                    pool.submit(other_connection, write).result(timeout=10)
                assert busy.value.__cause__.sqlstate == "55P03"
        assert not CustodyEvent.objects.exists()
    else:
        in_order(write, reject, refusal=None)
        assert CustodyEvent.objects.get().destination == place


@pytest.mark.django_db(transaction=True)
def test_handling_requires_read_committed(case, material, supervisor):
    place = location(supervisor).revisions.get()
    with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        _place(supervisor, case, material.block, place)
    assert not CustodyEvent.objects.exists()
