"""An import beside another change: the second waits for the first and then sees it. Synthetic."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.db import transaction

from catalog.models import Fixative
from catalog.services import update_fixative
from clients.clinicians import add_affiliation, create_clinician
from clients.models import Client
from clients.services import create_client, update_client
from dataimport import importing
from dataimport.kinds import BY_SLUG
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .support import as_file

pytestmark = pytest.mark.django_db(transaction=True)


def ready(slug, actor, *rows):
    """The import of these rows as previewed now."""
    file, kind = as_file(*rows), BY_SLUG[slug]
    plan = importing.preview(kind, actor=actor, file=file)
    assert not plan.failed and plan.changes_anything
    return partial(
        importing.import_file,
        kind,
        actor=actor,
        file=file,
        outcome=plan.outcome,
        reason="Corrected list",
    )


def second_waits(first, second):
    """Run `second` while `first` is not committed yet; its future, once `first` is."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first()
            pid, waiting = submit(pool, second)
            wait_for_block(pid, backend_pid(), waiting)
        return waiting.exception(timeout=WAIT)


def test_an_import_waits_for_an_edit_and_is_reviewed_again(keeper):
    record = Fixative.objects.create(code="FORM", name="Example formalin")
    act = ready("fixatives", keeper, ["code", "name"], ["FORM", "Renamed"])
    edit = partial(
        update_fixative,
        actor=keeper,
        fixative_id=record.pk,
        expected_revision=1,
        reason="Edited",
        name="Edited",
    )
    assert isinstance(second_waits(edit, act), importing.Refused)
    assert Fixative.objects.get().name == "Edited"


def test_an_edit_waits_for_an_import_and_is_refused(keeper, clinic):
    act = ready("organizations", keeper, ["account_code", "city"], ["EXCLIN", "Newtown"])
    edit = partial(
        update_client,
        actor=keeper,
        client_id=clinic.pk,
        expected_revision=1,
        reason="Edited",
        phone="555-0100",
    )
    assert "changed" in str(second_waits(act, edit))
    clinic.refresh_from_db()
    assert (clinic.city, clinic.phone, clinic.revision) == ("Newtown", "", 2)


def test_two_people_adding_the_same_organization_make_one(keeper):
    act = ready("organizations", keeper, ["account_code", "name"], ["NEW", "Example New"])
    other = partial(create_client, actor=keeper, name="Example New", account_number="NEW")
    assert isinstance(second_waits(other, act), importing.Refused)
    assert Client.objects.count() == 1


def test_the_same_import_twice_saves_once(keeper):
    act = ready("fixatives", keeper, ["code", "name"], ["NEW", "Example new"])
    # Nothing but the new row itself makes the second wait; it is then refused by its code.
    assert isinstance(second_waits(act, act), importing.Refused)
    assert Fixative.objects.count() == 1


def test_a_parent_is_locked_in_order_with_the_rows_own_organizations(keeper, clinic):
    """As a sign-out locks organizations, in ascending id: neither ends in a deadlock."""
    child = Client.objects.create(name="Example Unit", account_number="UNIT")
    assert clinic.pk < child.pk
    act = ready(
        "organizations", keeper, ["account_code", "parent_account_code"], ["UNIT", "EXCLIN"]
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Client.objects.select_for_update().get(pk=clinic.pk)
            pid, waiting = submit(pool, act)
            wait_for_block(pid, backend_pid(), waiting)
            # The import holds nothing this change needs next.
            Client.objects.select_for_update(nowait=True).get(pk=child.pk)
        waiting.result(timeout=WAIT)
    child.refresh_from_db()
    assert child.parent_id == clinic.pk


def test_a_new_link_and_an_import_of_the_same_clinician_both_finish(keeper, clinic, scheme):
    annex = Client.objects.create(name="Example Annex", account_number="ANNEX")
    clinician = create_clinician(
        actor=keeper, client_id=clinic.pk, family_name="Sample", identifiers=[(scheme, "7")]
    )
    header = ["identifiers", "phone", "account_codes"]
    act = ready("clinicians", keeper, header, ["LOCAL:7", "555-0100", "EXCLIN"])
    link = partial(add_affiliation, actor=keeper, clinician_id=clinician.pk, client_id=annex.pk)
    second_waits(link, act)
    assert clinician.affiliations.count() == 2
