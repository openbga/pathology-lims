"""Clinician pages for staff: every staff role reads, the clinician keepers change, the supervisor
(and admin) keep the identifier schemes. Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils.html import escape

from accounts.roles import ROLES
from clients.clinicians import (
    DuplicateIdentifier,
    add_affiliation,
    update_clinician,
    update_identifier,
)
from clients.models import (
    Client,
    Clinician,
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
)
from core.models import AuditEvent

from .clinician_support import (
    PERSONAL,
    PERSONAL_TEXT,
    events,
    give,
    make_scheme,
    make_site,
    payload_text,
    record_clinician,
)

pytestmark = pytest.mark.django_db

KEEPERS = ("admin", "supervisor", "client_services")
SCHEME_KEEPERS = ("admin", "supervisor")
NO_KEEP = tuple(role for role in ROLES if role not in KEEPERS)
NO_SCHEME = tuple(role for role in ROLES if role not in SCHEME_KEEPERS)


@pytest.fixture
def keeper(make_user):
    return make_user("fixture-keeper", "client_services")


@pytest.fixture
def scheme():
    return make_scheme("CLIENT", "Client's own number")


@pytest.fixture
def site(clinic):
    return make_site(clinic, "MAIN", "Main Office")


@pytest.fixture
def hale(keeper, clinic, scheme):
    return record_clinician(
        keeper, clinic, "Example-Hale", given_names="Avery", identifiers=[(scheme, "D-07")]
    )


@pytest.fixture
def pages(hale, scheme):
    """Every route of clients.clinician_urls, by name, for `hale`, his identifier and link."""
    identifier = hale.identifiers.get()
    link = hale.affiliations.get()
    return {
        "list": reverse("clinicians:list"),
        "create": reverse("clinicians:create"),
        "detail": reverse("clinicians:detail", args=[hale.pk]),
        "edit": reverse("clinicians:edit", args=[hale.pk]),
        "identifier-add": reverse("clinicians:identifier-add", args=[hale.pk]),
        "identifier-edit": reverse("clinicians:identifier-edit", args=[hale.pk, identifier.pk]),
        "affiliation-add": reverse("clinicians:affiliation-add", args=[hale.pk]),
        "affiliation-edit": reverse("clinicians:affiliation-edit", args=[hale.pk, link.pk]),
        "scheme-list": reverse("clinicians:scheme-list"),
        "scheme-create": reverse("clinicians:scheme-create"),
        "scheme-edit": reverse("clinicians:scheme-edit", args=[scheme.pk]),
    }


READ_PAGES = ("list", "detail", "scheme-list")
CLINICIAN_FORMS = (
    "create",
    "edit",
    "identifier-add",
    "identifier-edit",
    "affiliation-add",
    "affiliation-edit",
)
SCHEME_FORMS = ("scheme-create", "scheme-edit")


def sign_in(client, make_user, role):
    client.force_login(make_user(f"user-{role}", role))


def stored():
    return (
        Clinician.objects.count(),
        ClinicianIdentifier.objects.count(),
        ClinicianAffiliation.objects.count(),
        IdentifierScheme.objects.count(),
        AuditEvent.objects.count(),
    )


def edit_data(clinician, **changes):
    data = {
        "family_name": clinician.family_name,
        "given_names": clinician.given_names,
        "credentials": clinician.credentials,
        "phone": clinician.phone,
        "fax": clinician.fax,
        "email": clinician.email,
        "urgent_contact": clinician.urgent_contact,
        "urgent_contact_note": clinician.urgent_contact_note,
        "notes": clinician.notes,
        "is_active": "on" if clinician.is_active else "",
        "expected_revision": clinician.revision,
        "reason": "Corrected on request",
    }
    return data | changes


def status_data(record, **changes):
    data = {
        "is_active": "on" if record.is_active else "",
        "expected_revision": record.revision,
        "reason": "Corrected on request",
    }
    return data | changes


def token_of(response):
    return response.context["form"].data["confirm_duplicates_offered"]


# --- Who may open and submit what --------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_every_staff_role_reads_the_lists_and_the_record(client, make_user, pages, role):
    sign_in(client, make_user, role)
    for name in READ_PAGES:
        response = client.get(pages[name])
        assert response.status_code == 200, name
    assert b"Example-Hale" in client.get(pages["list"]).content
    detail = client.get(pages["detail"]).content
    assert b"Example-Hale" in detail and b"D-07" in detail
    assert b"Client&#x27;s own number" in client.get(pages["scheme-list"]).content


@pytest.mark.parametrize("role", ROLES)
def test_controls_follow_the_role(client, make_user, pages, role):
    sign_in(client, make_user, role)
    shown = (
        client.get(pages["list"]).content
        + client.get(pages["detail"]).content
        + client.get(pages["scheme-list"]).content
    ).decode()
    keeps = role in KEEPERS
    for name in ("create", "edit", "identifier-add", "identifier-edit", "affiliation-add"):
        assert (f'href="{pages[name]}"' in shown) is keeps, (role, name)
    assert (f'href="{pages["scheme-create"]}"' in shown) is (role in SCHEME_KEEPERS)
    assert (f'href="{pages["scheme-edit"]}"' in shown) is (role in SCHEME_KEEPERS)


@pytest.mark.parametrize("role", KEEPERS)
def test_keepers_open_every_clinician_form(client, make_user, pages, role):
    sign_in(client, make_user, role)
    for name in CLINICIAN_FORMS:
        assert client.get(pages[name]).status_code == 200, name


@pytest.mark.parametrize("role", SCHEME_KEEPERS)
def test_scheme_keepers_open_the_scheme_forms(client, make_user, pages, role):
    sign_in(client, make_user, role)
    for name in SCHEME_FORMS:
        assert client.get(pages[name]).status_code == 200, name


@pytest.mark.parametrize("role", NO_KEEP)
def test_other_roles_cannot_open_or_submit_a_clinician_form(client, make_user, pages, hale, role):
    sign_in(client, make_user, role)
    before = stored()
    for name in CLINICIAN_FORMS:
        assert client.get(pages[name]).status_code == 403, name
        data = edit_data(hale, family_name="Refused")
        assert client.post(pages[name], data).status_code == 403, name
    assert stored() == before
    hale.refresh_from_db()
    assert hale.family_name == "Example-Hale" and hale.revision == 1


@pytest.mark.parametrize("role", NO_SCHEME)
def test_other_roles_cannot_open_or_submit_a_scheme_form(client, make_user, pages, role):
    sign_in(client, make_user, role)
    before = stored()
    for name in SCHEME_FORMS:
        assert client.get(pages[name]).status_code == 403, name
        data = {"name": "Refused", "code": "REF", "description": "", "expected_revision": 1}
        assert client.post(pages[name], data).status_code == 403, name
    assert stored() == before


def test_a_portal_account_is_refused_every_page(client, make_user, clinic, pages):
    client.force_login(make_user("portal", client=clinic))
    before = stored()
    for name, url in pages.items():
        assert client.get(url).status_code == 403, name
        assert client.post(url, {"family_name": "Refused"}).status_code == 403, name
    assert stored() == before


def test_an_account_without_a_lab_role_and_a_visitor_are_refused(client, make_user, pages):
    client.force_login(make_user("owner", is_staff=True, is_superuser=True))
    assert client.get(pages["list"]).status_code == 403
    assert client.get(pages["detail"]).status_code == 403
    client.logout()
    for url in pages.values():
        for response in (client.get(url), client.post(url, {})):
            assert response.status_code == 302 and "login" in response["Location"]


def test_pages_are_not_stored_by_the_browser(client, make_user, pages):
    sign_in(client, make_user, "supervisor")
    for name, url in pages.items():
        assert "no-store" in client.get(url)["Cache-Control"], name
    saved = client.post(pages["scheme-create"], {"name": "Registration", "code": "REG"})
    assert saved.status_code == 302 and "no-store" in saved["Cache-Control"]


# --- Unknown records and another clinician's records -------------------------------------------


def test_another_clinicians_identifier_or_organization_answers_404(
    client, make_user, keeper, clinic, hospital, scheme, hale
):
    moreno = record_clinician(keeper, hospital, "Example-Moreno", identifiers=[(scheme, "D-12")])
    foreign_identifier = moreno.identifiers.get()
    foreign_link = moreno.affiliations.get()
    sign_in(client, make_user, "supervisor")
    before = stored()
    urls = [
        reverse("clinicians:identifier-edit", args=[hale.pk, foreign_identifier.pk]),
        reverse("clinicians:affiliation-edit", args=[hale.pk, foreign_link.pk]),
        reverse("clinicians:identifier-edit", args=[hale.pk, foreign_identifier.pk + 999]),
        reverse("clinicians:affiliation-edit", args=[hale.pk, foreign_link.pk + 999]),
        reverse("clinicians:detail", args=[hale.pk + 999]),
        reverse("clinicians:edit", args=[hale.pk + 999]),
        reverse("clinicians:identifier-add", args=[hale.pk + 999]),
        reverse("clinicians:affiliation-add", args=[hale.pk + 999]),
        reverse("clinicians:scheme-edit", args=[scheme.pk + 999]),
    ]
    for url in urls:
        assert client.get(url).status_code == 404, url
        assert client.post(url, status_data(foreign_identifier)).status_code == 404, url
    assert stored() == before
    assert ClinicianIdentifier.objects.get(pk=foreign_identifier.pk).is_active


# --- Happy paths -------------------------------------------------------------------------------


def new_data(clinic, scheme, **changes):
    data = {
        "family_name": "Example-Okafor",
        "given_names": "Priya",
        "credentials": "MD",
        "phone": "555-0153",
        "urgent_contact": "phone",
        "urgent_contact_note": "",
        "notes": "",
        "client": clinic.pk,
        "identifier_scheme": scheme.pk,
        "identifier_value": "D-99",
    }
    return data | changes


@pytest.mark.parametrize("role", KEEPERS)
def test_keepers_record_change_and_end_through_the_pages(
    client, make_user, clinic, hospital, scheme, role
):
    actor = make_user(f"keeper-{role}", role)
    client.force_login(actor)
    created = client.post(reverse("clinicians:create"), new_data(clinic, scheme))
    clinician = Clinician.objects.get()
    assert created.status_code == 302
    assert created["Location"] == reverse("clinicians:detail", args=[clinician.pk])
    assert clinician.created_by == actor and clinician.identifiers.get().value == "D-99"
    assert clinician.affiliations.get().client == clinic

    saved = client.post(
        reverse("clinicians:edit", args=[clinician.pk]),
        edit_data(clinician, phone="555-0199", reason="Number changed"),
    )
    assert saved.status_code == 302
    clinician.refresh_from_db()
    assert clinician.phone == "555-0199" and clinician.revision == 2

    added = client.post(
        reverse("clinicians:identifier-add", args=[clinician.pk]),
        {"scheme": scheme.pk, "value": "D-100"},
    )
    assert added.status_code == 302
    second = clinician.identifiers.get(value="D-100")
    changed = client.post(
        reverse("clinicians:identifier-edit", args=[clinician.pk, second.pk]),
        status_data(second, is_active="", reason="Written wrongly"),
    )
    assert changed.status_code == 302
    second.refresh_from_db()
    assert not second.is_active and second.revision == 2

    linked = client.post(
        reverse("clinicians:affiliation-add", args=[clinician.pk]) + f"?client={hospital.pk}", {}
    )
    assert linked.status_code == 302
    link = clinician.affiliations.get(client=hospital)
    ended = client.post(
        reverse("clinicians:affiliation-edit", args=[clinician.pk, link.pk]),
        status_data(link, is_active="", reason="Left the hospital"),
    )
    assert ended.status_code == 302
    link.refresh_from_db()
    assert not link.is_active

    recorded = {e.action: e for e in events()}
    assert set(recorded) == {
        "clinician.created",
        "clinician_affiliation.added",
        "clinician_identifier.added",
        "clinician.updated",
        "clinician_identifier.updated",
        "clinician_affiliation.updated",
    }
    assert all(e.actor == actor for e in recorded.values())
    assert recorded["clinician.updated"].reason == "Number changed"
    detail = client.get(reverse("clinicians:detail", args=[clinician.pk])).content.decode()
    assert "Number changed" in detail and "Left the hospital" in detail
    assert "Written wrongly" in detail
    assert "555-0199" in detail  # the page shows the number, the history does not
    assert "555-0199" not in payload_text(*events())


def test_the_pages_keep_names_out_of_the_history_but_show_them_on_the_record(
    client, make_user, keeper, clinic
):
    clinician = record_clinician(keeper, clinic, **PERSONAL)
    client.force_login(make_user("viewer", "billing"))
    detail = client.get(reverse("clinicians:detail", args=[clinician.pk])).content.decode()
    for value in ("Zzfamily", "Qqgiven", "555-0177", "zz.person@example.invalid"):
        assert value in detail
    assert "Ring the zznote bell" in detail
    assert not any(value in payload_text(*events()) for value in PERSONAL_TEXT)


def test_a_new_scheme_and_its_changes_through_the_pages(client, make_user):
    actor = make_user("keeper", "supervisor")
    client.force_login(actor)
    saved = client.post(
        reverse("clinicians:scheme-create"),
        {"name": "Professional registration number", "code": " reg ", "description": "Board"},
    )
    assert saved.status_code == 302 and saved["Location"] == reverse("clinicians:scheme-list")
    scheme = IdentifierScheme.objects.get()
    assert scheme.code == "REG"
    changed = client.post(
        reverse("clinicians:scheme-edit", args=[scheme.pk]),
        {
            "name": "Registration",
            "description": "Board",
            "expected_revision": 1,
            "reason": "Shorter name",
            "is_active": "on",
        },
    )
    assert changed.status_code == 302
    scheme.refresh_from_db()
    assert scheme.name == "Registration" and scheme.revision == 2
    retired = client.post(
        reverse("clinicians:scheme-edit", args=[scheme.pk]),
        {
            "name": "Registration",
            "description": "Board",
            "expected_revision": 2,
            "reason": "Retired",
        },
    )
    assert retired.status_code == 302
    scheme.refresh_from_db()
    assert not scheme.is_active
    refused = client.post(reverse("clinicians:scheme-create"), {"name": "Another", "code": "REG"})
    assert refused.status_code == 200 and b"already uses this code" in refused.content
    page = client.get(reverse("clinicians:scheme-edit", args=[scheme.pk])).content
    assert b"Retired" in page or b"retired" in page
    assert b"Shorter name" in page  # the scheme's history


def test_a_retired_scheme_is_not_offered_on_the_forms(client, make_user, scheme, hale):
    client.force_login(make_user("keeper", "supervisor"))
    live = make_scheme("NPN", "National provider number")
    gone = make_scheme("OLD", "Old numbering", is_active=False)
    for name in ("clinicians:create", "clinicians:identifier-add"):
        form = client.get(reverse(name, args=[hale.pk] if "identifier" in name else [])).context[
            "form"
        ]
        field = "identifier_scheme" if name == "clinicians:create" else "scheme"
        offered = set(form.fields[field].queryset.values_list("pk", flat=True))
        assert live.pk in offered and gone.pk not in offered
    refused = client.post(
        reverse("clinicians:identifier-add", args=[hale.pk]), {"scheme": gone.pk, "value": "X-1"}
    )
    assert refused.status_code == 200 and hale.identifiers.count() == 1


# --- Duplicates through the page ---------------------------------------------------------------


@pytest.fixture
def holder(keeper, clinic, scheme):
    return record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])


@pytest.fixture
def other(keeper, clinic):
    return record_clinician(keeper, clinic, "Example-Other", given_names="Quinn")


def test_adding_a_held_identifier_shows_the_notice_and_save_anyway_saves_it(
    client, make_user, scheme, holder, other
):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:identifier-add", args=[other.pk])
    first = client.post(url, {"scheme": scheme.pk, "value": "d 07"})
    assert first.status_code == 200 and not other.identifiers.exists()
    page = first.content.decode()
    assert "Check identifier" in page and "Example-Holder" in page
    assert 'name="confirm_duplicates"' in page
    assert 'name="confirm_duplicates_offered"' in page
    assert reverse("clinicians:detail", args=[holder.pk]) in page

    second = client.post(
        url,
        {
            "scheme": scheme.pk,
            "value": "d 07",
            "confirm_duplicates": "on",
            "confirm_duplicates_offered": token_of(first),
        },
    )
    assert second.status_code == 302
    assert other.identifiers.get().value == "d 07"
    assert events("clinician_identifier.added")[-1].after["confirmed_duplicate_of"] == [holder.pk]
    detail = client.get(second["Location"]).content.decode()
    assert "Confirmed as a different clinician from" in detail and "Example-Holder" in detail


def test_the_box_alone_does_not_confirm_a_duplicate(client, make_user, scheme, holder, other):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:identifier-add", args=[other.pk])
    ticked = client.post(url, {"scheme": scheme.pk, "value": "D-07", "confirm_duplicates": "on"})
    assert ticked.status_code == 200 and b"Check identifier" in ticked.content
    assert not other.identifiers.exists()


def test_a_forged_or_foreign_token_shows_the_notice_again_and_saves_nothing(
    client, make_user, keeper, clinic, scheme, holder, other
):
    client.force_login(make_user("keeper2", "client_services"))
    url = reverse("clinicians:identifier-add", args=[other.pk])
    third = record_clinician(keeper, clinic, "Example-Third")
    foreign = client.post(
        reverse("clinicians:identifier-add", args=[third.pk]),
        {"scheme": scheme.pk, "value": "D-07"},
    )
    for forged in ("forged", "", token_of(foreign)[:-4] + "AAAA", token_of(foreign)):
        response = client.post(
            url,
            {
                "scheme": scheme.pk,
                "value": "D-07",
                "confirm_duplicates": "on",
                "confirm_duplicates_offered": forged,
            },
        )
        assert response.status_code == 200, forged
        assert b"Check identifier" in response.content, forged
        # The notice carries a token of this page, not the forged one.
        assert token_of(response) not in ("forged", "")
    assert not other.identifiers.exists() and third.identifiers.count() == 0


def test_a_token_issued_before_the_holders_changed_is_not_accepted_by_the_page(
    client, make_user, keeper, clinic, scheme, holder, other
):
    client.force_login(make_user("keeper2", "client_services"))
    url = reverse("clinicians:identifier-add", args=[other.pk])
    first = client.post(url, {"scheme": scheme.pk, "value": "D-07"})
    newcomer = record_clinician(keeper, clinic, "Example-Newcomer")
    try:
        give(keeper, newcomer, scheme, "D-07")
    except DuplicateIdentifier as notice:
        give(
            keeper,
            newcomer,
            scheme,
            "D-07",
            confirm_duplicates=True,
            confirmation=notice.confirmation,
        )
    stale = client.post(
        url,
        {
            "scheme": scheme.pk,
            "value": "D-07",
            "confirm_duplicates": "on",
            "confirm_duplicates_offered": token_of(first),
        },
    )
    assert stale.status_code == 200 and b"Example-Newcomer" in stale.content
    assert not other.identifiers.exists()


def test_a_new_clinician_with_a_held_identifier_round_trips_through_the_page(
    client, make_user, clinic, scheme, holder
):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:create")
    data = new_data(clinic, scheme, identifier_value="D 07", family_name="Example-New")
    first = client.post(url, data)
    assert first.status_code == 200 and b"Check identifier" in first.content
    assert Clinician.objects.filter(family_name="Example-New").count() == 0
    assert first.context["form"]["family_name"].value() == "Example-New"  # what was typed stays
    data["given_names"] = "Avery"  # The new clinician has no stored revision.
    second = client.post(
        url, data | {"confirm_duplicates": "on", "confirm_duplicates_offered": token_of(first)}
    )
    assert second.status_code == 302
    assert Clinician.objects.get(family_name="Example-New").identifiers.get().value == "D 07"


def test_reactivating_a_clinician_with_a_held_identifier_round_trips_through_the_page(
    client, make_user, keeper, clinic, scheme, holder
):
    update_clinician(
        actor=keeper,
        clinician_id=holder.pk,
        expected_revision=1,
        reason="Left",
        is_active=False,
    )
    rival = record_clinician(keeper, clinic, "Example-Rival", identifiers=[(scheme, "D-07")])
    client.force_login(make_user("keeper2", "client_services"))
    holder.refresh_from_db()
    url = reverse("clinicians:edit", args=[holder.pk])
    data = edit_data(holder, is_active="on", reason="Back")
    first = client.post(url, data)
    assert first.status_code == 200 and b"Check identifier" in first.content
    assert b"Example-Rival" in first.content
    assert not Clinician.objects.get(pk=holder.pk).is_active
    update_clinician(
        actor=keeper,
        clinician_id=holder.pk,
        expected_revision=holder.revision,
        reason="Correction",
        family_name="Example-Corrected",
    )
    confirmed = {"confirm_duplicates": "on", "confirm_duplicates_offered": token_of(first)}
    stale = client.post(url, data | confirmed)
    assert stale.status_code == 200 and b"This clinician changed" in stale.content
    holder.refresh_from_db()
    assert not holder.is_active
    data = edit_data(holder, is_active="on", reason="Back")
    fresh = client.post(url, data | confirmed)
    assert fresh.status_code == 200 and b"Check identifier" in fresh.content
    assert not fresh.context["form"]["confirm_duplicates"].value()
    assert not Clinician.objects.get(pk=holder.pk).is_active
    second = client.post(
        url, data | {"confirm_duplicates": "on", "confirm_duplicates_offered": token_of(fresh)}
    )
    assert second.status_code == 302
    assert Clinician.objects.get(pk=holder.pk).is_active
    assert rival.pk in events("clinician.updated")[-1].after["confirmed_duplicate_of"]


def test_reactivating_an_identifier_with_a_held_value_round_trips_through_the_page(
    client, make_user, keeper, clinic, scheme, holder, other
):
    identifier = holder.identifiers.get()
    update_identifier(
        actor=keeper,
        identifier_id=identifier.pk,
        expected_revision=1,
        reason="Wrong",
        is_active=False,
    )
    give(keeper, other, scheme, "D-07")
    identifier.refresh_from_db()
    client.force_login(make_user("keeper2", "client_services"))
    url = reverse("clinicians:identifier-edit", args=[holder.pk, identifier.pk])
    data = status_data(identifier, is_active="on", reason="Right after all")
    first = client.post(url, data)
    assert first.status_code == 200 and b"Check identifier" in first.content
    second = client.post(
        url, data | {"confirm_duplicates": "on", "confirm_duplicates_offered": token_of(first)}
    )
    assert second.status_code == 302
    assert ClinicianIdentifier.objects.get(pk=identifier.pk).is_active


# --- Stale forms and refused saves keep what was typed -----------------------------------------


def test_a_stale_clinician_edit_says_so_and_keeps_what_was_typed(client, make_user, hale):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:edit", args=[hale.pk])
    opened = edit_data(hale, notes="Typed note", reason="Typed reason")
    assert client.post(url, edit_data(hale, credentials="DO", reason="First")).status_code == 302
    refused = client.post(url, opened)
    assert refused.status_code == 200
    assert b"This clinician changed" in refused.content
    assert b"Typed note" in refused.content and b"Typed reason" in refused.content
    hale.refresh_from_db()
    assert hale.notes == "" and hale.credentials == "DO" and hale.revision == 2
    assert len(events("clinician.updated")) == 1


def test_a_stale_identifier_link_and_scheme_form_say_so(client, make_user, hale, scheme, site):
    client.force_login(make_user("keeper", "supervisor"))
    identifier = hale.identifiers.get()
    link = hale.affiliations.get()
    cases = (
        (
            reverse("clinicians:identifier-edit", args=[hale.pk, identifier.pk]),
            identifier,
            b"This identifier changed",
        ),
        (
            reverse("clinicians:affiliation-edit", args=[hale.pk, link.pk]),
            link,
            b"This organization link changed",
        ),
    )
    for url, record, message in cases:
        opened = status_data(record, is_active="", reason="Typed reason")
        # Another person's change comes first.
        type(record).objects.filter(pk=record.pk).update(revision=record.revision + 1)
        refused = client.post(url, opened)
        assert refused.status_code == 200 and message in refused.content, url
        assert b"Typed reason" in refused.content
        record.refresh_from_db()
        assert record.is_active
    scheme_url = reverse("clinicians:scheme-edit", args=[scheme.pk])
    opened = {
        "name": "Typed name",
        "description": "",
        "expected_revision": 1,
        "reason": "Typed reason",
        "is_active": "on",
    }
    IdentifierScheme.objects.filter(pk=scheme.pk).update(revision=2)
    refused = client.post(scheme_url, opened)
    assert refused.status_code == 200 and b"This identifier scheme changed" in refused.content
    assert b"Typed name" in refused.content and b"Typed reason" in refused.content
    assert IdentifierScheme.objects.get(pk=scheme.pk).name == "Client's own number"


def test_a_save_the_form_refuses_keeps_what_was_typed(client, make_user, hale, clinic, scheme):
    client.force_login(make_user("keeper", "client_services"))
    refused = client.post(
        reverse("clinicians:edit", args=[hale.pk]),
        edit_data(hale, family_name="", notes="Typed note", reason="Typed reason"),
    )
    assert refused.status_code == 200 and b"Typed note" in refused.content
    assert b"Typed reason" in refused.content
    nothing = client.post(reverse("clinicians:edit", args=[hale.pk]), edit_data(hale))
    assert nothing.status_code == 200 and b"Change at least one detail" in nothing.content
    no_reason = client.post(
        reverse("clinicians:edit", args=[hale.pk]), edit_data(hale, notes="x", reason="")
    )
    assert no_reason.status_code == 200 and Clinician.objects.get().notes == ""
    created = client.post(
        reverse("clinicians:create"),
        new_data(clinic, scheme, family_name="Example-Typed", urgent_contact="email"),
    )
    assert created.status_code == 200 and b"Example-Typed" in created.content  # email missing
    assert Clinician.objects.count() == 1


@pytest.mark.parametrize("junk", ["abc", "1e9", "-1", "9" * 30, " ", "%00", "1; DROP TABLE x"])
def test_malformed_input_is_never_a_server_error(client, make_user, hale, junk):
    client.force_login(make_user("keeper", "supervisor"))
    identifier = hale.identifiers.get()
    for url in (
        reverse("clinicians:edit", args=[hale.pk]),
        reverse("clinicians:identifier-edit", args=[hale.pk, identifier.pk]),
        reverse("clinicians:identifier-add", args=[hale.pk]),
        reverse("clinicians:affiliation-add", args=[hale.pk]),
        reverse("clinicians:create"),
        reverse("clinicians:scheme-create"),
        reverse("clinicians:list"),
    ):
        posted = {
            "expected_revision": junk,
            "scheme": junk,
            "client": junk,
            "site": junk,
            "value": junk,
            "family_name": junk,
            "is_active": junk,
        }
        assert client.post(url + f"?client={junk}", posted).status_code in (200, 302), (url, junk)
        assert client.get(
            url, {"client": junk, "page": junk, "q": junk, "scheme": junk}
        ).status_code in (
            200,
            302,
        )


# --- Organizations ----------------------------------------------------------------------------


@pytest.fixture
def places(clinic, hospital):
    return {
        "clinic": make_site(clinic, "MAIN", "Clinic Main Office"),
        "closed": make_site(clinic, "OLD", "Clinic Closed Wing", is_active=False),
        "hospital": make_site(hospital, "SURG", "Hospital Surgery Unit"),
    }


def test_adding_an_organization_is_two_steps(client, make_user, hale, clinic, hospital, places):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:affiliation-add", args=[hale.pk])
    chooser = client.get(url)
    assert chooser.status_code == 200 and "choice" in chooser.context
    assert b"Hospital Surgery Unit" not in chooser.content  # no site before an organization
    assert b"Clinic Main Office" not in chooser.content

    second = client.get(url, {"client": hospital.pk})
    assert second.status_code == 200 and "choice" not in second.context
    page = second.content.decode()
    assert "Hospital Surgery Unit" in page
    assert "Clinic Main Office" not in page and "Clinic Closed Wing" not in page
    offered = set(second.context["form"].fields["site"].queryset.values_list("pk", flat=True))
    assert offered == {places["hospital"].pk}

    clinic_step = client.get(url, {"client": clinic.pk})
    offered = set(clinic_step.context["form"].fields["site"].queryset.values_list("pk", flat=True))
    assert offered == {places["clinic"].pk}  # the closed site is not offered

    saved = client.post(url + f"?client={hospital.pk}", {"site": places["hospital"].pk})
    assert saved.status_code == 302
    link = hale.affiliations.get(client=hospital)
    assert link.site == places["hospital"]
    twice = client.post(url + f"?client={hospital.pk}", {"site": places["hospital"].pk})
    assert twice.status_code == 200 and b"already linked" in twice.content
    foreign = client.post(url + f"?client={clinic.pk}", {"site": places["hospital"].pk})
    assert foreign.status_code == 200 and hale.affiliations.count() == 2


def test_an_inactive_or_unknown_organization_falls_back_to_the_chooser(
    client, make_user, hale, hospital
):
    client.force_login(make_user("keeper", "client_services"))
    closed = Client.objects.create(name="Example Closed Practice", is_active=False)
    for param in (closed.pk, hospital.pk + 9999, "abc", "", "1.5"):
        response = client.get(
            reverse("clinicians:affiliation-add", args=[hale.pk]), {"client": param}
        )
        assert response.status_code == 200 and "choice" in response.context, param
    posted = client.post(
        reverse("clinicians:affiliation-add", args=[hale.pk]) + f"?client={closed.pk}", {}
    )
    assert posted.status_code == 200 and hale.affiliations.count() == 1
    # The same for the New clinician page: no organization is preset.
    page = client.get(reverse("clinicians:create"), {"client": closed.pk})
    assert page.status_code == 200 and page.context["preset_client"] is None
    assert "client" in page.context["form"].fields


def test_new_clinician_from_an_organization_offers_only_its_active_sites(
    client, make_user, clinic, hospital, places, scheme
):
    client.force_login(make_user("keeper", "client_services"))
    url = reverse("clinicians:create")
    page = client.get(url, {"client": clinic.pk})
    assert page.context["preset_client"] == clinic
    assert "client" not in page.context["form"].fields
    offered = set(page.context["form"].fields["site"].queryset.values_list("pk", flat=True))
    assert offered == {places["clinic"].pk}
    saved = client.post(
        url + f"?client={clinic.pk}",
        {"family_name": "Example-Site", "site": places["clinic"].pk, "urgent_contact": ""},
    )
    assert saved.status_code == 302
    assert Clinician.objects.get().affiliations.get().site == places["clinic"]
    foreign = client.post(
        url + f"?client={clinic.pk}",
        {"family_name": "Example-Other", "site": places["hospital"].pk},
    )
    assert foreign.status_code == 200 and Clinician.objects.count() == 1


def test_an_inactive_clinician_is_told_so_and_takes_no_new_links(client, make_user, keeper, hale):
    update_clinician(
        actor=keeper, clinician_id=hale.pk, expected_revision=1, reason="Left", is_active=False
    )
    client.force_login(make_user("keeper2", "client_services"))
    detail = client.get(reverse("clinicians:detail", args=[hale.pk]))
    assert b"This clinician is inactive" in detail.content
    assert reverse("clinicians:identifier-add", args=[hale.pk]).encode() not in detail.content
    refused = client.post(
        reverse("clinicians:identifier-add", args=[hale.pk]),
        {"scheme": IdentifierScheme.objects.get().pk, "value": "D-08"},
    )
    assert refused.status_code == 200 and b"inactive" in refused.content
    assert hale.identifiers.count() == 1


# --- List --------------------------------------------------------------------------------------


def test_the_list_searches_by_name_and_by_exact_identifier(
    client, make_user, keeper, clinic, scheme, hale
):
    moreno = record_clinician(keeper, clinic, "Example-Moreno", identifiers=[(scheme, "D-12")])
    client.force_login(make_user("reader", "pathologist"))
    url = reverse("clinicians:list")

    def names(**params):
        response = client.get(url, params)
        assert response.status_code == 200
        return sorted(row.family_name for row in response.context["page_obj"].object_list)

    assert names(q="avery hale") == ["Example-Hale"]
    assert names(q="d 12") == ["Example-Moreno"]
    assert names(q="D-1") == []  # a prefix of an identifier finds nothing
    assert names(q="example") == ["Example-Hale", "Example-Moreno"]
    assert names(scheme=scheme.pk) == ["Example-Hale", "Example-Moreno"]
    assert moreno.pk


def test_the_list_query_count_is_bounded_with_more_clinicians_than_one_page(
    client, make_user, keeper, clinic, hospital, scheme, django_assert_max_num_queries
):
    for number in range(30):
        clinician = record_clinician(
            keeper,
            clinic,
            f"Example-Clinician-{number:03}",
            identifiers=[(scheme, f"N-{number:04}")],
        )
        add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk)
    assert Clinician.objects.count() == 30
    client.force_login(make_user("reader", "billing"))
    client.get(reverse("clinicians:list"))  # warm content-type and permission caches
    with django_assert_max_num_queries(LIST_BUDGET):
        response = client.get(reverse("clinicians:list"))
    assert response.status_code == 200
    assert len(response.context["page_obj"].object_list) == 25  # one page of the 30
    page_two = client.get(reverse("clinicians:list"), {"page": 2})
    assert len(page_two.context["page_obj"].object_list) == 5


LIST_BUDGET = 18  # 16 today, whatever the number of rows: identifiers and links are prefetched


# --- The client page ---------------------------------------------------------------------------


def test_the_client_page_shows_its_clinicians_panel_and_the_count(
    client, make_user, keeper, clinic, hospital, scheme, hale
):
    gone = record_clinician(keeper, clinic, "Example-Gone")
    record_clinician(keeper, hospital, "Example-Elsewhere")
    update_clinician(
        actor=keeper, clinician_id=gone.pk, expected_revision=1, reason="Left", is_active=False
    )
    client.force_login(make_user("reader", "histotechnologist"))
    response = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert response.status_code == 200
    page = response.content.decode()
    assert 'id="clinicians-heading"' in page and "Example-Hale" in page
    assert "Example-Gone" in page and "Inactive clinician" in page
    assert "Example-Elsewhere" not in page
    assert response.context["clinician_count"] == 1  # active links of active clinicians
    assert f'href="{reverse("clinicians:list")}?client={clinic.pk}"' in page
    assert f'href="{reverse("clinicians:create")}?client=' not in page  # a reader cannot
    other_page = client.get(reverse("clients:client-detail", args=[hospital.pk]))
    assert "Example-Hale" not in other_page.content.decode()


def test_the_client_page_offers_adding_a_clinician_to_keepers_of_an_active_organization(
    client, make_user, clinic
):
    client.force_login(make_user("keeper", "client_services"))
    add = f'href="{reverse("clinicians:create")}?client={clinic.pk}"'
    empty = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert add in empty.content.decode() and empty.context["clinician_count"] == 0
    clinic.is_active = False
    clinic.save()
    closed = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert add not in closed.content.decode()


def test_the_client_page_clinician_count_counts_a_clinician_once(
    client, make_user, keeper, clinic, site, hale
):
    add_affiliation(actor=keeper, clinician_id=hale.pk, client_id=clinic.pk, site_id=site.pk)
    client.force_login(make_user("reader", "billing"))
    response = client.get(reverse("clients:client-detail", args=[clinic.pk]))
    assert response.context["clinician_count"] == 1
    assert len(response.context["clinician_links"]) == 2  # two links, one clinician


def test_a_changed_holder_requires_review_of_the_new_notice(client, keeper, scheme, holder, other):
    client.force_login(keeper)
    url = reverse("clinicians:identifier-add", args=[other.pk])
    data = {"scheme": scheme.pk, "value": "D-07"}
    first = client.post(url, data)
    assert holder.display_name.encode() in first.content
    update_clinician(
        actor=keeper,
        clinician_id=holder.pk,
        expected_revision=holder.revision,
        reason="Corrected the record",
        family_name="Example-Renamed",
    )
    confirm = {**data, "confirm_duplicates": "on", "confirm_duplicates_offered": token_of(first)}
    events_before = AuditEvent.objects.count()
    new_notice = client.post(url, confirm)
    assert new_notice.status_code == 200 and b"Example-Renamed" in new_notice.content
    assert not other.identifiers.exists() and AuditEvent.objects.count() == events_before
    form = new_notice.context["form"]
    assert not form["confirm_duplicates"].value()
    assert form["value"].value() == "D-07"
    assert token_of(new_notice) != token_of(first)
    confirm["confirm_duplicates_offered"] = token_of(new_notice)
    assert client.post(url, confirm).status_code == 302
    assert other.identifiers.get().value == "D-07"
    assert events("clinician_identifier.added")[-1].after["confirmed_duplicate_of"] == [holder.pk]


@pytest.mark.parametrize("reactivate", [False, True], ids=["add", "reactivate"])
def test_identifier_notice_uses_the_locked_clinician_name_and_revision(
    client, keeper, clinic, scheme, other, reactivate, monkeypatch
):
    from clients import clinician_views

    client.force_login(keeper)
    if reactivate:
        identifier = give(keeper, other, scheme, "D-07")
        identifier = update_identifier(
            actor=keeper,
            identifier_id=identifier.pk,
            expected_revision=1,
            is_active=False,
            reason="Retired",
        )
        url = reverse("clinicians:identifier-edit", args=[other.pk, identifier.pk])
        data = status_data(identifier, is_active="on", reason="Checked")
        service = "update_identifier"
    else:
        url = reverse("clinicians:identifier-add", args=[other.pk])
        data = {"scheme": scheme.pk, "value": "D-07"}
        service = "add_identifier"
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])

    # The page has already read the clinician when another keeper's correction arrives.
    # The service issues its notice from the newer reading and the page must show that name.
    write = getattr(clinician_views, service)

    def correct_before_notice(**kwargs):
        update_clinician(
            actor=keeper,
            clinician_id=other.pk,
            expected_revision=1,
            reason="Corrected",
            family_name="Example-First-Correction",
        )
        return write(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(clinician_views, service, correct_before_notice)
        first = client.post(url, data)
    assert first.status_code == 200
    assert first.context["clinician"].family_name == "Example-First-Correction"
    assert b"Example-First-Correction" in first.content
    update_clinician(
        actor=keeper,
        clinician_id=other.pk,
        expected_revision=2,
        reason="Corrected",
        family_name="Example-Second-Correction",
    )
    before = AuditEvent.objects.count()
    confirmed = {**data, "confirm_duplicates": "on", "confirm_duplicates_offered": token_of(first)}
    fresh = client.post(url, confirmed)
    assert fresh.status_code == 200 and b"Example-Second-Correction" in fresh.content
    assert not fresh.context["form"]["confirm_duplicates"].value()
    assert not other.identifiers.filter(is_active=True).exists()
    assert AuditEvent.objects.count() == before
    confirmed["confirm_duplicates_offered"] = token_of(fresh)
    assert client.post(url, confirmed).status_code == 302
    assert other.identifiers.get(is_active=True).value == "D-07"
    action = "clinician_identifier.updated" if reactivate else "clinician_identifier.added"
    assert events(action)[-1].after["confirmed_duplicate_of"] == [holder.pk]


def test_clinician_narrative_fields_explain_what_the_history_keeps(client, make_user, pages):
    client.force_login(make_user("clinician-supervisor", "supervisor"))
    for page, fields in [
        ("create", ["notes"]),
        ("edit", ["notes", "reason"]),
        ("identifier-edit", ["reason"]),
        ("affiliation-edit", ["reason"]),
        ("scheme-edit", ["reason"]),
    ]:
        response = client.get(pages[page])
        assert response.status_code == 200
        for name in fields:
            help_text = response.context["form"].fields[name].help_text
            for phrase in (
                "history as written",
                "clinicians' names and contact details",
                "patient details",
            ):
                assert phrase in help_text
            assert escape(help_text).encode() in response.content
