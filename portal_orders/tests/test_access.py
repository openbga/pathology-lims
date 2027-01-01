"""The laboratory lets a portal account submit orders for a clinician: who may set it, which
clinician is accepted, and what ends it. And the demonstration's own orders."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date
from clients.models import ClientSite, Clinician, PortalAccess
from clients.services import set_portal_access
from core.models import AuditEvent
from labels.tests.test_concurrency import waiting
from portal_orders.models import OrderAccession, OrderClosing, PortalOrder
from portal_orders.rights import ordering_right

from .conftest import link

pytestmark = pytest.mark.django_db


@pytest.fixture
def account(make_user, clinic):
    return make_user("new-account", client=clinic)


def grant(actor, account, clinician, **changes):
    values = {
        "expected_client_id": account.client_id,
        "whole_organization": True,
        "ordering_clinician": clinician,
        **changes,
    }
    return set_portal_access(actor=actor, user_id=account.pk, **values)


def test_staff_choose_the_clinician_and_the_choice_is_audited(make_user, account, hale):
    keeper = make_user("keeper", "client_services")
    access = grant(keeper, account, None)
    assert ordering_right(account) is None
    grant(keeper, account, hale, expected_revision=access.revision, reason="The practice asked")
    assert ordering_right(account).clinician == hale
    event = AuditEvent.objects.filter(action="portal_access.set").latest("occurred_at")
    assert event.before["ordering_clinician"] is None
    assert event.after["ordering_clinician"] == hale.pk and event.reason == "The practice asked"
    for role in ("pathologist", "billing", "histotechnologist"):
        with pytest.raises(PermissionDenied):
            grant(make_user(role, role), account, hale, expected_revision=2, reason="Mine")


def test_only_an_active_clinician_of_the_organization_is_accepted(
    make_user, account, hale, hospital, north
):
    keeper = make_user("keeper", "supervisor")
    foreign = Clinician.objects.create(family_name="Example-Foreign")
    link(foreign, hospital)
    unlinked = Clinician.objects.create(family_name="Example-Alone")
    retired = Clinician.objects.create(family_name="Example-Retired", is_active=False)
    link(retired, account.client)
    for clinician in (foreign, unlinked, retired):
        with pytest.raises(ValidationError) as caught:
            grant(keeper, account, clinician)
        assert "ordering_clinician" in caught.value.message_dict
    assert not PortalAccess.objects.filter(user=account).exists()
    sited = Clinician.objects.create(family_name="Example-North")
    link(sited, account.client, north)
    grant(keeper, account, sited)
    right = ordering_right(account)
    assert list(right.sites) == [north] and not right.without_site
    # A clinician retired since stays chosen when something else on the access changes.
    Clinician.objects.filter(pk=sited.pk).update(is_active=False)
    grant(
        keeper,
        account,
        Clinician.objects.get(pk=sited.pk),
        whole_organization=False,
        sites=[north],
        expected_revision=1,
        reason="One site only",
    )
    assert ordering_right(account) is None


def test_the_clinician_must_work_at_a_site_the_account_sees(make_user, account, north, south):
    keeper = make_user("keeper", "supervisor")
    sited = Clinician.objects.create(family_name="Example-North")
    link(sited, account.client, north)
    with pytest.raises(ValidationError) as caught:
        grant(keeper, account, sited, whole_organization=False, sites=[south])
    assert "ordering_clinician" in caught.value.message_dict
    grant(keeper, account, sited, whole_organization=False, sites=[north, south])
    assert list(ordering_right(account).sites) == [north]
    # The clinician moves to another office. Ending the access or taking a site away is not held up
    # by it; adding a site is.
    second = ClientSite.objects.create(client=account.client, name="Second Office")
    third = ClientSite.objects.create(client=account.client, name="Third Office")
    access = PortalAccess.objects.get(user=account)
    grant(
        keeper,
        account,
        sited,
        whole_organization=False,
        sites=[north, second],
        expected_revision=1,
        reason="Two sites",
    )
    change = {"whole_organization": False, "reason": "Leaves today"}
    # Taking away the only site where the clinician works would end ordering: refused.
    with pytest.raises(ValidationError) as caught:
        grant(keeper, account, sited, sites=[second], expected_revision=2, **change)
    assert "ordering_clinician" in caught.value.message_dict
    # Unless that site is inactive, where ordering had already ended.
    with transaction.atomic():
        ClientSite.objects.filter(pk=north.pk).update(is_active=False)
        grant(keeper, account, sited, sites=[second], expected_revision=2, **change)
        transaction.set_rollback(True)
    sited.affiliations.update(is_active=False)
    link(sited, account.client, south)
    with pytest.raises(ValidationError) as caught:
        grant(keeper, account, sited, sites=[north, third], expected_revision=2, **change)
    assert "ordering_clinician" in caught.value.message_dict
    today = laboratory_date(timezone.now())
    grant(
        keeper, account, sited, sites=[north, second], last_day=today, expected_revision=2, **change
    )
    grant(keeper, account, sited, sites=[north], last_day=today, expected_revision=3, **change)
    access.refresh_from_db()
    assert access.ends_at is not None and access.ordering_clinician == sited
    assert list(access.sites.all()) == [north] and ordering_right(account) is None


@pytest.mark.django_db(transaction=True)
def test_deactivating_the_clinician_meanwhile_refuses_the_choice(make_user, account, hale):
    keeper = make_user("keeper", "supervisor")
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            Clinician.objects.filter(pk=hale.pk).update(is_active=False)
            choice = waiting(pool, grant, keeper, account, hale)
        with pytest.raises(ValidationError):
            choice.result(timeout=10)
    assert not PortalAccess.objects.filter(user=account).exists()


def test_the_organization_page_says_when_ordering_does_not_work(
    client, make_user, account, hale, north, south
):
    grant(make_user("keeper", "supervisor"), account, hale)
    access = PortalAccess.objects.get(user=account)
    client.force_login(make_user("reader", "client_services"))
    address = reverse("clients:client-detail", args=[account.client_id])

    def check(works):
        """The page and the rule the portal applies say the same."""
        body = client.get(address).content.decode()
        body = body.split("<main ", 1)[1].split("</main>", 1)[0]
        assert (ordering_right(account) is not None) == works
        assert ("Submits orders for Avery Example-Hale" in body) == works
        assert ("Cannot submit orders for Avery Example-Hale" in body) != works

    check(True)
    everywhere = hale.affiliations.get()
    link(hale, account.client, north)
    type(everywhere).objects.filter(pk=everywhere.pk).update(is_active=False)
    check(True)
    PortalAccess.objects.filter(pk=access.pk).update(whole_organization=False)
    access.sites.add(south)
    check(False)
    access.sites.add(north)
    check(True)
    type(north).objects.filter(pk=north.pk).update(is_active=False)
    check(False)
    type(north).objects.filter(pk=north.pk).update(is_active=True)
    Clinician.objects.filter(pk=hale.pk).update(is_active=False)
    check(False)


def test_the_deactivation_record_says_the_account_ordered(make_user, account, hale):
    from accounts.deactivation import holdings

    grant(make_user("keeper", "supervisor"), account, hale)
    held = holdings(account.pk)["portal"]
    assert held == "Its whole organization, submits orders for a clinician"


def test_the_form_sets_and_clears_the_clinician(client, make_user, account, hale):
    client.force_login(make_user("keeper", "client_services"))
    address = reverse("clients:portal-access-edit", args=[account.client_id, account.pk])
    page = client.get(address)
    assert page.status_code == 200 and b"Submits orders for" in page.content

    def post(clinician, **extra):
        form = client.get(address).context["form"]
        data = {
            name: form[name].value() or ""
            for name in form.fields
            if name not in {"sites", "contact", "ordering_clinician"}
        }
        data |= {"whole_organization": "True", "ordering_clinician": clinician, **extra}
        return client.post(address, data)

    assert post(hale.pk).status_code == 302
    assert PortalAccess.objects.get(user=account).ordering_clinician == hale
    organization = client.get(reverse("clients:client-detail", args=[account.client_id]))
    assert b"Submits orders for" in organization.content
    foreign = Clinician.objects.create(family_name="Example-Foreign")
    refused = post(foreign.pk, reason="Another clinician")
    assert refused.status_code == 200 and refused.context["form"].errors["ordering_clinician"]
    assert post("", reason="No longer orders").status_code == 302
    assert PortalAccess.objects.get(user=account).ordering_clinician is None


def test_the_demonstration_orders(monkeypatch):
    from django.core.management import call_command

    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-demo-password-517")
    call_command("seed_demo")
    orders = PortalOrder.objects.order_by("number")
    assert [order.is_demonstration for order in orders] == [True] * 5
    assert {order.submitted_by.username for order in orders} == {"demo_client"}
    assert ordering_right(User.objects.get(username="demo_client")) is not None
    assert ordering_right(User.objects.get(username="demo_client_site")) is None
    # The first waits for its specimens. The practice sent the fourth in place of the third.
    closing = OrderClosing.objects.get()
    assert (closing.order, closing.replacement) == (orders[2], orders[3])
    assert orders[2].family_name == orders[3].family_name
    # The fifth is linked to a case accessioned without it.
    link = OrderAccession.objects.get()
    assert (link.order, link.made_afterwards) == (orders[4], True)
    assert link.case.patient.family_name == orders[4].family_name
    # Loaded again, an existing demonstration gains nothing, even with the right withdrawn.
    PortalAccess.objects.filter(user__username="demo_client").update(ordering_clinician=None)
    call_command("seed_demo")
    assert orders.count() == 5 and OrderAccession.objects.count() == 1
    assert OrderClosing.objects.count() == 1
    assert ordering_right(User.objects.get(username="demo_client")) is None
