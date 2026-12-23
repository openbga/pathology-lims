"""Submitting an order: who may, for whom and from where, what is kept, and what is refused."""

import datetime
import json
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from accounts.models import User
from cases.models import Case
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, PortalAccess
from core import patient_information
from core.models import AuditEvent
from labels.tests.test_concurrency import waiting
from portal_orders.models import MARKED, PortalOrder, PortalOrderCounter
from portal_orders.rights import ordering_right, orders_for
from portal_orders.services import SpecimenError, submit_order

from .conftest import PATIENT_TEXT, link

pytestmark = pytest.mark.django_db


def refusal(submit, **changes):
    with pytest.raises(ValidationError) as caught:
        submit(**changes)
    assert not PortalOrder.objects.exists() and not PortalOrderCounter.objects.exists()
    return caught.value.message_dict


def test_an_order_keeps_the_original_request(submit, orderer, clinic, north, hale, details):
    order = submit()
    order.refresh_from_db()
    assert order.number == "RQ-000001" and submit().number == "RQ-000002"
    assert (order.client, order.site, order.ordering_clinician) == (clinic, north, hale)
    assert order.submitted_by == orderer and order.submitted_at <= timezone.now()
    assert order.specimens == details["specimens"]
    assert not Case.objects.exists()
    # The directory changes later; the request does not.
    Client.objects.update(name="Renamed Clinic")
    ClientSite.objects.update(name="Renamed Office", address_line1="9 Other Street")
    Clinician.objects.update(family_name="Renamed")
    order.refresh_from_db()
    assert order.client_name == "Example Clinic" and order.site_name == "North Office"
    assert order.client_address == "2 Example Street" and order.client_phone == "555-0100"
    assert order.clinician_name == "Avery Example-Hale, MD" and order.sex_name == "Female"


def test_the_history_names_no_patient(submit, orderer):
    order = submit()
    event = AuditEvent.objects.get(object_type="portal_orders.portalorder")
    assert (event.action, event.actor, event.object_id) == (
        "portal_order.submitted",
        orderer,
        str(order.pk),
    )
    assert event.after["number"] == order.number and event.after["specimens"] == 2
    text = json.dumps([event.before, event.after])
    assert not [value for value in PATIENT_TEXT if value in text]
    assert "Changing pigmented" not in text
    assert patient_information.fields_of("portal_orders.portalorder") == set(MARKED)
    assert str(order) == order.number


def test_an_order_is_never_changed_or_deleted(submit):
    order = submit()
    for change in (
        lambda: PortalOrder.objects.filter(pk=order.pk).update(clinical_history="Other"),
        lambda: PortalOrder.objects.filter(pk=order.pk).delete(),
        lambda: PortalOrderCounter.objects.update(last=0),
        lambda: PortalOrderCounter.objects.all().delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    order.refresh_from_db()
    assert order.clinical_history == "Changing pigmented lesion."


def test_report_access_alone_gives_no_right_to_order(submit, orderer, make_user, clinic):
    submit()
    PortalAccess.objects.filter(user=orderer).update(ordering_clinician=None)
    unset = make_user("no-access", client=clinic)
    staff = make_user("staff", "admin")
    for actor in (orderer, unset, staff, AnonymousUser()):
        with pytest.raises(PermissionDenied):
            submit(actor=actor)
    assert ordering_right(orderer) is None and not orders_for(None).exists()
    assert PortalOrder.objects.count() == 1


@pytest.mark.parametrize(
    "withdraw",
    [
        lambda: Clinician.objects.update(is_active=False),
        lambda: ClinicianAffiliation.objects.update(is_active=False),
        lambda: Client.objects.update(is_active=False),
        lambda: PortalAccess.objects.update(ends_at=timezone.now() - datetime.timedelta(days=1)),
        lambda: PortalAccess.objects.update(whole_organization=False),
        lambda: User.objects.filter(username="orderer").update(is_active=False),
    ],
    ids=["clinician", "link", "organization", "ended", "no scope", "account"],
)
def test_the_right_ends_with_what_it_rests_on(submit, orderer, withdraw):
    order = submit()
    assert orders_for(ordering_right(orderer)).get() == order
    withdraw()
    current = User.objects.get(pk=orderer.pk)
    assert ordering_right(current) is None
    with pytest.raises(PermissionDenied):
        submit(actor=current)


def test_a_moved_account_loses_the_right_whatever_path_moves_it(orderer, hospital, hale, clinic):
    link(hale, hospital)
    User.objects.filter(pk=orderer.pk).update(client=hospital)
    assert PortalAccess.objects.get(user=orderer).ordering_clinician is None
    User.objects.filter(pk=orderer.pk).update(client=clinic)
    assert ordering_right(User.objects.get(pk=orderer.pk)) is None


def test_the_sites_are_those_of_both_the_access_and_the_clinician(
    submit, orderer, hale, clinic, north, south, hospital
):
    foreign = ClientSite.objects.create(client=hospital, name="Hospital Office")
    assert "site" in refusal(submit, site=foreign.pk)
    unsited, at_north, at_south = submit(site=None), submit(), submit(site=south.pk)
    access = PortalAccess.objects.get(user=orderer)

    def readable():
        return set(orders_for(ordering_right(orderer)))

    assert readable() == {unsited, at_north, at_south}
    # The clinician works at one site only.
    ClinicianAffiliation.objects.update(is_active=False)
    link(hale, clinic, south)
    assert readable() == {at_south}
    for site in (None, north.pk):
        with pytest.raises(ValidationError) as caught:
            submit(site=site)
        assert "site" in caught.value.message_dict
    # The access lists one site only, and the clinician works everywhere.
    ClinicianAffiliation.objects.update(is_active=True)
    PortalAccess.objects.filter(pk=access.pk).update(whole_organization=False)
    access.sites.add(north)
    assert readable() == {at_north}
    for site in (None, south.pk):
        with pytest.raises(ValidationError):
            submit(site=site)
    ClientSite.objects.filter(pk=north.pk).update(is_active=False)
    assert ordering_right(orderer) is None


def test_another_clinicians_orders_stay_apart(submit, orderer, clinic, make_user):
    submit()
    other = Clinician.objects.create(family_name="Example-Moreno")
    link(other, clinic)
    PortalAccess.objects.filter(user=orderer).update(ordering_clinician=other)
    right = ordering_right(User.objects.get(pk=orderer.pk))
    assert right.clinician == other and not orders_for(right).exists()


def test_what_the_order_must_say(submit, sex):
    today = timezone.localdate()
    later = today + datetime.timedelta(days=2)
    assert set(refusal(submit, family_name=" ", requested_examination="")) == {
        "family_name",
        "requested_examination",
    }
    assert "birth_date" in refusal(submit, birth_date=None, patient_identifier="")
    assert "birth_date" in refusal(submit, birth_date=datetime.date(2026, 3, 3))
    assert "birth_date" in refusal(submit, birth_date=datetime.date(196, 4, 17))
    assert "collected_on" in refusal(submit, collected_on=datetime.date(26, 3, 2))
    assert "collected_on" in refusal(submit, collected_on=later)
    assert "collected_on" in refusal(submit, collected_on=None)
    # 02:30 on 2026-03-08 does not exist in New York, the default zone.
    skipped = {
        "collected_on": datetime.date(2026, 3, 8),
        "collected_time": datetime.time(2, 30),
    }
    assert "collected_time" in refusal(submit, **skipped)
    assert "clinical_history" in refusal(submit, clinical_history="x" * 4001)
    type(sex).objects.filter(pk=sex.pk).update(is_active=False)
    assert "sex" in refusal(submit)


def test_a_patient_without_a_date_of_birth_needs_a_number(submit):
    assert submit(birth_date=None).birth_date is None


def test_a_character_the_requisition_cannot_print_is_refused_on_its_field(submit):
    assert set(refusal(submit, given_names="\u4e2d", clinical_history="\U0001f600")) == {
        "given_names",
        "clinical_history",
    }
    row = {"source": "Skin", "laterality": "", "containers": 1}
    for wrong in (
        {"source": "\U0001f600"},
        {"source": " "},
        {"containers": 0},
        {"laterality": "x"},
    ):
        with pytest.raises(SpecimenError) as caught:
            submit(specimens=[row, {**row, **wrong}])
        assert caught.value.index == 1
        assert set(caught.value.error.message_dict) == set(wrong)
    for rows in ([], [row] * 51):
        with pytest.raises(ValidationError):
            submit(specimens=rows)
    assert not PortalOrder.objects.exists()


def test_a_form_sent_twice_makes_one_order(orderer, details, make_user, clinic, hale):
    form = uuid.uuid4()
    first, created = submit_order(actor=orderer, submission_id=form, **details)
    assert created
    again, created = submit_order(actor=orderer, submission_id=form, **details)
    assert again == first and not created
    # Changed and sent again (after Back), it is refused rather than taken as the first.
    with pytest.raises(ValidationError, match=first.number):
        submit_order(
            actor=orderer, submission_id=form, **{**details, "clinical_history": "Something else"}
        )
    colleague = make_user("colleague", client=clinic)
    PortalAccess.objects.create(
        user=colleague, client=clinic, whole_organization=True, ordering_clinician=hale
    )
    with pytest.raises(ValidationError, match="no longer available"):
        submit_order(actor=colleague, submission_id=form, **details)
    assert PortalOrder.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_same_form_sent_at_once_makes_one_order(orderer, details):
    form = uuid.uuid4()

    def send(_):
        try:
            return submit_order(actor=orderer, submission_id=form, **details)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    assert {order.number for order, _ in results} == {"RQ-000001"}
    assert sorted(created for _, created in results) == [False, True]


@pytest.mark.django_db(transaction=True)
def test_a_clinician_retired_while_an_order_waits_refuses_it(orderer, details, hale):
    """The change holds the clinician's row; the order waits for it, then reads the right again."""
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            Clinician.objects.filter(pk=hale.pk).update(is_active=False)
            order = waiting(
                pool, submit_order, actor=orderer, submission_id=uuid.uuid4(), **details
            )
        with pytest.raises(PermissionDenied):
            order.result(timeout=10)
    assert not PortalOrder.objects.exists()
