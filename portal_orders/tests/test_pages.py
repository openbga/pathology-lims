"""The portal's Orders pages and the staff pages: who reaches them, what they show, and the access
record each read leaves."""

import re
import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.confirmation import PASSWORD_FIELD
from clients.models import ClientSite, PortalAccess
from clients.tests.conftest import PASSWORD
from core import patient_information
from core.models import AccessRecord, RevealConfirmationRule, UserPreference
from labels.tests.test_services import pdf_text
from portal_orders import portal_views
from portal_orders.models import PortalOrder

from .conftest import FAMILY, GIVEN, IDENTIFIER, PATIENT_TEXT, REFERENCE

pytestmark = pytest.mark.django_db
LIST, NEW = reverse("portal:orders"), reverse("portal:order-new")


def page(name, order):
    return reverse(name, args=[order.number])


def reads(user):
    return list(
        AccessRecord.objects.filter(account=user)
        .order_by("occurred_at", "pk")
        .values_list("kind", "object_type", "object_id")
    )


@pytest.fixture
def portal(client, orderer):
    client.force_login(orderer)
    return client


@pytest.fixture
def filled(details):
    """What a browser posts for `details`, with the empty last specimen a practice left."""
    values = {
        key: value for key, value in details.items() if key not in {"specimens", "collected_time"}
    }
    values |= {"submission_id": str(uuid.uuid4()), "collected_time": "09:30"}
    rows = [*details["specimens"], {"source": "", "laterality": "", "containers": 1}]
    values["specimen-TOTAL_FORMS"], values["specimen-INITIAL_FORMS"] = len(rows), 0
    for index, row in enumerate(rows):
        values |= {f"specimen-{index}-{name}": value for name, value in row.items()}
    return values


def test_submit_view_and_print_an_order(portal, orderer, filled, renderer, lab):
    form = portal.get(NEW)
    assert form.status_code == 200 and "no-store" in form["Cache-Control"]
    assert b"Avery Example-Hale, MD" in form.content
    response = portal.post(NEW, filled)
    order = PortalOrder.objects.get()
    assert response.status_code == 302 and response.url == page("portal:order", order)
    assert len(order.specimens) == 2 and order.collected_time.hour == 9
    shown = portal.get(response.url)
    body = shown.content.decode()
    assert "no-store" in shown["Cache-Control"] and "data-vr-forget-content" in body
    for text in (*PATIENT_TEXT, REFERENCE, "Skin of left forearm, shave", "North Office", "EX-1"):
        assert text in body
    pdf = portal.get(page("portal:order-requisition", order))
    assert pdf["Content-Type"] == "application/pdf" and "no-store" in pdf["Cache-Control"]
    assert f'filename="{order.number}.pdf"' in pdf["Content-Disposition"]
    text = pdf_text(b"".join(pdf))
    for value in (
        order.number,
        *PATIENT_TEXT,
        REFERENCE,
        "Example Pathology Laboratory",
        "Avery Example-Hale, MD",
        "North Office",
        "Changing pigmented lesion.",
        "Skin of scalp, punch",
        "2026-03-02 09:30",
        "Page 1 of 1",
    ):
        assert value in text
    target = ("portal_orders.portalorder", str(order.pk))
    assert reads(orderer) == [("record", *target), ("file", *target)]
    # Sent again, the same form opens the order it made.
    again = portal.post(NEW, filled, follow=True)
    assert again.redirect_chain[0][0] == response.url and PortalOrder.objects.count() == 1
    assert b"already submitted as RQ-000001" in again.content


def test_a_requisition_that_cannot_be_made_is_not_recorded_as_read(
    portal, orderer, submit, monkeypatch, caplog
):
    from core.pdf import RenderError

    def fail(order):
        raise RenderError

    monkeypatch.setattr(portal_views, "render_pdf", fail)
    response = portal.get(page("portal:order-requisition", submit()))
    assert response.status_code == 500 and b"could not be made" in response.content
    assert not reads(orderer) and FAMILY not in caplog.text


def test_typing_survives_adding_a_specimen_and_a_refusal(portal, filled):
    grown = portal.post(NEW, {**filled, "add_specimen": "1", "family_name": ""})
    assert grown.status_code == 200 and len(grown.context["formset"].forms) == 4
    assert (
        b"Skin of scalp, punch" in grown.content and b"This field is required" not in grown.content
    )
    filled["specimen-1-source"] = "\U0001f600"
    refused = portal.post(NEW, {**filled, "birth_date": "", "patient_identifier": ""})
    assert "birth_date" not in refused.context["form"].errors  # the specimen is refused first
    assert refused.context["formset"].forms[1].errors["source"]
    filled["specimen-1-source"] = "Skin of scalp"
    refused = portal.post(NEW, {**filled, "birth_date": "", "patient_identifier": ""})
    assert refused.context["form"].errors["birth_date"]
    assert b"Changing pigmented lesion." in refused.content and b"Skin of scalp" in refused.content
    # A gap between specimens, and none at all.
    gap = portal.post(NEW, {**filled, "specimen-0-source": "", "specimen-0-laterality": ""})
    assert gap.context["formset"].forms[0].errors["source"]
    alone = {
        key: value for key, value in filled.items() if not re.match(r"specimen-[12]-", key)
    } | {"specimen-TOTAL_FORMS": 1, "specimen-0-source": "", "specimen-0-laterality": ""}
    none = portal.post(NEW, alone)
    assert none.context["formset"].non_form_errors() and not PortalOrder.objects.exists()


def test_browsers_keep_no_patient_details_typed_here(portal):
    body = portal.get(NEW).content.decode()
    for name in (
        "family_name",
        "given_names",
        "birth_date",
        "patient_identifier",
        "submitter_reference",
        "clinical_history",
        "clinical_diagnosis",
        "specimen-0-source",
    ):
        control = re.search(rf'<(?:input|textarea)[^>]*name="{name}"[^>]*>', body)[0]
        assert 'autocomplete="off"' in control, name


@pytest.mark.parametrize("total", ["-5", "-1", "50", "51", "999999", "x"])
def test_a_forged_specimen_count_is_answered(portal, filled, total):
    for extra in ({"add_specimen": "1"}, {}):
        response = portal.post(NEW, {**filled, "specimen-TOTAL_FORMS": total, **extra})
        assert response.status_code == 200
    assert not PortalOrder.objects.exists()


@pytest.mark.parametrize("number", ["%00", "RQ-000001%00", "RQ-1", "rq-000001", "RQ-" + "9" * 40])
def test_an_address_that_names_no_order_is_not_found(portal, client, submit, viewer, number):
    submit()
    addresses = [f"/portal/orders/{number}/", f"/portal/orders/{number}/requisition/"]
    assert [portal.get(address).status_code for address in addresses] == [404, 404]
    client.force_login(viewer)
    addresses = [f"/portal-orders/{number}/", f"/portal-orders/{number}/requisition/"]
    assert [client.get(address).status_code for address in addresses] == [404, 404]


def test_the_form_offers_only_the_sites_of_the_account(portal, orderer, north, south, hospital):
    ClientSite.objects.create(client=hospital, name="Hospital Office")

    def offered():
        return [label for _, label in portal.get(NEW).context["form"].fields["site"].choices]

    assert offered() == ["No site", "North Office", "South Office"]
    access = PortalAccess.objects.get(user=orderer)
    PortalAccess.objects.filter(pk=access.pk).update(whole_organization=False)
    access.sites.add(north)
    assert offered() == ["Choose a site", "North Office"]


def test_an_account_without_the_right_reaches_no_order(client, submit, orderer, make_user, clinic):
    order = submit()
    PortalAccess.objects.filter(user=orderer).update(ordering_clinician=None)
    client.force_login(orderer)
    empty = client.get(LIST)
    main = empty.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]  # without the page help
    assert b"Ordering is not set up" in main and b"New order" not in main
    assert order.number.encode() not in empty.content
    assert client.get(NEW).status_code == 403 and client.post(NEW, {}).status_code == 403
    for name in ("portal:order", "portal:order-requisition"):
        assert client.get(page(name, order)).status_code == 404
    assert not reads(orderer)
    client.force_login(make_user("inside", "supervisor"))
    for address in (
        LIST,
        NEW,
        page("portal:order", order),
        page("portal:order-requisition", order),
    ):
        assert client.get(address).status_code == 403
    client.logout()
    assert client.get(LIST).status_code == 302


def test_another_organizations_order_does_not_exist(client, submit, make_user, hospital, hale):
    from .conftest import link

    order = submit()
    link(hale, hospital)  # the same clinician works at both
    other = make_user("other-orderer", client=hospital)
    PortalAccess.objects.create(
        user=other, client=hospital, whole_organization=True, ordering_clinician=hale
    )
    client.force_login(other)
    assert order.number.encode() not in client.get(LIST).content
    assert not client.post(LIST, {"q": FAMILY}).context["page_obj"].object_list
    for name in ("portal:order", "portal:order-requisition"):
        assert client.get(page(name, order)).status_code == 404
    assert not reads(other)


def test_the_right_is_read_again_on_each_request(portal, submit, hale):
    order = submit()
    assert portal.get(page("portal:order", order)).status_code == 200
    type(hale).objects.filter(pk=hale.pk).update(is_active=False)
    for name in ("portal:order", "portal:order-requisition"):
        assert portal.get(page(name, order)).status_code == 404
    assert portal.get(NEW).status_code == 403


def test_search_never_travels_in_the_address_and_records_each_name_shown(portal, orderer, submit):
    order = submit()
    submit(family_name="Zzother", given_names="Sam", submitter_reference="REF-78")
    for query in (order.number.lower(), REFERENCE.lower(), f"{FAMILY}, {GIVEN}", GIVEN[:4]):
        found = portal.post(LIST, {"q": query})
        assert [row.number for row in found.context["page_obj"]] == [order.number]
        for attribute in re.findall(r'(?:href|action|src)="([^"]*)"', found.content.decode()):
            assert query not in attribute
    assert reads(orderer) == [("revealed", "portal_orders.portalorder", str(order.pk))] * 4
    for query in ("REF-7", IDENTIFIER, "ZzNoMatch"):
        missed = portal.post(LIST, {"q": query})
        assert not missed.context["page_obj"].object_list and query.encode() not in missed.content
    refused = portal.post(LIST, {"q": FAMILY, "sort": FAMILY})
    assert b"These filters cannot be applied" in refused.content
    assert FAMILY.encode() not in refused.content
    assert patient_information.protects(refused.wsgi_request)
    moved = portal.get(LIST, {"q": FAMILY})
    assert moved.status_code == 302 and moved.url == LIST
    assert len(reads(orderer)) == 4
    assert FAMILY not in str(list(UserPreference.objects.filter(user=orderer).values()))


def test_the_lists_take_the_same_queries_for_one_order_or_many(portal, client, submit, make_user):
    submit()

    def count(browser, address):
        with CaptureQueriesContext(connection) as queries:
            assert browser.get(address).status_code == 200
        return len(queries)

    portal.get(LIST)
    before = count(portal, LIST)
    for _ in range(4):
        submit()
    assert count(portal, LIST) == before
    client.force_login(make_user("reader", "supervisor"))
    address = reverse("portal_orders:list")
    client.get(address)
    before = count(client, address)
    for _ in range(4):
        submit()
    assert count(client, address) == before


# --- Staff -------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["admin", "supervisor", "client_services"])
def test_staff_who_accession_read_the_order_without_the_patient(client, submit, make_user, role):
    order = submit()
    user = make_user("reader", role)
    client.force_login(user)
    listed = client.get(reverse("portal_orders:list"), {"q": order.number})
    detail = client.get(page("portal_orders:detail", order))
    assert "no-store" in listed["Cache-Control"] and "no-store" in detail["Cache-Control"]
    assert order.number.encode() in listed.content and b"Skin of scalp, punch" in detail.content
    for body in (listed.content.decode(), detail.content.decode()):
        assert not [value for value in (*PATIENT_TEXT, REFERENCE) if value in body]
    assert page("portal_orders:requisition", order) not in detail.content.decode()
    assert client.get(page("portal_orders:requisition", order)).status_code == 403
    assert reads(user) == [("record", "portal_orders.portalorder", str(order.pk))]
    # A patient's name finds nothing here.
    assert not client.get(reverse("portal_orders:list"), {"q": FAMILY}).context["page_obj"]


@pytest.mark.parametrize("role", ["histotechnologist", "pathologist", "billing"])
def test_other_staff_and_clients_read_no_order_here(client, submit, orderer, make_user, role):
    order = submit()
    for user in (make_user("reader", role), orderer):
        client.force_login(user)
        for address in (
            reverse("portal_orders:list"),
            page("portal_orders:detail", order),
            page("portal_orders:requisition", order),
        ):
            assert client.get(address).status_code == 403


def test_the_requisition_needs_the_capability_and_is_recorded(
    client, submit, viewer, renderer, lab
):
    order = submit()
    client.force_login(viewer)
    assert (
        page("portal_orders:requisition", order)
        in client.get(page("portal_orders:detail", order)).content.decode()
    )
    pdf = client.get(page("portal_orders:requisition", order))
    assert FAMILY in pdf_text(b"".join(pdf)) and "no-store" in pdf["Cache-Control"]
    assert [kind for kind, _, _ in reads(viewer)] == ["record", "file"]
    assert client.get(reverse("portal_orders:requisition", args=["RQ-999999"])).status_code == 404


@pytest.mark.confirmation
def test_the_requisition_waits_for_confirm_it_is_you(client, submit, viewer, renderer, lab):
    order = submit()
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    client.force_login(viewer)
    address, back = page("portal_orders:requisition", order), page("portal_orders:detail", order)
    assert client.get(address, HTTP_REFERER=back).status_code == 302
    assert not reads(viewer)
    answer = client.post(
        reverse("account-confirm-reveal"), {PASSWORD_FIELD: PASSWORD, "next": back}
    )
    assert answer.url == back and client.get(address)["Content-Type"] == "application/pdf"
    assert reads(viewer) == [("file", "portal_orders.portalorder", str(order.pk))]
