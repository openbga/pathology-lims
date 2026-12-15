"""The pages of the patients app (patients.views): who may open each, that no marked value is drawn
without a reveal, the reveals and their access records, Correct details, Find a patient, the forms
that record and change patients and identifiers, and the Patients list. Synthetic data only."""

import html
import re
from datetime import date
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import Group, Permission
from django.test import Client as DjangoClient
from django.urls import reverse

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY, ROLES
from catalog.models import SexValue
from clients.models import Client, IdentifierScheme
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from patients.ages import age_text, lab_today, years_before
from patients.models import Patient, PatientIdentifier, format_number
from patients.services import (
    DuplicateIdentifier,
    add_identifier,
    create_patient,
    set_identifier_status,
    set_patient_status,
    update_patient,
)

from .support import row_of

pytestmark = pytest.mark.django_db

PASSWORD = "test-password-729!"
CONFIRM = "/account/confirm-reveal/"
KEEPERS = ("admin", "supervisor", "client_services")

# The marked values of the patient the tests record, each distinctive, and the pieces of them that
# a page must not carry either (the digits of the identifier, the year of birth).
DETAILS = {
    "family_name": "Zzfamily",
    "given_names": "Qqgiven",
    "other_names": "Xxother",
    "birth_date": date(1961, 4, 17),
    "address_line1": "1 Zzstreet",
    "city": "Zzcity",
    "region": "Zzregion",
    "postal_code": "Z9Z9",
    "country": "Zzland",
    "phone": "555-0177",
}
ISSUER = "Example Issuer"
VALUE = "DEMO-ZZ-778899"
MARKED = (
    "zzfamily",
    "qqgiven",
    "xxother",
    "1961",
    "19610417",  # the whole birth date as basic ISO (Ymd) digits
    "zzstreet",
    "zzcity",
    "zzregion",
    "z9z9",
    "zzland",
    "555-0177",
    "778899",
    "demo-zz",
    "demozz",
    "zzmovedcity",
)
MASKED = "····8899"


# --- Fixtures -----------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def capability():
    return Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")


@pytest.fixture
def make_user(db):
    def make(name, *roles, grant=False, client=None, password=None):
        user = User.objects.create_user(name, f"{name}@example.invalid", password, client=client)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        if grant:
            user.user_permissions.add(capability())
        return user

    return make


@pytest.fixture
def female(db):
    return SexValue.objects.create(code="F", name="Female", position=10)


@pytest.fixture
def unknown(db):
    return SexValue.objects.create(code="U", name="Unknown", position=90, means_unknown=True)


@pytest.fixture
def scheme(db):
    return IdentifierScheme.objects.create(kind="patient", code="MRN", name="Medical record number")


@pytest.fixture
def other_scheme(db):
    return IdentifierScheme.objects.create(kind="patient", code="NHS", name="Health number")


@pytest.fixture
def holder(make_user):
    """Accessioning and client services with the permission: records, corrects, reveals."""
    return make_user("holder-keeper", "client_services", grant=True)


@pytest.fixture
def keeper(make_user):
    """Accessioning and client services without the permission."""
    return make_user("plain-keeper", "client_services")


@pytest.fixture
def reader(make_user):
    """A histotechnologist with the permission: reveals, changes nothing."""
    return make_user("holder-histotech", "histotechnologist", grant=True)


@pytest.fixture
def billing(make_user):
    return make_user("plain-billing", "billing")


@pytest.fixture
def admin(make_user):
    return make_user("plain-admin", "admin")


@pytest.fixture
def admin_holder(make_user):
    return make_user("holder-admin", "admin", grant=True)


@pytest.fixture
def grant_only(make_user):
    return make_user("grant-only", grant=True)


@pytest.fixture
def portal(make_user, db):
    organization = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    return make_user("portal-account", client=organization, grant=True)


@pytest.fixture
def recorder(make_user):
    return make_user("recorder", "client_services")


def record(actor, sex, scheme, *, identifier=(ISSUER, VALUE), **changes):
    """A patient recorded through the service, with a marked value in every marked field, read
    back as the row (the service returns facts only: a test reads the row)."""
    details = {**DETAILS, **changes, "sex": sex.pk}
    identifiers = [(scheme.pk, *identifier)] if identifier else []
    return row_of(create_patient(actor=actor, identifiers=identifiers, **details))


@pytest.fixture
def patient(recorder, female, unknown, scheme):
    return record(recorder, female, scheme)


@pytest.fixture
def identifier(patient):
    return patient.identifiers.get()


def sign_in(client, user):
    """A real sign-in, for the tests of Confirm it is you."""
    response = client.post(reverse("account_login"), {"login": user.username, "password": PASSWORD})
    assert response.status_code == 302, response.content[:500]


def logged_in(user):
    client = DjangoClient()
    client.force_login(user)
    return client


def ask_on():
    return RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)


def whole(response):
    return html.unescape(response.content.decode())


def text(response):
    """The page's own content: what is inside <main>, without the menu and the help panel (whose
    wording names the buttons of other pages)."""
    page = whole(response)
    start = page.find("<main")
    end = page.find("</main>")
    return page[start:end] if start != -1 and end != -1 else page


def assert_unmarked(response, *, typed=(), allow=()):
    """No marked value in the page. `typed` is what the person just posted, which the form shows
    again in its field; those inputs are taken out before looking."""
    page = whole(response)
    for value in typed:
        page = page.replace(f'value="{value}"', "")
    # The signed-in account's own id (data-vr-user, on the body tag and the help panel) is a
    # sequence number, not a patient's: once a run has made enough accounts it can equal a marked
    # value (an account with id 1961 reads as the birth year 1961).
    page = re.sub(r'\sdata-vr-user="[^"]*"', "", page)
    page = page.lower()
    for marked in MARKED:
        if marked in allow:
            continue
        # A marked value as such: one that starts or ends with a digit is not taken from a
        # longer run of digits (the microseconds of a history time can read ...791961...).
        before = r"(?<![0-9])" if marked[0].isdigit() else ""
        after = r"(?![0-9])" if marked[-1].isdigit() else ""
        found = re.search(f"{before}{re.escape(marked)}{after}", page)
        assert found is None, f"{marked!r} is in the page"


def tag(page, name):
    """The opening tag of the form control called `name`."""
    found = re.search(rf'<(?:input|textarea|select)\b[^>]*\bname="{re.escape(name)}"[^>]*>', page)
    assert found, f"no control called {name}"
    return found.group(0)


def edit_data(patient, **changes):
    data = {
        "family_name": patient.family_name,
        "given_names": patient.given_names,
        "other_names": patient.other_names,
        "sex": patient.sex_id,
        "birth_date": patient.birth_date.isoformat() if patient.birth_date else "",
        "address_line1": patient.address_line1,
        "address_line2": patient.address_line2,
        "city": patient.city,
        "region": patient.region,
        "postal_code": patient.postal_code,
        "country": patient.country,
        "phone": patient.phone,
        "expected_revision": patient.revision,
        "reason": "Corrected from the requisition",
    }
    if patient.birth_date_estimated:
        data["birth_date_estimated"] = "on"
    data.update(changes)
    return data


def new_data(sex, scheme, **changes):
    data = {
        "family_name": "Zzsecond",
        "given_names": "Qqother",
        "sex": sex.pk,
        "identifier_scheme": scheme.pk,
        "identifier_issuer": "Another Issuer",
        "identifier_value": "DEMO-ZZ-778899",
    }
    data.update(changes)
    return data


def find_identifier(client, value, **extra):
    return client.post(
        reverse("patients:find"), {"search": "identifier", "find-text": value, **extra}
    )


def find_name(client, family_name, **extra):
    return client.post(
        reverse("patients:find"), {"search": "name", "name-family_name": family_name, **extra}
    )


def numbers(response):
    return [row["facts"].number for row in response.context["results"]]


def access(kind=None):
    rows = AccessRecord.objects.all()
    return rows.filter(kind=kind) if kind else rows


def events(action):
    return AuditEvent.objects.filter(action=action).order_by("occurred_at")


# --- Who may open what --------------------------------------------------------------------------

READ, KEEP, CORRECT, VIEW = "read", "keep", "correct", "view"


def audiences(make_user):
    """Every staff role with and without the permission, a permission without a role, and a client
    portal account holding the permission: (label, user, rights it should have)."""
    rows = []
    for role in ROLES:
        for grant in (False, True):
            label = f"{role}{'+grant' if grant else ''}"
            user = make_user(f"aud-{label}", role, grant=grant)
            rights = {READ}
            if role in KEEPERS:
                rights.add(KEEP)
            if grant:
                rights.add(VIEW)
                if role in KEEPERS:
                    rights.add(CORRECT)
            rows.append((label, user, rights))
    rows.append(("grant-only", make_user("aud-grant-only", grant=True), set()))
    organization = Client.objects.create(name="Example Practice", account_number="EXPRAC")
    portal = make_user("aud-portal", client=organization, grant=True)
    rows.append(("portal", portal, set()))
    return rows


def routes(patient, identifier):
    """(label, method, address, data, right a signed-in account needs)."""
    pk = patient.pk
    find = reverse("patients:find")
    reveal = reverse("patients:reveal", args=[pk, "name"])
    return [
        ("list", "get", reverse("patients:list"), None, READ),
        ("find", "get", find, None, READ),
        ("find-by-identifier", "post", find, {"search": "identifier", "find-text": "PT-9"}, READ),
        ("find-by-name", "post", find, {"search": "name", "name-family_name": "Zz"}, VIEW),
        ("detail", "get", reverse("patients:detail", args=[pk]), None, READ),
        ("create", "get", reverse("patients:create"), None, KEEP),
        ("create", "post", reverse("patients:create"), {}, KEEP),
        ("edit", "get", reverse("patients:edit", args=[pk]), None, CORRECT),
        ("edit", "post", reverse("patients:edit", args=[pk]), {}, CORRECT),
        ("status", "get", reverse("patients:status", args=[pk]), None, KEEP),
        ("status", "post", reverse("patients:status", args=[pk]), {}, KEEP),
        ("reveal", "post", reveal, None, VIEW),
        ("identifier-add", "get", reverse("patients:identifier-add", args=[pk]), None, KEEP),
        ("identifier-add", "post", reverse("patients:identifier-add", args=[pk]), {}, KEEP),
        (
            "identifier-reveal",
            "post",
            reverse("patients:identifier-reveal", args=[identifier.pk]),
            None,
            VIEW,
        ),
        (
            "identifier-status",
            "get",
            reverse("patients:identifier-status", args=[identifier.pk]),
            None,
            CORRECT,
        ),
        (
            "identifier-status",
            "post",
            reverse("patients:identifier-status", args=[identifier.pk]),
            {},
            CORRECT,
        ),
    ]


def route_ids():
    return [f"{label}-{method}" for label, method, *_ in ROUTE_SHAPE]


ROUTE_SHAPE = routes(Patient(pk=1), PatientIdentifier(pk=1))


@pytest.mark.parametrize("index", range(len(ROUTE_SHAPE)), ids=route_ids())
def test_each_route_opens_for_the_audiences_that_hold_its_right(
    index, make_user, patient, identifier
):
    label, method, address, data, right = routes(patient, identifier)[index]
    for who, user, rights in audiences(make_user):
        before = access().count()
        response = getattr(logged_in(user), method)(address, data)
        expected = 200 if right in rights else 403
        assert response.status_code == expected, (
            f"{who}: {method} {label} -> {response.status_code}"
        )
        if expected == 403:
            assert access().count() == before, f"{who}: a refusal was recorded"
            assert_unmarked(response)


@pytest.mark.parametrize("index", range(len(ROUTE_SHAPE)), ids=route_ids())
def test_anonymous_visitors_are_sent_to_sign_in(index, patient, identifier):
    label, method, address, data, _right = routes(patient, identifier)[index]
    response = getattr(DjangoClient(), method)(address, data)
    assert response.status_code == 302, label
    assert response["Location"].startswith(reverse("account_login"))
    assert not access().exists()


def test_a_reveal_is_never_a_get(patient, identifier, holder):
    client = logged_in(holder)
    for address in (
        reverse("patients:reveal", args=[patient.pk, "name"]),
        reverse("patients:identifier-reveal", args=[identifier.pk]),
    ):
        assert client.get(address).status_code == 405
        assert client.head(address).status_code == 405
    assert not access().exists()
    anonymous = DjangoClient().get(reverse("patients:reveal", args=[patient.pk, "name"]))
    assert anonymous.status_code == 302


def test_unknown_patients_identifiers_and_details_are_not_found(patient, identifier, holder):
    client = logged_in(holder)
    gone = patient.pk + 1000
    for name in ("detail", "edit", "status", "identifier-add"):
        assert client.get(reverse(f"patients:{name}", args=[gone])).status_code == 404, name
    assert client.post(reverse("patients:edit", args=[gone]), {}).status_code == 404
    assert client.post(reverse("patients:status", args=[gone]), {}).status_code == 404
    assert client.post(reverse("patients:identifier-add", args=[gone]), {}).status_code == 404
    assert client.post(reverse("patients:reveal", args=[gone, "name"])).status_code == 404
    assert client.post(reverse("patients:reveal", args=[patient.pk, "ssn"])).status_code == 404
    assert (
        client.post(reverse("patients:reveal", args=[patient.pk, "family_name"])).status_code == 404
    )
    gone_identifier = identifier.pk + 1000
    assert (
        client.post(reverse("patients:identifier-reveal", args=[gone_identifier])).status_code
        == 404
    )
    for method in (client.get, client.post):
        response = method(reverse("patients:identifier-status", args=[gone_identifier]))
        assert response.status_code == 404
    assert not access().exists()


def test_a_portal_account_is_refused_every_reveal_and_page(portal, patient, identifier):
    client = logged_in(portal)
    for address in (
        reverse("patients:list"),
        reverse("patients:find"),
        reverse("patients:detail", args=[patient.pk]),
        reverse("patients:create"),
    ):
        assert client.get(address).status_code == 403, address
    reveal = client.post(reverse("patients:reveal", args=[patient.pk, "name"]))
    assert reveal.status_code == 403
    assert (
        client.post(reverse("patients:identifier-reveal", args=[identifier.pk])).status_code == 403
    )
    assert_unmarked(reveal)
    assert not access().exists()


# --- No marked value without a reveal -----------------------------------------------------------


@pytest.fixture(params=["holder", "non-holder"])
def viewer(request, holder, admin):
    """The two readers every page is looked at as: one who may see patient information and one
    who may not (both keepers, so they open the forms)."""
    return holder if request.param == "holder" else admin


def test_the_list_holds_no_marked_value(viewer, patient):
    response = logged_in(viewer).get(reverse("patients:list"))
    assert response.status_code == 200
    assert_unmarked(response)
    assert patient.number in text(response)


def test_the_list_has_no_free_text_search_to_echo_what_is_in_the_address(holder, patient):
    # A search typed into the address is dropped, with the list's other choices kept.
    response = logged_in(holder).get(reverse("patients:list"), {"q": "Zzfamily", "active": "yes"})
    assert response.status_code == 302 and response["Location"] == "/patients/?active=yes"
    assert "Zzfamily" not in response["Location"]
    plain = logged_in(holder).get(reverse("patients:list"), {"q": "Zzfamily"})
    assert plain.status_code == 302 and plain["Location"] == "/patients/"
    listed = logged_in(holder).get(reverse("patients:list"), {"active": "yes"})
    assert_unmarked(listed)
    assert listed.context["active_filters"][0]["name"] == "active"


def test_only_explicit_patient_list_choices_survive_removing_a_search(holder, female):
    client = logged_in(holder)
    url = reverse("patients:list")
    choices = {"active": "yes", "sex": female.pk, "page": 2, "sort": "number", "per_page": 50}
    response = client.get(url, {**choices, "q": "Zzfamily", "other": "Qqgiven"})
    assert response.status_code == 302
    assert response.url == reverse("patients:list", query=choices)
    # A saved layout still applies, without copying it into the cleaned address.
    listed = client.get(response.url)
    assert listed.status_code == 200
    cleaned = client.get(url, {"q": "Zzfamily"})
    assert cleaned.status_code == 302 and cleaned.url == url
    layout = client.get(cleaned.url).context
    assert layout["sort"] == "number" and layout["per_page"] == 50


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("active", "Qqgiven"),
        ("sex", "Qqgiven"),
        ("sex", "999999"),
        ("sort", "Qqgiven"),
        ("page", "Qqgiven"),
        ("page", "0"),
        ("per_page", "Qqgiven"),
        ("per_page", "75"),
    ],
)
def test_removing_a_search_refuses_invalid_patient_list_choices(holder, patient, key, value):
    response = logged_in(holder).get(reverse("patients:list"), {"q": "Zzfamily", key: value})
    assert response.status_code == 400 and "Location" not in response
    assert response.content == b"Invalid patient list options."
    assert patient.number not in text(response)


def test_the_patient_page_holds_no_marked_value_with_its_history(
    viewer, patient, identifier, holder
):
    sex = SexValue.objects.get(code="U")
    update_patient(
        actor=holder,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Address moved",
        city="Zzmovedcity",
        phone="",
        sex=sex.pk,
    )
    add_identifier(
        actor=holder,
        patient_id=patient.pk,
        scheme=identifier.scheme_id,
        value="DEMO-ZZ-445566",
    )
    set_identifier_status(
        actor=holder,
        identifier_id=identifier.pk,
        expected_revision=1,
        is_active=False,
        reason="Written wrongly",
    )
    response = logged_in(viewer).get(reverse("patients:detail", args=[patient.pk]))
    assert response.status_code == 200
    page = text(response)
    assert "Details corrected" in page and "Identifier deactivated" in page
    assert "Written wrongly" in page and "Address moved" in page
    assert_unmarked(response, allow=("445566",))
    assert "445566" not in page.replace("····5566", "")


def test_the_find_page_holds_no_marked_value_before_and_after_a_search(viewer, patient):
    client = logged_in(viewer)
    assert_unmarked(client.get(reverse("patients:find")))
    for typed in (VALUE, "demo zz 778899", "DEMOZZ778899"):
        response = find_identifier(client, typed)
        assert numbers(response) == [patient.number]
        assert_unmarked(response)
    partial = find_identifier(client, "778899")
    assert numbers(partial) == []
    assert_unmarked(partial)
    assert_unmarked(find_identifier(client, patient.number))


def test_the_find_page_does_not_write_back_what_was_typed(viewer, patient):
    response = find_identifier(logged_in(viewer), VALUE)
    assert VALUE not in text(response)
    assert "778899" not in text(response)


def test_the_status_form_holds_no_marked_value(viewer, patient):
    client = logged_in(viewer)
    address = reverse("patients:status", args=[patient.pk])
    assert_unmarked(client.get(address))
    assert_unmarked(client.post(address, {"reason": ""}))
    page = text(client.get(address))
    assert patient.number in page and "Deactivate patient" in page


def test_the_identifier_form_holds_no_marked_value_also_with_the_duplicate_notice(
    viewer, patient, female, scheme, recorder
):
    other = record(recorder, female, scheme, identifier=None, family_name="Zzfamily")
    client = logged_in(viewer)
    address = reverse("patients:identifier-add", args=[other.pk])
    assert_unmarked(client.get(address))
    response = client.post(
        address, {"scheme": scheme.pk, "issuer": "Another Issuer", "value": "demo zz 778899"}
    )
    assert response.status_code == 200
    assert [holder.number for holder in response.context["holders"]] == [patient.number]
    page = text(response)
    assert "Another active patient holds this identifier" in page and patient.number in page
    assert_unmarked(response, typed=("demo zz 778899",), allow=("zzfamily",))
    assert "778899" not in page.replace('value="demo zz 778899"', "")
    # The patient who holds it is named by number, never by name.
    assert "Qqgiven" not in page and "1961" not in page


def test_the_identifier_status_form_shows_the_masked_value_only(holder, patient, identifier):
    client = logged_in(holder)
    address = reverse("patients:identifier-status", args=[identifier.pk])
    response = client.get(address)
    assert response.status_code == 200
    assert MASKED in text(response)
    assert_unmarked(response)
    assert_unmarked(client.post(address, {"reason": ""}))
    assert MASKED in text(client.post(address, {"reason": ""}))


def test_the_refusal_pages_hold_no_marked_value(admin, reader, portal, patient, identifier):
    refused = [
        (logged_in(admin), "get", reverse("patients:edit", args=[patient.pk])),
        (logged_in(admin), "get", reverse("patients:identifier-status", args=[identifier.pk])),
        (logged_in(admin), "post", reverse("patients:reveal", args=[patient.pk, "name"])),
        (logged_in(admin), "post", reverse("patients:identifier-reveal", args=[identifier.pk])),
        (logged_in(admin), "post", reverse("patients:find")),
        (logged_in(reader), "get", reverse("patients:create")),
        (logged_in(reader), "get", reverse("patients:status", args=[patient.pk])),
        (logged_in(portal), "get", reverse("patients:detail", args=[patient.pk])),
        (logged_in(portal), "post", reverse("patients:reveal", args=[patient.pk, "address"])),
    ]
    for client, method, address in refused:
        data = {"search": "name", "name-family_name": "Zzfamily"} if "find" in address else None
        response = getattr(client, method)(address, data)
        assert response.status_code == 403, address
        assert_unmarked(response)
        assert "no-store" in response["Cache-Control"]
    assert not access().exists()


# --- The patient's page -------------------------------------------------------------------------


def test_a_holder_sees_a_reveal_for_each_recorded_detail_and_the_masked_identifier(
    holder, patient, identifier
):
    response = logged_in(holder).get(reverse("patients:detail", args=[patient.pk]))
    page = text(response)
    for slug in ("name", "other-names", "birth-date", "address", "phone"):
        assert f'action="{reverse("patients:reveal", args=[patient.pk, slug])}"' in page, slug
    assert f'action="{reverse("patients:identifier-reveal", args=[identifier.pk])}"' in page
    assert MASKED in page and "Medical record number" in page and ISSUER in page
    assert "Permission needed" not in page
    assert response.context["viewer"] is True
    band = age_text(patient.birth_date, lab_today())  # the range for a holder too (patients.ages)
    assert band in page and "Female" in page and patient.number in page
    assert response.context["patient"].age == band
    assert "Correct details" in page and "Deactivate patient" in page and "Add identifier" in page


def test_a_reveal_is_offered_only_for_a_recorded_detail(holder, recorder, female, scheme):
    sparse = record(
        recorder,
        female,
        scheme,
        identifier=None,
        other_names="",
        birth_date=None,
        address_line1="",
        city="",
        region="",
        postal_code="",
        country="",
        phone="",
    )
    page = text(logged_in(holder).get(reverse("patients:detail", args=[sparse.pk])))
    assert reverse("patients:reveal", args=[sparse.pk, "name"]) in page
    for slug in ("other-names", "birth-date", "address", "phone"):
        assert reverse("patients:reveal", args=[sparse.pk, slug]) not in page, slug
    assert "Not recorded" in page and "No identifiers" in page


def test_a_non_holder_sees_the_permission_notice_and_no_identifier_rows(
    keeper, patient, identifier
):
    response = logged_in(keeper).get(reverse("patients:detail", args=[patient.pk]))
    page = text(response)
    assert "Permission needed" in page
    assert response.context["viewer"] is False and response.context["identifiers"] == []
    assert "····" not in page and "/reveal/" not in page and "identifier-" not in page
    assert ISSUER not in page and '<th scope="row">Medical record number' not in page
    assert 'id="identifiers-heading"' in page  # the keeper's count of identifiers
    assert "1 active identifier" in page and "Showing them needs" in page
    assert "Correct details" not in page and "Deactivate patient" in page
    band = age_text(patient.birth_date, lab_today())
    assert band.endswith("years") and "–" in band
    assert band in page and "Female" in page
    assert response.context["patient"].age == band


def test_the_page_offers_each_role_only_what_it_may_do(
    reader, billing, admin_holder, patient, identifier
):
    address = reverse("patients:detail", args=[patient.pk])
    page = text(logged_in(reader).get(address))
    assert MASKED in page and "Reveal" in page
    assert "Correct details" not in page and "Deactivate patient" not in page
    assert "Add identifier" not in page
    assert reverse("patients:identifier-status", args=[identifier.pk]) not in page
    page = text(logged_in(billing).get(address))
    assert "Permission needed" in page and "Add identifier" not in page
    page = text(logged_in(admin_holder).get(address))
    assert (
        "Correct details" in page
        and reverse("patients:identifier-status", args=[identifier.pk]) in page
    )


@pytest.mark.parametrize("who", ["holder", "keeper", "billing"])
def test_opening_the_page_writes_one_record_access_record(who, request, patient):
    user = request.getfixturevalue(who)
    response = logged_in(user).get(reverse("patients:detail", args=[patient.pk]))
    assert response.status_code == 200
    row = AccessRecord.objects.get()
    assert (row.account, row.kind, row.object_type, row.object_id) == (
        user,
        "record",
        "patients.patient",
        str(patient.pk),
    )


def test_the_page_says_when_the_patient_is_inactive(holder, patient):
    set_patient_status(
        actor=holder, patient_id=patient.pk, expected_revision=1, is_active=False, reason="Twice"
    )
    page = text(logged_in(holder).get(reverse("patients:detail", args=[patient.pk])))
    assert "This patient is inactive" in page and "Reactivate patient" in page
    assert "Patient deactivated" in page and "Twice" in page
    assert "Add identifier" not in page and "Reactivate the patient to add identifiers" in page


# --- Reveals ------------------------------------------------------------------------------------

REVEALS = {
    "name": ("Qqgiven Zzfamily",),
    "other-names": ("Xxother",),
    "birth-date": ("1961", "Age today: "),
    "address": ("1 Zzstreet", "Zzcity, Zzregion Z9Z9", "Zzland"),
    "phone": ("555-0177",),
}


@pytest.mark.parametrize("slug", REVEALS)
def test_a_reveal_answers_the_value_unstored_and_records_it_once(holder, patient, slug):
    client = logged_in(holder)
    address = reverse("patients:reveal", args=[patient.pk, slug])
    response = client.post(address)
    assert response.status_code == 200
    page = text(response)
    for expected in REVEALS[slug]:
        assert expected in page
    assert "no-store" in response["Cache-Control"]
    assert (
        "<html" in whole(response) and patient.number in page
    )  # a page of its own without JavaScript
    row = AccessRecord.objects.get()
    assert (row.account, row.kind, row.object_type, row.object_id) == (
        holder,
        "revealed",
        "patients.patient",
        str(patient.pk),
    )
    # Nothing else of the patient comes with it.
    others = [value for key, values in REVEALS.items() if key != slug for value in values]
    for value in others:
        assert value not in page.replace(patient.number, ""), value


def test_an_htmx_reveal_answers_a_fragment(holder, patient, identifier):
    client = logged_in(holder)
    response = client.post(
        reverse("patients:reveal", args=[patient.pk, "name"]), headers={"HX-Request": "true"}
    )
    page = text(response)
    assert response.status_code == 200 and "Qqgiven Zzfamily" in page
    assert "<html" not in page and "data-vr-revealed" in page and "Reveal recorded" in page
    assert "no-store" in response["Cache-Control"]
    response = client.post(
        reverse("patients:identifier-reveal", args=[identifier.pk]), headers={"HX-Request": "true"}
    )
    assert response.status_code == 200 and VALUE in text(response)
    assert "<html" not in text(response) and "no-store" in response["Cache-Control"]
    assert access("revealed").count() == 2


def test_an_identifier_reveal_answers_the_value_and_records_it_once(holder, patient, identifier):
    response = logged_in(holder).post(reverse("patients:identifier-reveal", args=[identifier.pk]))
    page = text(response)
    assert response.status_code == 200 and VALUE in page and "Medical record number" in page
    assert "no-store" in response["Cache-Control"] and "<html" in whole(response)
    row = AccessRecord.objects.get()
    assert (row.account, row.kind, row.object_type, row.object_id) == (
        holder,
        "revealed",
        "patients.patientidentifier",
        str(identifier.pk),
    )


def test_an_unrecorded_detail_reveals_as_not_recorded(holder, recorder, female, scheme):
    sparse = record(recorder, female, scheme, phone="")
    response = logged_in(holder).post(reverse("patients:reveal", args=[sparse.pk, "phone"]))
    assert response.status_code == 200 and "Not recorded" in text(response)


@pytest.mark.parametrize("who", ["billing", "keeper", "grant_only", "portal"])
def test_a_refused_reveal_records_nothing(who, request, patient, identifier):
    client = logged_in(request.getfixturevalue(who))
    for address in (
        reverse("patients:reveal", args=[patient.pk, "name"]),
        reverse("patients:identifier-reveal", args=[identifier.pk]),
    ):
        response = client.post(address, headers={"HX-Request": "true"})
        assert response.status_code == 403
        assert_unmarked(response)
    assert not access().exists()


def test_a_reveal_of_something_not_there_records_nothing(holder, patient):
    client = logged_in(holder)
    assert (
        client.post(reverse("patients:reveal", args=[patient.pk + 50, "name"])).status_code == 404
    )
    assert client.post(reverse("patients:reveal", args=[patient.pk, "nope"])).status_code == 404
    assert not access().exists()


@pytest.fixture
def confirming(make_user):
    return make_user("confirming-holder", "client_services", grant=True, password=PASSWORD)


@pytest.mark.confirmation
def test_with_the_rule_on_a_reveal_asks_first_and_reads_nothing(
    client, confirming, patient, identifier
):
    ask_on()
    sign_in(client, confirming)
    page = reverse("patients:detail", args=[patient.pk])
    address = reverse("patients:reveal", args=[patient.pk, "name"])
    response = client.post(
        address, headers={"HX-Request": "true", "HX-Current-URL": f"http://testserver{page}"}
    )
    assert response.status_code == 204
    assert response["HX-Redirect"] == f"{CONFIRM}?{urlencode({'next': page})}"
    assert "no-store" in response["Cache-Control"]
    response = client.post(address)
    assert response.status_code == 302 and response["Location"].startswith(CONFIRM)
    response = client.post(reverse("patients:identifier-reveal", args=[identifier.pk]))
    assert response.status_code == 302 and response["Location"].startswith(CONFIRM)
    assert not access().exists()


@pytest.mark.confirmation
def test_after_confirming_the_reveal_answers(client, confirming, patient, identifier):
    ask_on()
    sign_in(client, confirming)
    address = reverse("patients:reveal", args=[patient.pk, "name"])
    back = reverse("patients:detail", args=[patient.pk])
    assert client.post(address).status_code == 302
    refused = client.post(CONFIRM, {"next": back, "confirm_password": "wrong-password-0000"})
    assert refused.status_code == 200
    assert client.post(address).status_code == 302
    confirmed = client.post(CONFIRM, {"next": back, "confirm_password": PASSWORD})
    assert confirmed.status_code == 302 and confirmed["Location"] == back
    response = client.post(address)
    assert response.status_code == 200 and "Qqgiven Zzfamily" in text(response)
    response = client.post(reverse("patients:identifier-reveal", args=[identifier.pk]))
    assert response.status_code == 200 and VALUE in text(response)
    assert access("revealed").count() == 2 and access().count() == 2


@pytest.mark.confirmation
def test_with_the_rule_on_the_patient_page_itself_needs_no_confirmation(
    client, confirming, patient
):
    ask_on()
    sign_in(client, confirming)
    response = client.get(reverse("patients:detail", args=[patient.pk]))
    assert response.status_code == 200
    assert_unmarked(response)


# --- Correct details ----------------------------------------------------------------------------


def test_opening_correct_details_is_a_reveal(holder, patient):
    response = logged_in(holder).get(reverse("patients:edit", args=[patient.pk]))
    page = text(response)
    assert response.status_code == 200
    for value in (
        "Zzfamily",
        "Qqgiven",
        "Xxother",
        "1961-04-17",
        "1 Zzstreet",
        "Zzcity",
        "555-0177",
    ):
        assert value in page
    assert "no-store" in response["Cache-Control"]
    row = AccessRecord.objects.get()
    assert (row.kind, row.object_type, row.object_id) == (
        "revealed",
        "patients.patient",
        str(patient.pk),
    )
    for name in (
        "family_name",
        "given_names",
        "other_names",
        "birth_date",
        "address_line1",
        "address_line2",
        "city",
        "region",
        "postal_code",
        "country",
        "phone",
    ):
        assert 'autocomplete="off"' in tag(page, name), name


@pytest.mark.confirmation
def test_with_the_rule_on_correct_details_asks_first(client, confirming, patient):
    ask_on()
    sign_in(client, confirming)
    address = reverse("patients:edit", args=[patient.pk])
    response = client.get(address)
    assert response.status_code == 302 and response["Location"].startswith(CONFIRM)
    assert not access().exists()
    posted = client.post(address, edit_data(patient, city="Zzmovedcity"))
    assert posted.status_code == 302 and posted["Location"].startswith(CONFIRM)
    patient.refresh_from_db()
    assert patient.city == "Zzcity" and not access().exists()
    client.post(CONFIRM, {"next": address, "confirm_password": PASSWORD})
    response = client.get(address)
    assert response.status_code == 200 and "Zzfamily" in text(response)
    assert access("revealed").count() == 1


def test_a_correction_saves_and_the_history_lists_field_names_only(holder, patient):
    client = logged_in(holder)
    response = client.post(
        reverse("patients:edit", args=[patient.pk]),
        edit_data(patient, city="Zzmovedcity", phone="", reason="Moved house"),
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("patients:detail", args=[patient.pk])
    patient.refresh_from_db()
    assert (patient.city, patient.phone, patient.revision) == ("Zzmovedcity", "", 2)
    event = events("patient.updated").get()
    assert event.actor == holder and event.reason == "Moved house"
    assert event.after["changed"] == ["city", "phone"]
    payload = f"{event.before} {event.after}".lower()
    for marked in MARKED:
        assert marked not in payload, marked
    page = text(client.get(response["Location"]))
    assert "Details corrected" in page and "City or town" in page and "Moved house" in page
    assert_unmarked(client.get(response["Location"]))


def test_a_correction_can_change_the_sex(holder, patient, unknown):
    response = logged_in(holder).post(
        reverse("patients:edit", args=[patient.pk]), edit_data(patient, sex=unknown.pk)
    )
    assert response.status_code == 302
    patient.refresh_from_db()
    assert patient.sex_id == unknown.pk
    page = text(logged_in(holder).get(response["Location"]))
    assert "Female" in page and "Unknown" in page and "Details corrected" in page


def test_a_correction_needs_a_reason_and_a_change(holder, patient):
    client = logged_in(holder)
    address = reverse("patients:edit", args=[patient.pk])
    response = client.post(address, edit_data(patient, city="Zzmovedcity", reason=""))
    assert response.status_code == 200 and "This field is required" in text(response)
    unchanged = client.post(address, edit_data(patient))
    assert unchanged.status_code == 200
    assert "Change at least one detail before saving." in text(unchanged)
    patient.refresh_from_db()
    assert patient.city == "Zzcity" and patient.revision == 1
    assert not events("patient.updated").exists()


def test_a_stale_correction_is_refused_and_keeps_the_input(holder, patient):
    update_patient(
        actor=holder, patient_id=patient.pk, expected_revision=1, reason="Phone", phone="555-0188"
    )
    response = logged_in(holder).post(
        reverse("patients:edit", args=[patient.pk]),
        edit_data(patient, city="Zzstalecity", expected_revision=1),
    )
    page = text(response)
    assert response.status_code == 200
    assert "This patient changed. Reload and review the current record." in page
    assert 'value="Zzstalecity"' in page  # what was typed is kept
    patient.refresh_from_db()
    assert patient.city == "Zzcity" and patient.phone == "555-0188" and patient.revision == 2
    assert events("patient.updated").count() == 1


def test_a_correction_refused_for_a_bad_date_keeps_the_input(holder, patient):
    future = date(lab_today().year + 1, 1, 1).isoformat()
    response = logged_in(holder).post(
        reverse("patients:edit", args=[patient.pk]), edit_data(patient, birth_date=future)
    )
    assert response.status_code == 200
    assert "The date of birth cannot be after today." in text(response)
    assert f'value="{future}"' in text(response)


# --- Find a patient -----------------------------------------------------------------------------


def test_both_finds_are_posted_and_nothing_is_a_query_string(viewer, patient):
    client = logged_in(viewer)
    for address in (reverse("patients:list"), reverse("patients:find")):
        page = text(client.get(address))
        assert 'name="q"' not in page
        form = re.search(r'<form method="post" action="/patients/find/"[^>]*>', page)
        assert form, address
        assert 'name="find-text"' in page and 'name="search"' in page
        assert 'autocomplete="off"' in tag(page, "find-text")
        # Any form that is a GET (the list's filters) has no text box for a name or an identifier.
        for form_tag in re.findall(r'<form\b[^>]*method="get"[^>]*>', page):
            assert "find" not in form_tag, form_tag


def test_a_search_by_number_finds_whatever_the_spacing_and_writes_nothing(
    viewer, patient, recorder, female, scheme
):
    other = record(recorder, female, scheme, identifier=None, family_name="Zzother")
    client = logged_in(viewer)
    for typed in (
        patient.number,
        patient.number.lower(),
        patient.number.replace("-", " "),
        patient.number.replace("-", ""),
        f"  {patient.number}  ",
        "PT-" + str(int(patient.number[3:])),
    ):
        response = find_identifier(client, typed)
        assert response.status_code == 200
        assert numbers(response) == [patient.number], typed
        assert patient.number in text(response)
    assert numbers(find_identifier(client, other.number)) == [other.number]
    assert numbers(find_identifier(client, "PT-999999")) == []
    assert "No patient found" in text(find_identifier(client, "PT-999999"))
    assert not access().exists()
    assert "no-store" in find_identifier(client, patient.number)["Cache-Control"]


def test_a_search_by_identifier_is_exact_to_its_letters_and_digits(viewer, patient):
    client = logged_in(viewer)
    for typed in (VALUE, "demo-zz-778899", "DEMO ZZ 778899", "demozz778899", "  Demo.ZZ.778899 "):
        assert numbers(find_identifier(client, typed)) == [patient.number], typed
    for typed in ("778899", "DEMO-ZZ", "DEMO-ZZ-77889", "EMO-ZZ-778899", "DEMO-ZZ-7788990", "DEMO"):
        assert numbers(find_identifier(client, typed)) == [], typed


def test_a_patient_found_by_identifier_is_noted_found_once_each(
    viewer, patient, recorder, female, scheme
):
    client = logged_in(viewer)
    assert numbers(find_identifier(client, "demo zz 778899")) == [patient.number]
    row = AccessRecord.objects.get()
    assert (row.account, row.kind, row.object_type, row.object_id) == (
        viewer,
        "found",
        "patients.patient",
        str(patient.pk),
    )
    # A second patient holding the same value, confirmed as a different person.
    with pytest.raises(DuplicateIdentifier) as asked:
        record(recorder, female, scheme, family_name="Zzsecond")
    second = record(
        recorder,
        female,
        scheme,
        family_name="Zzsecond",
        confirm_duplicates=True,
        confirmation=asked.value.confirmation,
    )
    before = access("found").count()
    response = find_identifier(client, VALUE)
    assert sorted(numbers(response)) == sorted([patient.number, second.number])
    assert access("found").count() - before == 2
    assert not access("revealed").exists()


def test_a_patient_found_only_by_number_is_not_noted(viewer, patient):
    find_identifier(logged_in(viewer), patient.number)
    assert not access().exists()


def test_a_scheme_narrows_an_identifier_search(viewer, patient, scheme, other_scheme):
    client = logged_in(viewer)
    assert numbers(find_identifier(client, VALUE, **{"find-scheme": scheme.pk})) == [patient.number]
    assert numbers(find_identifier(client, VALUE, **{"find-scheme": other_scheme.pk})) == []


def test_an_inactive_identifier_matches_nothing(viewer, holder, patient, identifier):
    set_identifier_status(
        actor=holder,
        identifier_id=identifier.pk,
        expected_revision=1,
        is_active=False,
        reason="Written wrongly",
    )
    response = find_identifier(logged_in(viewer), VALUE)
    assert numbers(response) == []
    assert "A deactivated identifier finds nothing" in text(response)
    assert not access().exists()


def test_the_name_search_is_refused_to_non_holders(keeper, billing, admin, patient):
    for user in (keeper, billing, admin):
        client = logged_in(user)
        response = find_name(client, "Zzfamily")
        assert response.status_code == 403, user
        assert_unmarked(response)
        page = text(client.get(reverse("patients:find")))
        assert "By name and date of birth" not in page and 'name="name-family_name"' not in page
    assert not access().exists()


def test_the_name_search_shows_names_and_birth_dates_and_notes_each_as_revealed(
    holder, patient, recorder, female, scheme
):
    second = record(
        recorder,
        female,
        scheme,
        identifier=None,
        family_name="Zzfamilyb",
        given_names="Other",
        birth_date=date(1990, 1, 2),
    )
    record(recorder, female, scheme, identifier=None, family_name="Aaunrelated")
    client = logged_in(holder)
    page = text(client.get(reverse("patients:find")))
    assert "By name and date of birth" in page and 'name="name-family_name"' in page
    assert 'autocomplete="off"' in tag(page, "name-family_name")
    response = find_name(client, "zzfam")
    assert response.status_code == 200 and response.context["named"] is True
    assert numbers(response) == [patient.number, second.number]
    page = text(response)
    assert "Zzfamily, Qqgiven" in page and "1961-04-17" in page and "Xxother" in page
    assert "Zzfamilyb, Other" in page and "1990-01-02" in page and "Aaunrelated" not in page
    assert "no-store" in response["Cache-Control"]
    rows = access()
    assert rows.count() == 2 and set(rows.values_list("kind", flat=True)) == {"revealed"}
    assert set(rows.values_list("object_id", flat=True)) == {str(patient.pk), str(second.pk)}
    assert {row.object_type for row in rows} == {"patients.patient"}
    assert {row.account for row in rows} == {holder}


def test_the_name_search_narrows_by_given_names_birth_date_and_other_names(
    holder, patient, recorder, female, scheme
):
    second = record(
        recorder,
        female,
        scheme,
        identifier=None,
        family_name="Zzfamily",
        given_names="Different",
        birth_date=date(1990, 1, 2),
        other_names="",
    )
    client = logged_in(holder)
    assert sorted(numbers(find_name(client, "Zzfamily"))) == sorted([patient.number, second.number])
    assert numbers(find_name(client, "Zzfamily", **{"name-given_names": "qqg"})) == [patient.number]
    assert numbers(find_name(client, "Zzfamily", **{"name-birth_date": "1990-01-02"})) == [
        second.number
    ]
    assert numbers(find_name(client, "xxoth")) == [patient.number]  # other names, by part
    assert numbers(find_name(client, "Nobody")) == []
    before = access().count()
    short = find_name(client, "z")
    assert short.status_code == 200 and short.context["results"] is None
    assert access().count() == before


@pytest.mark.confirmation
def test_with_the_rule_on_the_name_search_confirms_first_and_notes_nothing(
    client, confirming, patient
):
    ask_on()
    sign_in(client, confirming)
    response = find_name(client, "Zzfamily")
    assert response.status_code == 302 and response["Location"].startswith(CONFIRM)
    assert "zzfamily" not in response["Location"].lower()
    assert not access().exists()
    client.post(CONFIRM, {"next": reverse("patients:find"), "confirm_password": PASSWORD})
    response = find_name(client, "Zzfamily")
    assert response.status_code == 200 and numbers(response) == [patient.number]
    assert access("revealed").count() == 1


@pytest.mark.confirmation
def test_with_the_rule_on_a_search_by_identifier_needs_no_confirmation(client, confirming, patient):
    ask_on()
    sign_in(client, confirming)
    assert numbers(find_identifier(client, VALUE)) == [patient.number]
    assert access("found").count() == 1


# --- New patient --------------------------------------------------------------------------------


def test_a_keeper_records_a_patient_with_an_identifier(keeper, female, scheme):
    client = logged_in(keeper)
    response = client.post(
        reverse("patients:create"), new_data(female, scheme, identifier_issuer=ISSUER)
    )
    assert response.status_code == 302
    created = Patient.objects.get()
    assert response["Location"] == reverse("patients:detail", args=[created.pk])
    assert created.number == format_number(1) and created.created_by == keeper
    identifier = created.identifiers.get()
    assert (identifier.issuer, identifier.value, identifier.is_active) == (ISSUER, VALUE, True)
    assert events("patient.created").get().actor == keeper
    assert events("patient_identifier.added").count() == 1


def test_the_new_patient_form_turns_the_browsers_memory_off_for_every_marked_field(keeper, scheme):
    # `scheme`: an identifier is offered only while a patient scheme is (review round 4, V9).
    response = logged_in(keeper).get(reverse("patients:create"))
    page = text(response)
    for name in (
        "family_name",
        "given_names",
        "other_names",
        "birth_date",
        "address_line1",
        "address_line2",
        "city",
        "region",
        "postal_code",
        "country",
        "phone",
        "identifier_value",
    ):
        assert 'autocomplete="off"' in tag(page, name), name
    assert "no-store" in response["Cache-Control"]
    form = logged_in(keeper).get(
        reverse(
            "patients:identifier-add",
            args=[
                Patient.objects.create(
                    number=format_number(7), sex=SexValue.objects.create(code="X", name="X")
                ).pk
            ],
        )
    )
    assert 'autocomplete="off"' in tag(text(form), "value")


def test_age_in_years_records_an_estimated_date_of_birth(keeper, female, scheme):
    response = logged_in(keeper).post(
        reverse("patients:create"),
        new_data(female, scheme, age_years="40", identifier_scheme="")
        | {"identifier_value": "", "identifier_issuer": ""},
    )
    assert response.status_code == 302
    created = Patient.objects.get()
    assert created.birth_date == years_before(lab_today(), 40)
    assert created.birth_date_estimated is True
    page = text(logged_in(keeper).get(response["Location"]))
    assert "40 years (estimated)" in page  # the keeper's range, "39–40 years (estimated)"
    assert age_text(created.birth_date, lab_today(), estimated=True, precise=True) == (
        "40 years (estimated)"
    )


def test_giving_both_a_date_and_an_age_is_refused(keeper, female, scheme):
    response = logged_in(keeper).post(
        reverse("patients:create"),
        new_data(female, scheme, age_years="40", birth_date="1961-04-17"),
    )
    assert response.status_code == 200
    assert "Give the date of birth or the age, not both." in text(response)
    assert not Patient.objects.exists()


def test_a_patient_needs_a_name_or_an_identifier_and_a_sex(keeper, female, scheme):
    client = logged_in(keeper)
    address = reverse("patients:create")
    response = client.post(
        address,
        new_data(
            female,
            scheme,
            family_name="",
            identifier_value="",
            identifier_scheme="",
            identifier_issuer="",
        ),
    )
    assert response.status_code == 200
    assert "Give the patient's family name, or an identifier" in text(response)
    response = client.post(address, new_data(female, scheme) | {"sex": ""})
    assert response.status_code == 200 and "This field is required" in text(response)
    half = client.post(address, new_data(female, scheme, identifier_scheme=""))
    assert half.status_code == 200 and "Choose the identifier's scheme." in text(half)
    assert not Patient.objects.exists()


def test_a_duplicate_identifier_shows_the_other_patients_number_only(
    keeper, patient, female, scheme
):
    client = logged_in(keeper)
    response = client.post(reverse("patients:create"), new_data(female, scheme))
    assert response.status_code == 200
    page = text(response)
    assert "Another active patient holds this identifier" in page
    assert f'href="{reverse("patients:detail", args=[patient.pk])}"' in page
    assert patient.number in page
    assert [holder.pk for holder in response.context["holders"]] == [patient.pk]
    assert "confirm_duplicates" in page and "confirm_duplicates_offered" in page
    assert Patient.objects.count() == 1
    # The other patient is named by number: nothing of it is in the page. What was typed in this
    # form (Zzsecond, the identifier) comes back in its own fields.
    for marked in (
        "qqgiven",
        "xxother",
        "1961",
        "zzstreet",
        "zzcity",
        "zzregion",
        "z9z9",
        "zzland",
        "555-0177",
    ):
        assert marked not in page.lower(), marked
    assert "778899" not in page.replace(f'value="{VALUE}"', "")


def test_save_anyway_with_the_notice_token_saves_and_the_event_names_the_other_patient(
    keeper, patient, female, scheme
):
    client = logged_in(keeper)
    shown = client.post(reverse("patients:create"), new_data(female, scheme))
    token = shown.context["form"]["confirm_duplicates_offered"].value()
    assert token
    saved = client.post(
        reverse("patients:create"),
        new_data(female, scheme)
        | {"confirm_duplicates": "on", "confirm_duplicates_offered": token},
    )
    assert saved.status_code == 302
    second = Patient.objects.exclude(pk=patient.pk).get()
    assert saved["Location"] == reverse("patients:detail", args=[second.pk])
    added = events("patient_identifier.added").last()
    assert added.after["confirmed_duplicate_of"] == [patient.pk]
    assert VALUE not in f"{added.before} {added.after}"
    page = text(logged_in(keeper).get(saved["Location"]))
    assert f"Confirmed as a different patient from {patient.number}" in page


def test_save_anyway_without_the_token_or_with_a_forged_one_is_refused(
    keeper, patient, female, scheme
):
    client = logged_in(keeper)
    address = reverse("patients:create")
    ticked = {"confirm_duplicates": "on"}
    for extra in (ticked, ticked | {"confirm_duplicates_offered": "forged-token"}):
        response = client.post(address, new_data(female, scheme) | extra)
        assert response.status_code == 200
        assert "Another active patient holds this identifier" in text(response)
    assert Patient.objects.count() == 1


# --- Patient status -----------------------------------------------------------------------------


def test_a_keeper_deactivates_and_reactivates_a_patient_with_a_reason(keeper, patient):
    client = logged_in(keeper)
    address = reverse("patients:status", args=[patient.pk])
    page = text(client.get(address))
    assert "Deactivate patient" in page and patient.number in page
    response = client.post(address, {"reason": "Recorded twice", "expected_revision": 1})
    assert response.status_code == 302
    assert response["Location"] == reverse("patients:detail", args=[patient.pk])
    patient.refresh_from_db()
    assert (patient.is_active, patient.revision) == (False, 2)
    event = events("patient.deactivated").get()
    assert (event.actor, event.reason) == (keeper, "Recorded twice")
    assert "Reactivate patient" in text(client.get(address))
    response = client.post(address, {"reason": "A mistake", "expected_revision": 2})
    assert response.status_code == 302
    patient.refresh_from_db()
    assert patient.is_active is True and events("patient.reactivated").count() == 1
    page = text(client.get(response["Location"]))
    assert "Patient deactivated" in page and "Patient reactivated" in page
    assert "Recorded twice" in page and "A mistake" in page


def test_a_patient_status_change_needs_a_reason_and_the_current_revision(keeper, holder, patient):
    client = logged_in(keeper)
    address = reverse("patients:status", args=[patient.pk])
    response = client.post(address, {"reason": "", "expected_revision": 1})
    assert response.status_code == 200 and "This field is required" in text(response)
    update_patient(
        actor=holder, patient_id=patient.pk, expected_revision=1, reason="Phone", phone="555-0188"
    )
    stale = client.post(address, {"reason": "Recorded twice", "expected_revision": 1})
    assert stale.status_code == 200
    assert "This patient changed. Reload and review the current record." in text(stale)
    assert "Recorded twice" in text(stale)  # the reason typed is kept
    patient.refresh_from_db()
    assert patient.is_active is True
    assert not events("patient.deactivated").exists()
    assert_unmarked(stale)


def test_reactivating_a_patient_whose_identifier_is_now_held_asks_to_confirm(
    keeper, patient, recorder, female, scheme
):
    set_patient_status(
        actor=keeper, patient_id=patient.pk, expected_revision=1, is_active=False, reason="Twice"
    )
    second = record(recorder, female, scheme, family_name="Zzsecond")
    client = logged_in(keeper)
    address = reverse("patients:status", args=[patient.pk])
    response = client.post(address, {"reason": "Not a duplicate", "expected_revision": 2})
    assert response.status_code == 200
    page = text(response)
    assert "Another active patient holds this identifier" in page and second.number in page
    assert_unmarked(response, typed=(), allow=("zzfamily",))
    token = response.context["form"]["confirm_duplicates_offered"].value()
    saved = client.post(
        address,
        {
            "reason": "Not a duplicate",
            "expected_revision": 2,
            "confirm_duplicates": "on",
            "confirm_duplicates_offered": token,
        },
    )
    assert saved.status_code == 302
    patient.refresh_from_db()
    assert patient.is_active is True
    event = events("patient.reactivated").get()
    assert event.after["confirmed_duplicate_of"] == [second.pk]


# --- Identifier status --------------------------------------------------------------------------


def test_a_corrector_deactivates_and_reactivates_an_identifier(holder, patient, identifier):
    client = logged_in(holder)
    address = reverse("patients:identifier-status", args=[identifier.pk])
    page = text(client.get(address))
    assert "Deactivate identifier" in page and MASKED in page and "Medical record number" in page
    assert patient.number in page and ISSUER in page
    response = client.post(address, {"reason": "Written wrongly", "expected_revision": 1})
    assert response.status_code == 302
    assert response["Location"] == reverse("patients:detail", args=[patient.pk])
    identifier.refresh_from_db()
    assert (identifier.is_active, identifier.revision) == (False, 2)
    event = events("patient_identifier.deactivated").get()
    assert (event.actor, event.reason) == (holder, "Written wrongly")
    assert VALUE not in f"{event.before} {event.after}" and "778899" not in f"{event.after}"
    assert "Reactivate identifier" in text(client.get(address))
    response = client.post(address, {"reason": "It was right", "expected_revision": 2})
    assert response.status_code == 302
    identifier.refresh_from_db()
    assert identifier.is_active is True
    assert events("patient_identifier.reactivated").count() == 1


def test_an_identifier_status_change_needs_a_reason_and_the_current_revision(
    holder, patient, identifier
):
    client = logged_in(holder)
    address = reverse("patients:identifier-status", args=[identifier.pk])
    response = client.post(address, {"reason": "", "expected_revision": 1})
    assert response.status_code == 200 and "This field is required" in text(response)
    set_identifier_status(
        actor=holder, identifier_id=identifier.pk, expected_revision=1, is_active=False, reason="x"
    )
    stale = client.post(address, {"reason": "Written wrongly", "expected_revision": 1})
    assert stale.status_code == 200
    assert "This identifier changed. Reload and review the current record." in text(stale)
    assert_unmarked(stale)
    identifier.refresh_from_db()
    assert identifier.revision == 2 and not identifier.is_active


def test_the_last_identifier_of_a_patient_without_a_name_cannot_be_deactivated(
    holder, recorder, female, scheme
):
    nameless = record(
        recorder,
        female,
        scheme,
        family_name="",
        given_names="",
        other_names="",
        identifier=(ISSUER, "DEMO-ZZ-123456"),
    )
    only = nameless.identifiers.get()
    response = logged_in(holder).post(
        reverse("patients:identifier-status", args=[only.pk]),
        {"reason": "Wrongly written", "expected_revision": 1},
    )
    assert response.status_code == 200
    assert "this identifier is the one that names them" in text(response)
    only.refresh_from_db()
    assert only.is_active is True


def test_a_keeper_adds_an_identifier(keeper, patient, identifier, other_scheme):
    client = logged_in(keeper)
    address = reverse("patients:identifier-add", args=[patient.pk])
    page = text(client.get(address))
    assert patient.number in page and "Add identifier" in page
    response = client.post(
        address, {"scheme": other_scheme.pk, "issuer": "Example Authority", "value": "NHS 000 111"}
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("patients:detail", args=[patient.pk])
    added = patient.identifiers.get(scheme=other_scheme)
    assert (added.issuer, added.value, added.created_by) == (
        "Example Authority",
        "NHS 000 111",
        keeper,
    )
    assert events("patient_identifier.added").count() == 2
    # The same identifier from the same issuer (letter case aside) again for the same patient is
    # refused, not offered as a duplicate.
    again = client.post(
        address,
        {"scheme": other_scheme.pk, "issuer": "example authority", "value": "nhs-000-111"},
    )
    assert again.status_code == 200
    assert "This patient already has this identifier from this issuer." in text(again)
    assert patient.identifiers.count() == 2
    # From another issuer it is another identifier (review R10): a wrong issuer is corrected by
    # adding the right one, then deactivating the wrong one.
    other = client.post(
        address, {"scheme": other_scheme.pk, "issuer": "Example Other", "value": "nhs-000-111"}
    )
    assert other.status_code == 302 and patient.identifiers.count() == 3


def test_an_identifier_is_not_added_to_an_inactive_patient(keeper, patient, scheme):
    set_patient_status(
        actor=keeper, patient_id=patient.pk, expected_revision=1, is_active=False, reason="Twice"
    )
    response = logged_in(keeper).post(
        reverse("patients:identifier-add", args=[patient.pk]),
        {"scheme": scheme.pk, "value": "DEMO-ZZ-000001"},
    )
    assert response.status_code == 200 and "This patient is inactive" in text(response)
    assert patient.identifiers.count() == 1


# --- The list -----------------------------------------------------------------------------------

LIST_BUDGET = 40


def test_the_list_shows_sex_and_age_and_keeps_a_query_budget_with_more_rows_than_a_page(
    holder, billing, female, unknown, django_assert_max_num_queries
):
    born = date(1980, 5, 6)
    Patient.objects.bulk_create(
        Patient(
            number=format_number(number),
            family_name=f"Zzlist{number}",
            sex=female if number % 2 else unknown,
            birth_date=born,
            created_by=holder,
        )
        for number in range(1, 31)
    )
    client = logged_in(billing)
    client.get(reverse("patients:list"))  # warm content-type and permission caches
    with django_assert_max_num_queries(LIST_BUDGET):
        response = client.get(reverse("patients:list"))
    assert response.status_code == 200
    rows = response.context["page_obj"].object_list
    assert len(rows) == 25
    page = text(response)
    assert "Female" in page and "Unknown" in page
    assert page.count(age_text(born, lab_today())) == 25  # billing sees the range
    assert "zzlist" not in page.lower() and "1980" not in page
    assert "PT-000030" in page and "PT-000001" not in page  # newest first
    assert len(client.get(reverse("patients:list"), {"page": 2}).context["page_obj"]) == 5


def test_the_list_filters_by_sex_and_status_and_sorts_by_number(
    holder, patient, recorder, female, unknown, scheme
):
    second = record(recorder, unknown, scheme, identifier=None, family_name="Zzsecond")
    set_patient_status(
        actor=holder, patient_id=second.pk, expected_revision=1, is_active=False, reason="Twice"
    )
    client = logged_in(holder)

    def listed(**params):
        response = client.get(reverse("patients:list"), params)
        assert response.status_code == 200
        return [row.number for row in response.context["page_obj"].object_list]

    assert listed() == [second.number, patient.number]
    assert listed(sort="number") == [patient.number, second.number]
    assert listed(sex=unknown.pk) == [second.number]
    assert listed(sex=female.pk) == [patient.number]
    assert listed(active="yes") == [patient.number]
    assert listed(active="no") == [second.number]


def test_a_list_row_links_to_the_patient_by_number(billing, patient):
    page = text(logged_in(billing).get(reverse("patients:list")))
    assert (
        f'href="{reverse("patients:detail", args=[patient.pk])}' in page and patient.number in page
    )
    assert "New patient" not in page
    assert "New patient" in text(logged_in(patient.created_by).get(reverse("patients:list")))
