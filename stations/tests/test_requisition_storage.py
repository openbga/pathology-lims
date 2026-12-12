"""Station and inventory guards below the public verifier."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from uuid import uuid4

import pytest
from django.db import IntegrityError, OperationalError, connection, transaction

from cases.tests.test_cancellation_and_files_take_turns import other_connection
from custody.models import CustodyEvent
from histology.tests.test_staining_services import cut
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, gross, raised
from stations import services, submissions
from stations.identifiers import resolve
from stations.models import Inventory, Scan

from .helpers import scan, scan_args, start, target

pytestmark = pytest.mark.django_db


def _ready(user, scope, identifier, confirmed=None, outcome="matched"):
    fields = scan_args(user, scope, identifier, confirmed)
    choice = submissions.selection(user, **scope)
    claim = submissions.read(user, choice, fields["token"])
    return partial(services._record, user, choice, claim, resolve(user, identifier), outcome)


def test_direct_match_cannot_revive_a_rejected_source_or_its_children(
    supervisor, case, material, reason, accessioner
):
    issue = raised(accessioner, case, reason, material.part)
    scope = target(case, "microtomy", material.block)
    parent = scan(supervisor, scope, f"{case.number}-A1")
    pending = [
        _ready(supervisor, target(case, "grossing", material.part), material.part.label),
        _ready(supervisor, target(case, "embedding", material.block), f"{case.number}-A1"),
        _ready(supervisor, target(case, "staining", material.direct), f"{case.number}-A-1"),
        _ready(supervisor, scope, f"{case.number}-A1-1", parent.confirmed),
    ]
    decided(accessioner, issue, "reject", reviewed_material=True)
    for record in pending:
        with pytest.raises(IntegrityError, match="rejected part") as error, transaction.atomic():
            record()
        assert error.value.__cause__.diag.constraint_name == "stations_scan_material"
    assert Scan.objects.get().pk == CustodyEvent.objects.get().scan_id == parent.scan_id


def test_direct_inventory_and_counts_recheck_the_whole_list(
    supervisor, case, material, parts, reason, accessioner
):
    _, [sibling] = gross(supervisor, parts[1], ["Remaining block"])
    cut(supervisor, case, sibling)
    issue = raised(accessioner, case, reason, material.part)
    scope = target(case, "assembly")
    inventory = Inventory.objects.get(pk=start(supervisor, case))
    matched = scan(supervisor, scope, f"{case.number}-A-1")
    repeat = _ready(supervisor, scope, f"{case.number}-A-1", outcome="already")
    remaining = _ready(supervisor, scope, f"{case.number}-B1-1")
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
        Inventory.objects.create(
            case=case,
            actor=supervisor,
            material=inventory.material,
            submission_id=uuid4(),
            slide_ids=inventory.slide_ids,
        )
    for record in (remaining, repeat):
        with pytest.raises(IntegrityError, match="rejected part"), transaction.atomic():
            record()
    assert Scan.objects.get().pk == CustodyEvent.objects.get().scan_id == matched.scan_id
    assert start(supervisor, case) != inventory.pk
    assert scan(supervisor, scope, f"{case.number}-B1-1").outcome == "matched"


@pytest.mark.django_db(transaction=True)
def test_direct_match_fails_fast_but_wrong_item_observations_do_not_lock_its_case(
    supervisor, case, material, another_case, accessioner, reason
):
    scope = target(another_case, "grossing", another_case.parts.get())
    label = f"{case.number}-A1"
    record = _ready(supervisor, target(case, "embedding", material.block), label)
    issue = raised(accessioner, case, reason, material.part)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            decided(accessioner, issue, "reject", reviewed_material=True)
            direct = pool.submit(other_connection, transaction.atomic(record))
            with pytest.raises(OperationalError) as busy:
                direct.result(timeout=10)
            assert busy.value.__cause__.sqlstate == "55P03"
            wrong = pool.submit(other_connection, partial(scan, supervisor, scope, label))
            assert wrong.result(timeout=10).outcome == "mismatch"
    observed = CustodyEvent.objects.get()
    assert observed.action == "observed" and observed.case_id == case.pk
    assert observed.scan.case_id == another_case.pk and observed.handler_id is None
    assert scan(supervisor, scope, "Unknown").outcome == "unknown"
    assert CustodyEvent.objects.get(case_id=None).action == "observed"


@pytest.mark.django_db(transaction=True)
def test_new_inventory_and_verification_require_read_committed(case, material, supervisor):
    match = _ready(supervisor, target(case, "embedding", material.block), f"{case.number}-A1")
    inventory = partial(
        Inventory.objects.create,
        case=case,
        actor=supervisor,
        material="a" * 64,
        slide_ids=[material.slide.pk],
        submission_id=uuid4(),
    )
    for write in (match, inventory):
        with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            write()
    assert not Scan.objects.exists() and not Inventory.objects.exists()
