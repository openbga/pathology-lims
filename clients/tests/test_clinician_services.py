"""Changes to clinicians, their identifiers, their organizations and the identifier schemes
(clients.clinicians): who may make them, what they record, what they refuse. Synthetic data only."""

import json

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied, ValidationError

from clients import clinicians as services
from clients.clinician_selectors import search_clinicians
from clients.clinicians import (
    PERSONAL_VALUE,
    DuplicateIdentifier,
    add_affiliation,
    add_identifier,
    create_clinician,
    create_scheme,
    read_confirmation,
    update_affiliation,
    update_clinician,
    update_identifier,
    update_scheme,
)
from clients.models import Clinician, ClinicianAffiliation, ClinicianIdentifier, IdentifierScheme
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
from .conftest import READ_ONLY

pytestmark = pytest.mark.django_db

KEEPERS = ("supervisor", "client_services", "admin")
SCHEME_KEEPERS = ("supervisor", "admin")


@pytest.fixture
def keeper(make_user):
    return make_user("keeper", "client_services")


@pytest.fixture
def supervisor(make_user):
    return make_user("super", "supervisor")


@pytest.fixture
def scheme():
    return make_scheme("CLIENT", "Client's own number")


@pytest.fixture
def npn():
    return make_scheme("NPN", "National provider number")


@pytest.fixture
def site(clinic):
    return make_site(clinic)


def update_c(actor, clinician, reason="Corrected on request", **data):
    return update_clinician(
        actor=actor,
        clinician_id=clinician.pk,
        expected_revision=Clinician.objects.get(pk=clinician.pk).revision,
        reason=reason,
        **data,
    )


def set_identifier(actor, identifier, is_active, reason="Written wrongly", **confirm):
    return update_identifier(
        actor=actor,
        identifier_id=identifier.pk,
        expected_revision=ClinicianIdentifier.objects.get(pk=identifier.pk).revision,
        reason=reason,
        is_active=is_active,
        **confirm,
    )


def set_link(actor, link, is_active, reason="Moved on"):
    return update_affiliation(
        actor=actor,
        affiliation_id=link.pk,
        expected_revision=ClinicianAffiliation.objects.get(pk=link.pk).revision,
        reason=reason,
        is_active=is_active,
    )


def duplicate_of(call):
    with pytest.raises(DuplicateIdentifier) as raised:
        call()
    return raised.value


def confirmed(call):
    """Run `call(**confirm)`: when a duplicate notice comes back, confirm it as a person does."""
    try:
        return call()
    except DuplicateIdentifier as notice:
        return call(confirm_duplicates=True, confirmation=notice.confirmation)


# --- Roles -------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", KEEPERS)
def test_clinician_keepers_make_every_change(make_user, clinic, hospital, scheme, role):
    actor = make_user(f"actor-{role}", role)
    clinician = record_clinician(actor, clinic, identifiers=[(scheme, "D-07")])
    update_c(actor, clinician, phone="555-0100")
    identifier = give(actor, clinician, scheme, "D-08")
    set_identifier(actor, identifier, False)
    link = add_affiliation(actor=actor, clinician_id=clinician.pk, client_id=hospital.pk)
    set_link(actor, link, False)
    clinician.refresh_from_db()
    assert clinician.phone == "555-0100" and clinician.revision == 2
    assert clinician.identifiers.filter(is_active=True).count() == 1
    assert not ClinicianAffiliation.objects.get(pk=link.pk).is_active


@pytest.mark.parametrize("role", SCHEME_KEEPERS)
def test_supervisor_and_admin_keep_the_schemes(make_user, role):
    actor = make_user(f"actor-{role}", role)
    created = create_scheme(actor=actor, code=" reg ", name=" Registration ", reason="Needed")
    update_scheme(
        actor=actor,
        scheme_id=created.pk,
        expected_revision=1,
        reason="Retire",
        is_active=False,
    )
    created.refresh_from_db()
    assert (created.code, created.name, created.is_active, created.revision) == (
        "REG",
        "Registration",
        False,
        2,
    )


def refused_actors(make_user, clinic):
    users = [make_user(f"refused-{role}", role) for role in READ_ONLY]
    users.append(make_user("refused-owner", is_staff=True, is_superuser=True))  # no lab role
    users.append(make_user("refused-portal", client=clinic))
    users.append(make_user("refused-former", "client_services", is_active=False))
    return [*users, AnonymousUser()]


def test_every_clinician_write_refuses_other_roles_and_leaves_nothing(
    make_user, keeper, clinic, hospital, scheme, site
):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    before = (
        Clinician.objects.count(),
        ClinicianIdentifier.objects.count(),
        ClinicianAffiliation.objects.count(),
        AuditEvent.objects.count(),
    )
    for actor in refused_actors(make_user, clinic):
        calls = [
            lambda actor=actor: record_clinician(actor, clinic, family_name="Refused"),
            lambda actor=actor: update_clinician(
                actor=actor, clinician_id=clinician.pk, expected_revision=1, reason="x", notes="x"
            ),
            lambda actor=actor: add_identifier(
                actor=actor, clinician_id=clinician.pk, scheme=scheme, value="D-99"
            ),
            lambda actor=actor: update_identifier(
                actor=actor,
                identifier_id=identifier.pk,
                expected_revision=1,
                reason="x",
                is_active=False,
            ),
            lambda actor=actor: add_affiliation(
                actor=actor, clinician_id=clinician.pk, client_id=hospital.pk
            ),
            lambda actor=actor: update_affiliation(
                actor=actor,
                affiliation_id=link.pk,
                expected_revision=1,
                reason="x",
                is_active=False,
            ),
        ]
        for call in calls:
            with pytest.raises(PermissionDenied):
                call()
    after = (
        Clinician.objects.count(),
        ClinicianIdentifier.objects.count(),
        ClinicianAffiliation.objects.count(),
        AuditEvent.objects.count(),
    )
    assert after == before
    clinician.refresh_from_db()
    assert clinician.notes == "" and clinician.revision == 1


def test_schemes_are_kept_by_supervisor_and_admin_only(make_user, keeper, clinic, scheme):
    refused = [*refused_actors(make_user, clinic), keeper]  # client services does not keep them
    for actor in refused:
        with pytest.raises(PermissionDenied):
            create_scheme(actor=actor, code="NEW", name="Refused")
        with pytest.raises(PermissionDenied):
            update_scheme(
                actor=actor, scheme_id=scheme.pk, expected_revision=1, reason="x", name="Refused"
            )
    assert list(IdentifierScheme.objects.values_list("code", flat=True)) == ["CLIENT"]
    assert not AuditEvent.objects.exists()


def test_a_role_taken_away_before_the_account_is_held_refuses_the_change(
    keeper, clinic, monkeypatch
):
    """The role is checked again on the reading taken under the account's lock."""
    from django.contrib.auth.models import Group

    real = services.hold_actor

    def losing_role(actor):
        keeper.groups.remove(Group.objects.get(name="client_services"))
        return real(actor)

    monkeypatch.setattr(services, "hold_actor", losing_role)
    with pytest.raises(PermissionDenied):
        record_clinician(keeper, clinic, family_name="Refused")
    assert not Clinician.objects.exists()


# --- Audit -------------------------------------------------------------------------------------


def test_each_change_records_one_attributed_event_with_its_reason(
    keeper, supervisor, clinic, hospital, scheme
):
    mark = 0
    created = create_scheme(actor=supervisor, code="REG", name="Registration", reason="Needed")
    assert [(e.action, e.actor, e.reason) for e in events()] == [
        ("identifier_scheme.created", supervisor, "Needed")
    ]
    mark = len(events())

    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    assert [(e.action, e.actor) for e in events(skip=mark)] == [
        ("clinician.created", keeper),
        ("clinician_affiliation.added", keeper),
        ("clinician_identifier.added", keeper),
    ]
    assert events("clinician.created")[-1].reason == "Recorded for a test"
    mark = len(events())

    update_c(keeper, clinician, reason=" Credentials corrected ", credentials="DO")
    (event,) = events(skip=mark)
    assert (event.action, event.actor, event.reason) == (
        "clinician.updated",
        keeper,
        "Credentials corrected",
    )
    assert (event.before["credentials"], event.after["credentials"]) == ("", "DO")
    mark = len(events())

    identifier = give(keeper, clinician, scheme, "D-08")
    link = add_affiliation(
        actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk, reason="Joined"
    )
    assert [(e.action, e.object_type) for e in events(skip=mark)] == [
        ("clinician_identifier.added", "clients.clinicianidentifier"),
        ("clinician_affiliation.added", "clients.clinicianaffiliation"),
    ]
    assert events("clinician_affiliation.added")[-1].reason == "Joined"
    mark = len(events())

    set_identifier(keeper, identifier, False, reason="Two digits transposed")
    set_link(keeper, link, False, reason="Left the hospital")
    updated = {e.action: e for e in events(skip=mark)}
    assert len(updated) == 2
    assert updated["clinician_identifier.updated"].reason == "Two digits transposed"
    assert updated["clinician_identifier.updated"].before["is_active"] is True
    assert updated["clinician_identifier.updated"].after["is_active"] is False
    assert updated["clinician_affiliation.updated"].reason == "Left the hospital"
    assert all(e.actor == keeper for e in updated.values())

    update_scheme(
        actor=supervisor, scheme_id=created.pk, expected_revision=1, reason="Renamed", name="Reg."
    )
    last = events("identifier_scheme.updated")[-1]
    assert (last.before["name"], last.after["name"], last.reason) == (
        "Registration",
        "Reg.",
        "Renamed",
    )


def test_the_event_is_written_in_the_same_transaction_as_the_change(
    keeper, clinic, scheme, monkeypatch
):
    clinician = record_clinician(keeper, clinic)

    def failing(**_):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(services, "record_event", failing)
    with pytest.raises(RuntimeError):
        record_clinician(keeper, clinic, family_name="Lost")
    with pytest.raises(RuntimeError):
        update_c(keeper, clinician, notes="Lost")
    with pytest.raises(RuntimeError):
        give(keeper, clinician, scheme, "D-07")
    assert list(Clinician.objects.values_list("family_name", flat=True)) == ["Example-Hale"]
    assert Clinician.objects.get().notes == "" and Clinician.objects.get().revision == 1
    assert not ClinicianIdentifier.objects.exists()


def test_clinician_events_never_hold_a_name_or_contact_detail(keeper, clinic, hospital, scheme):
    clinician = record_clinician(
        keeper, clinic, identifiers=[(scheme, "ZZ-9981")], notes="Internal note", **PERSONAL
    )
    created = events("clinician.created")[0]
    for name in ("family_name", "given_names", "phone", "fax", "email", "urgent_contact_note"):
        assert created.after[name] == PERSONAL_VALUE, name
    assert created.after["credentials"] == "MD" and created.after["urgent_contact"] == "phone"

    update_c(
        keeper,
        clinician,
        family_name="Zzchanged",
        given_names="Qqchanged",
        phone="555-0188",
        fax="",
        email="zz.changed@example.invalid",
        urgent_contact_note="Ring the zzchanged bell",
    )
    updated = events("clinician.updated")[0]
    assert updated.after["personal_details_changed"] == [
        "email",
        "family_name",
        "fax",
        "given_names",
        "phone",
        "urgent_contact_note",
    ]
    assert updated.after["fax"] == ""  # cleared: nothing to hide
    add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk)
    give(keeper, clinician, scheme, "ZZ-9982")

    text = payload_text(*events())
    for value in (*PERSONAL_TEXT, "Zzchanged", "Qqchanged", "555-0188", "zz.changed", "zzchanged"):
        assert value not in text, value
    assert "ZZ-9981" not in text and "ZZ-9982" not in text  # an identifier's value either
    assert "personal_details_changed" in text


def test_only_the_changed_personal_fields_are_listed(keeper, clinic):
    clinician = record_clinician(keeper, clinic, **PERSONAL)
    update_c(keeper, clinician, credentials="DO")
    event = events("clinician.updated")[0]
    assert "personal_details_changed" not in event.after
    update_c(keeper, clinician, phone="555-0189")
    assert events("clinician.updated")[1].after["personal_details_changed"] == ["phone"]


def test_identifier_events_never_hold_the_identifier_value(keeper, clinic, scheme):
    # Invented endings in letters, which no database id can be or contain: the payloads name the
    # clinician by its id, and a digit ending (once "77") matched a clinician created as id 77.
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "Secret-Qxw")])
    identifier = give(keeper, clinician, scheme, "Secret-Zvk")
    set_identifier(keeper, identifier, False)
    text = payload_text(*events(object_type="clients.clinicianidentifier"))
    assert "Secret" not in text and "Qxw" not in text and "Zvk" not in text
    assert len(events(object_type="clients.clinicianidentifier")) == 3
    assert events("clinician_identifier.added")[0].after["scheme"] == scheme.pk


# --- Stale, no-change, reason and flags --------------------------------------------------------


def test_stale_revisions_are_refused_and_nothing_is_written(
    keeper, supervisor, clinic, scheme, site
):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    count = AuditEvent.objects.count()
    stale = {"expected_revision": 5, "reason": "Typed"}
    calls = [
        (lambda: update_clinician(actor=keeper, clinician_id=clinician.pk, notes="x", **stale)),
        (
            lambda: update_identifier(
                actor=keeper, identifier_id=identifier.pk, is_active=False, **stale
            )
        ),
        (
            lambda: update_affiliation(
                actor=keeper, affiliation_id=link.pk, is_active=False, **stale
            )
        ),
        (lambda: update_scheme(actor=supervisor, scheme_id=scheme.pk, is_active=False, **stale)),
    ]
    for call in calls:
        with pytest.raises(ValidationError) as refused:
            call()
        assert "changed" in refused.value.messages[0]
    for record in (clinician, identifier, link, scheme):
        record.refresh_from_db()
        assert record.revision == 1
    assert clinician.notes == "" and identifier.is_active and link.is_active and scheme.is_active
    assert AuditEvent.objects.count() == count


def test_a_save_that_changes_nothing_is_refused(keeper, supervisor, clinic, hospital, scheme):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")], **PERSONAL)
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    count = AuditEvent.objects.count()
    unchanged = [
        lambda: update_c(keeper, clinician, phone="555-0177"),
        lambda: update_c(keeper, clinician, phone="  555-0177 ", given_names=" Qqgiven"),
        lambda: update_c(keeper, clinician, is_active=True),
        lambda: set_identifier(keeper, identifier, True),
        lambda: set_link(keeper, link, True),
        lambda: update_scheme(
            actor=supervisor, scheme_id=scheme.pk, expected_revision=1, reason="x", name=scheme.name
        ),
        lambda: update_scheme(
            actor=supervisor,
            scheme_id=scheme.pk,
            expected_revision=1,
            reason="x",
            name=f" {scheme.name} ",
            description="  ",
        ),
    ]
    for call in unchanged:
        with pytest.raises(ValidationError) as refused:
            call()
        assert "Change at least one detail" in refused.value.messages[0] or (
            "Change at least one detail" in " ".join(refused.value.messages)
        )
    assert AuditEvent.objects.count() == count
    clinician.refresh_from_db()
    assert clinician.revision == 1


def test_updates_require_a_reason(keeper, supervisor, clinic, scheme):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    count = AuditEvent.objects.count()
    for reason in ("", "   "):
        calls = [
            lambda reason=reason: update_c(keeper, clinician, reason=reason, notes="x"),
            lambda reason=reason: set_identifier(keeper, identifier, False, reason=reason),
            lambda reason=reason: set_link(keeper, link, False, reason=reason),
            lambda reason=reason: update_scheme(
                actor=supervisor, scheme_id=scheme.pk, expected_revision=1, reason=reason, name="X"
            ),
        ]
        for call in calls:
            with pytest.raises(ValidationError) as refused:
                call()
            assert "reason" in refused.value.message_dict
    assert AuditEvent.objects.count() == count
    assert Clinician.objects.get().notes == ""


@pytest.mark.parametrize("flag", ["yes", "true", 1, 0, None, "on"])
def test_flags_must_be_real_booleans(keeper, supervisor, clinic, scheme, flag):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    count = AuditEvent.objects.count()
    calls = [
        lambda: update_c(keeper, clinician, is_active=flag),
        lambda: update_c(keeper, clinician, notes="x", confirm_duplicates=flag),
        lambda: set_identifier(keeper, identifier, flag),
        lambda: set_identifier(keeper, identifier, False, confirm_duplicates=flag),
        lambda: set_link(keeper, link, flag),
        lambda: update_scheme(
            actor=supervisor,
            scheme_id=scheme.pk,
            expected_revision=1,
            reason="x",
            is_active=flag,
        ),
        lambda: give(keeper, clinician, scheme, "D-08", confirm_duplicates=flag),
        lambda: create_clinician(
            actor=keeper, client_id=clinic.pk, family_name="Refused", confirm_duplicates=flag
        ),
    ]
    for call in calls:
        with pytest.raises(ValidationError):
            call()
    assert AuditEvent.objects.count() == count
    assert Clinician.objects.count() == 1 and ClinicianIdentifier.objects.count() == 1


@pytest.mark.parametrize("flag", [False, "yes", 1, None])
def test_a_new_clinician_is_recorded_active(keeper, clinic, flag):
    with pytest.raises(ValidationError) as refused:
        create_clinician(actor=keeper, client_id=clinic.pk, family_name="Refused", is_active=flag)
    assert "is_active" in refused.value.message_dict
    assert not Clinician.objects.exists()


@pytest.mark.parametrize("bad", ["1", 1.0, True, 0, -1, None])
def test_records_are_given_as_ids_or_instances(keeper, clinic, scheme, bad):
    clinician = record_clinician(keeper, clinic)
    with pytest.raises(ValidationError):
        create_clinician(actor=keeper, client_id=bad, family_name="Refused")
    with pytest.raises(ValidationError):
        add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=bad)
    with pytest.raises(ValidationError):
        add_identifier(actor=keeper, clinician_id=clinician.pk, scheme=bad, value="D-07")
    assert Clinician.objects.count() == 1 and not ClinicianIdentifier.objects.exists()


def test_a_value_that_is_not_text_is_refused(keeper, clinic, scheme):
    clinician = record_clinician(keeper, clinic)
    for value in (None, 7, ["D-07"]):
        with pytest.raises(ValidationError):
            give(keeper, clinician, scheme, value)
    for value in ("", "   ", "--- ---"):
        with pytest.raises(ValidationError):
            give(keeper, clinician, scheme, value)
    assert not ClinicianIdentifier.objects.exists()


def test_identifiers_given_as_an_iterator_are_read_once(keeper, clinic, scheme, npn):
    pairs = iter([(scheme, "D-07"), (npn.pk, "0000000101")])
    clinician = create_clinician(
        actor=keeper, client_id=clinic.pk, family_name="Example-Hale", identifiers=pairs
    )
    assert clinician.identifiers.count() == 2


# --- Clinician details -------------------------------------------------------------------------


def test_a_clinician_needs_a_family_name_and_the_detail_its_urgent_contact_names(keeper, clinic):
    with pytest.raises(ValidationError) as refused:
        create_clinician(actor=keeper, client_id=clinic.pk, family_name="  ")
    assert "family_name" in refused.value.message_dict
    for choice, missing in (
        ("phone", "phone"),
        ("fax", "fax"),
        ("email", "email"),
        ("other", "urgent_contact_note"),
    ):
        with pytest.raises(ValidationError) as refused:
            create_clinician(
                actor=keeper, client_id=clinic.pk, family_name="Example-Hale", urgent_contact=choice
            )
        assert missing in refused.value.message_dict, choice
    with pytest.raises(ValidationError):
        create_clinician(
            actor=keeper, client_id=clinic.pk, family_name="Example-Hale", urgent_contact="smoke"
        )
    assert not Clinician.objects.exists() and not AuditEvent.objects.exists()


def test_details_are_stored_stripped(keeper, clinic):
    clinician = record_clinician(
        keeper, clinic, family_name="  Example-Hale ", given_names=" Avery ", credentials=" MD "
    )
    assert (clinician.family_name, clinician.given_names, clinician.credentials) == (
        "Example-Hale",
        "Avery",
        "MD",
    )


def test_updating_urgent_contact_checks_the_matching_detail(keeper, clinic):
    clinician = record_clinician(keeper, clinic)
    with pytest.raises(ValidationError):
        update_c(keeper, clinician, urgent_contact="email")
    update_c(keeper, clinician, urgent_contact="email", email="x@example.invalid")
    assert Clinician.objects.get().urgent_contact == "email"


# --- Schemes -----------------------------------------------------------------------------------


def test_a_scheme_code_is_fixed_and_unique_and_the_name_is_unique(supervisor, scheme):
    created = create_scheme(actor=supervisor, code="reg", name="Registration")
    assert created.code == "REG"
    for code, name in (("client", "Another"), ("NEW", "client's OWN number"), ("bad code", "X")):
        with pytest.raises(ValidationError):
            create_scheme(actor=supervisor, code=code, name=name)
    update_scheme(
        actor=supervisor,
        scheme_id=created.pk,
        expected_revision=1,
        reason="Rename",
        name="Renamed",
        code="ZZZ",
        kind="other",
    )
    created.refresh_from_db()
    assert (created.code, created.kind, created.name) == ("REG", "clinician", "Renamed")
    with pytest.raises(ValidationError):
        update_scheme(
            actor=supervisor,
            scheme_id=created.pk,
            expected_revision=2,
            reason="Clash",
            name="CLIENT'S own number",
        )


def test_a_retired_scheme_is_not_offered_for_a_new_identifier(keeper, supervisor, clinic, scheme):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    update_scheme(
        actor=supervisor,
        scheme_id=scheme.pk,
        expected_revision=1,
        reason="Retired",
        is_active=False,
    )
    with pytest.raises(ValidationError) as refused:
        give(keeper, clinician, scheme, "D-08")
    assert "scheme" in refused.value.message_dict
    with pytest.raises(ValidationError):
        record_clinician(keeper, clinic, family_name="Another", identifiers=[(scheme, "D-09")])
    with pytest.raises(ValidationError):
        give(keeper, clinician, scheme.pk + 1000, "D-08")
    # What was recorded under it stays.
    assert [i.value for i in clinician.identifiers.all()] == ["D-07"]
    assert clinician.identifiers.get().scheme == scheme


# --- Inactive clinicians, organizations and sites ----------------------------------------------


def test_an_inactive_clinician_takes_no_new_identifier_or_organization(
    keeper, clinic, hospital, scheme
):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    link = add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk)
    set_identifier(keeper, identifier, False)
    set_link(keeper, link, False)
    update_c(keeper, clinician, is_active=False)
    count = AuditEvent.objects.count()
    for call in (
        lambda: give(keeper, clinician, scheme, "D-08"),
        lambda: add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=hospital.pk),
        lambda: set_identifier(keeper, identifier, True),
        lambda: set_link(keeper, link, True),
    ):
        with pytest.raises(ValidationError) as refused:
            call()
        assert "inactive" in refused.value.messages[0]
    assert AuditEvent.objects.count() == count
    # Ending things on an inactive clinician stays possible, and so does reactivating it.
    update_c(keeper, clinician, is_active=True)
    set_identifier(keeper, identifier, True)
    set_link(keeper, link, True)


def test_organizations_and_sites_must_be_active_and_belong_together(
    keeper, clinic, hospital, scheme
):
    clinician = record_clinician(keeper, clinic)
    own_site = make_site(clinic, "OWN", "Own Site")
    other_site = make_site(hospital, "OTH", "Other Site")
    closed_site = make_site(clinic, "OLD", "Closed Site", is_active=False)
    closed_client = type(clinic).objects.create(name="Example Closed", is_active=False)
    count = AuditEvent.objects.count()
    refusals = [
        ("client", closed_client.pk, None),
        ("client", clinic.pk + 9999, None),
        ("site", clinic.pk, other_site.pk),  # a site of another organization
        ("site", clinic.pk, closed_site.pk),
        ("site", clinic.pk, own_site.pk + 9999),
    ]
    for field, client_id, site_id in refusals:
        with pytest.raises(ValidationError) as refused:
            add_affiliation(
                actor=keeper, clinician_id=clinician.pk, client_id=client_id, site_id=site_id
            )
        assert field in refused.value.message_dict, (field, client_id, site_id)
        with pytest.raises(ValidationError) as refused:
            create_clinician(
                actor=keeper,
                client_id=client_id,
                site_id=site_id,
                family_name="Refused",
            )
        assert field in refused.value.message_dict
    assert AuditEvent.objects.count() == count and Clinician.objects.count() == 1
    link = add_affiliation(
        actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=own_site.pk
    )
    assert (link.client, link.site) == (clinic, own_site)


def test_restoring_a_link_needs_an_active_organization_and_site(keeper, clinic, site):
    clinician = record_clinician(keeper, clinic)
    link = add_affiliation(
        actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=site.pk
    )
    set_link(keeper, link, False)
    site.is_active = False
    site.save()
    with pytest.raises(ValidationError) as refused:
        set_link(keeper, link, True)
    assert "site" in refused.value.message_dict
    site.is_active = True
    site.save()
    clinic.is_active = False
    clinic.save()
    with pytest.raises(ValidationError) as refused:
        set_link(keeper, link, True)
    assert "client" in refused.value.message_dict
    assert not ClinicianAffiliation.objects.get(pk=link.pk).is_active


def test_a_link_is_not_added_twice_and_an_ended_one_is_restored_instead(keeper, clinic, site):
    clinician = record_clinician(keeper, clinic)  # linked to the organization as a whole
    with pytest.raises(ValidationError) as refused:
        add_affiliation(actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk)
    assert refused.value.messages == [services.ALREADY_LINKED]
    link = add_affiliation(
        actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=site.pk
    )  # the site is another link from the whole organization
    with pytest.raises(ValidationError) as refused:
        add_affiliation(
            actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=site.pk
        )
    assert refused.value.messages == [services.ALREADY_LINKED]
    set_link(keeper, link, False)
    with pytest.raises(ValidationError) as refused:
        add_affiliation(
            actor=keeper, clinician_id=clinician.pk, client_id=clinic.pk, site_id=site.pk
        )
    assert refused.value.messages == [services.LINK_ENDED]
    set_link(keeper, link, True)
    assert clinician.affiliations.filter(is_active=True).count() == 2


# --- Duplicate identifiers ---------------------------------------------------------------------


@pytest.mark.parametrize("variant", ["D-07", "d 07", "D07", "d.07", "  d-07", "D 0 7"])
def test_another_active_clinician_holding_the_same_key_is_a_duplicate(
    keeper, clinic, scheme, variant
):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    notice = duplicate_of(lambda: give(keeper, other, scheme, variant))
    assert notice.holders == {(scheme.pk, variant.strip()): [holder]}
    assert read_confirmation(notice.confirmation)["clinician"] == [other.pk, other.revision]
    assert not other.identifiers.exists()
    # Recording a new clinician with it asks as well.
    notice = duplicate_of(
        lambda: record_clinician(keeper, clinic, "Example-New", identifiers=[(scheme, variant)])
    )
    assert read_confirmation(notice.confirmation)["clinician"] == "new"
    assert Clinician.objects.count() == 2


def test_a_confirmed_duplicate_saves_and_records_who_holds_it(keeper, clinic, scheme):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    notice = duplicate_of(lambda: give(keeper, other, scheme, "d 07"))
    saved = give(
        keeper, other, scheme, "d 07", confirm_duplicates=True, confirmation=notice.confirmation
    )
    assert saved.value == "d 07" and saved.value_key == "d07"
    event = events("clinician_identifier.added")[-1]
    assert event.after["confirmed_duplicate_of"] == [holder.pk]
    assert "d 07" not in payload_text(event)
    # A save that was no duplicate records no such list.
    plain = give(keeper, other, scheme, "Z-1")
    assert "confirmed_duplicate_of" not in events("clinician_identifier.added")[-1].after
    assert plain.pk


def test_a_new_clinician_with_a_confirmed_duplicate_saves_and_records_it(keeper, clinic, scheme):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    notice = duplicate_of(
        lambda: record_clinician(keeper, clinic, "Example-New", identifiers=[(scheme, "D-07")])
    )
    saved = record_clinician(
        keeper,
        clinic,
        "Example-New",
        identifiers=[(scheme, "D-07")],
        confirm_duplicates=True,
        confirmation=notice.confirmation,
    )
    assert saved.identifiers.count() == 1
    event = events("clinician_identifier.added")[-1]
    assert event.after["confirmed_duplicate_of"] == [holder.pk]


def test_confirming_needs_the_confirm_flag_as_well_as_the_token(keeper, clinic, scheme):
    record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    notice = duplicate_of(lambda: give(keeper, other, scheme, "D-07"))
    duplicate_of(
        lambda: give(
            keeper,
            other,
            scheme,
            "D-07",
            confirm_duplicates=False,
            confirmation=notice.confirmation,
        )
    )
    duplicate_of(lambda: give(keeper, other, scheme, "D-07", confirm_duplicates=True))
    assert not other.identifiers.exists()


def test_a_confirmation_that_is_not_the_one_issued_is_refused_and_a_fresh_one_issued(
    make_user, keeper, clinic, scheme
):
    record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    third = record_clinician(keeper, clinic, "Example-Third")
    notice = duplicate_of(lambda: give(keeper, other, scheme, "D-07"))
    token = notice.confirmation
    colleague = make_user("colleague", "supervisor")
    forged = token[:-3] + ("AAA" if not token.endswith("AAA") else "BBB")
    refused = {
        "another actor": lambda: give(
            colleague, other, scheme, "D-07", confirm_duplicates=True, confirmation=token
        ),
        "another clinician": lambda: give(
            keeper, third, scheme, "D-07", confirm_duplicates=True, confirmation=token
        ),
        "altered": lambda: give(
            keeper, other, scheme, "D-07", confirm_duplicates=True, confirmation=forged
        ),
        "empty": lambda: give(
            keeper, other, scheme, "D-07", confirm_duplicates=True, confirmation=""
        ),
    }
    for why, call in refused.items():
        fresh = duplicate_of(call)
        assert fresh.confirmation and read_confirmation(fresh.confirmation), why
    assert not other.identifiers.exists() and not third.identifiers.exists()
    # The fresh token issued to the colleague works for the colleague.
    fresh = duplicate_of(
        lambda: give(colleague, other, scheme, "D-07", confirm_duplicates=True, confirmation=token)
    )
    saved = give(
        colleague,
        other,
        scheme,
        "D-07",
        confirm_duplicates=True,
        confirmation=fresh.confirmation,
    )
    assert saved.created_by == colleague


def test_a_token_that_is_not_a_string_or_not_ours_reads_as_nothing(keeper, scheme, clinic):
    from django.core import signing

    assert read_confirmation(None) is None and read_confirmation(7) is None
    assert read_confirmation("") is None and read_confirmation("nonsense") is None
    other_salt = signing.dumps({"actor": 1}, salt="some.other.purpose")
    assert read_confirmation(other_salt) is None


def test_a_token_issued_before_a_third_holder_appeared_is_refused(keeper, clinic, scheme):
    first = record_clinician(keeper, clinic, "Example-First", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    second = record_clinician(keeper, clinic, "Example-Second")
    old = duplicate_of(lambda: give(keeper, other, scheme, "D-07")).confirmation
    confirmed(lambda **c: give(keeper, second, scheme, "D-07", **c))  # a third holder
    fresh = duplicate_of(
        lambda: give(keeper, other, scheme, "D-07", confirm_duplicates=True, confirmation=old)
    )
    assert fresh.holders == {(scheme.pk, "D-07"): [first, second]}
    saved = give(
        keeper, other, scheme, "D-07", confirm_duplicates=True, confirmation=fresh.confirmation
    )
    assert saved.pk
    assert events("clinician_identifier.added")[-1].after["confirmed_duplicate_of"] == sorted(
        [first.pk, second.pk]
    )


def test_a_token_issued_before_a_holder_was_deactivated_is_refused(keeper, clinic, scheme):
    first = record_clinician(keeper, clinic, "Example-First", identifiers=[(scheme, "D-07")])
    second = record_clinician(keeper, clinic, "Example-Second")
    confirmed(lambda **c: give(keeper, second, scheme, "D-07", **c))
    other = record_clinician(keeper, clinic, "Example-Other")
    old = duplicate_of(lambda: give(keeper, other, scheme, "D-07")).confirmation
    update_c(keeper, first, is_active=False)
    fresh = duplicate_of(
        lambda: give(keeper, other, scheme, "D-07", confirm_duplicates=True, confirmation=old)
    )
    assert fresh.holders == {(scheme.pk, "D-07"): [second]}
    assert fresh.confirmation != old
    assert not other.identifiers.exists()


def test_a_token_stays_good_for_the_notice_it_was_issued_with(keeper, clinic, scheme):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    first = duplicate_of(lambda: give(keeper, other, scheme, "D-07"))
    again = duplicate_of(lambda: give(keeper, other, scheme, "D-07"))
    assert read_confirmation(first.confirmation) == read_confirmation(again.confirmation)
    assert read_confirmation(first.confirmation) == {
        "actor": keeper.pk,
        "clinician": [other.pk, other.revision],
        "identifiers": [[scheme.pk, "d07", [[holder.pk, holder.revision]]]],
    }


def test_the_same_value_under_another_scheme_is_not_a_duplicate(keeper, clinic, scheme, npn):
    record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    other = record_clinician(keeper, clinic, "Example-Other")
    saved = give(keeper, other, npn, "D-07")
    assert (
        saved.pk and "confirmed_duplicate_of" not in events("clinician_identifier.added")[-1].after
    )


def test_an_inactive_holder_is_not_a_duplicate(keeper, clinic, scheme):
    by_identifier = record_clinician(keeper, clinic, "Example-A", identifiers=[(scheme, "A-1")])
    by_clinician = record_clinician(keeper, clinic, "Example-B", identifiers=[(scheme, "B-1")])
    set_identifier(keeper, by_identifier.identifiers.get(), False)
    update_c(keeper, by_clinician, is_active=False)
    other = record_clinician(keeper, clinic, "Example-Other")
    give(keeper, other, scheme, "a 1")
    give(keeper, other, scheme, "b 1")
    for event in events("clinician_identifier.added")[-2:]:
        assert "confirmed_duplicate_of" not in event.after


def test_one_active_clinician_does_not_duplicate_itself(keeper, clinic, scheme):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    with pytest.raises(ValidationError) as refused:
        give(keeper, clinician, scheme, "d 07")
    assert not isinstance(refused.value, DuplicateIdentifier)
    with pytest.raises(ValidationError):
        record_clinician(
            keeper, clinic, "Example-Twice", identifiers=[(scheme, "D-1"), (scheme, "d 1")]
        )
    # Once deactivated, the same value may be written again.
    set_identifier(keeper, clinician.identifiers.get(), False)
    assert give(keeper, clinician, scheme, "D-07").is_active


def test_reactivating_a_clinician_checks_its_identifiers_for_duplicates(keeper, clinic, scheme):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    update_c(keeper, holder, is_active=False)
    other = record_clinician(keeper, clinic, "Example-Other", identifiers=[(scheme, "D-07")])
    notice = duplicate_of(lambda: update_c(keeper, holder, is_active=True))
    assert notice.holders == {(scheme.pk, "D-07"): [other]}
    assert not Clinician.objects.get(pk=holder.pk).is_active
    update_c(
        keeper,
        holder,
        is_active=True,
        confirm_duplicates=True,
        confirmation=notice.confirmation,
    )
    assert Clinician.objects.get(pk=holder.pk).is_active
    assert events("clinician.updated")[-1].after["confirmed_duplicate_of"] == [other.pk]


def test_reactivating_an_identifier_checks_for_duplicates(keeper, clinic, scheme):
    holder = record_clinician(keeper, clinic, "Example-Holder", identifiers=[(scheme, "D-07")])
    identifier = holder.identifiers.get()
    set_identifier(keeper, identifier, False)
    other = record_clinician(keeper, clinic, "Example-Other", identifiers=[(scheme, "D 07")])
    notice = duplicate_of(lambda: set_identifier(keeper, identifier, True))
    assert notice.holders == {(scheme.pk, "D-07"): [other]}
    assert not ClinicianIdentifier.objects.get(pk=identifier.pk).is_active
    saved = set_identifier(
        keeper, identifier, True, confirm_duplicates=True, confirmation=notice.confirmation
    )
    assert saved.is_active
    assert events("clinician_identifier.updated")[-1].after["confirmed_duplicate_of"] == [other.pk]


def test_an_identifier_under_a_retired_scheme_is_not_reactivated(keeper, clinic, scheme):
    """A retired scheme takes no new active identifier, added or reactivated: the person is told
    the scheme must be reactivated first, and nothing changes."""
    from clients.clinicians import SCHEME_RETIRED

    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "D-07")])
    identifier = clinician.identifiers.get()
    set_identifier(keeper, identifier, False)
    IdentifierScheme.objects.filter(pk=scheme.pk).update(is_active=False)
    with pytest.raises(ValidationError) as refused:
        set_identifier(keeper, identifier, True)
    assert refused.value.message_dict == {"scheme": [SCHEME_RETIRED]}
    assert not ClinicianIdentifier.objects.get(pk=identifier.pk).is_active
    IdentifierScheme.objects.filter(pk=scheme.pk).update(is_active=True)
    assert set_identifier(keeper, identifier, True).is_active


def test_deactivating_never_asks_for_confirmation(keeper, clinic, scheme):
    first = record_clinician(keeper, clinic, "Example-First", identifiers=[(scheme, "D-07")])
    second = record_clinician(keeper, clinic, "Example-Second")
    confirmed(lambda **c: give(keeper, second, scheme, "D-07", **c))
    set_identifier(keeper, first.identifiers.get(), False)
    update_c(keeper, second, is_active=False)


# --- Search ------------------------------------------------------------------------------------


@pytest.fixture
def directory(keeper, clinic, scheme):
    hale = record_clinician(
        keeper, clinic, "Example-Hale", given_names="Avery", identifiers=[(scheme, "D-07")]
    )
    moreno = record_clinician(
        keeper, clinic, "Example-Moreno", given_names="Jordan Quinn", identifiers=[(scheme, "D-12")]
    )
    return hale, moreno


def found(text):
    return list(search_clinicians(Clinician.objects.order_by("pk"), text))


def test_search_matches_every_word_of_the_name_in_any_order_ignoring_case(directory):
    hale, moreno = directory
    assert found("hale avery") == [hale]
    assert found("AVERY example-hale") == [hale]
    assert found("quinn JORDAN") == [moreno]
    assert found("jor mor") == [moreno]
    assert found("example") == [hale, moreno]
    assert found("hale jordan") == []
    assert found("nobody") == []
    assert found("") == found("   ") == [hale, moreno]
    assert found(None) == [hale, moreno]


def test_search_finds_an_identifier_by_its_exact_value_only(directory):
    hale, moreno = directory
    assert found("D-07") == [hale]
    assert found("d 07") == [hale] and found("D07") == [hale] and found(" d.07 ") == [hale]
    assert found("D-12") == [moreno]
    # A prefix, or part, of an identifier finds nothing.
    assert found("D-0") == [] and found("D-1") == [] and found("07") == [] and found("D-071") == []


def test_search_finds_inactive_identifiers_and_each_clinician_once(
    keeper, clinic, scheme, npn, directory
):
    hale, _ = directory
    set_identifier(keeper, hale.identifiers.get(), False)
    assert found("D-07") == [hale]
    give(keeper, hale, npn, "d07")  # a second identifier with the same key
    assert found("D-07") == [hale]
    # A name word that is also an identifier's key does not duplicate the row.
    record_clinician(keeper, clinic, "D07")
    assert len(found("D07")) == 2


def test_search_names_and_identifier_are_alternatives(keeper, clinic, scheme):
    both = record_clinician(keeper, clinic, "Smith", identifiers=[(scheme, "Smith")])
    assert found("smith") == [both]


def test_the_audit_payload_is_valid_json_without_the_search_values(keeper, clinic):
    clinician = record_clinician(keeper, clinic, **PERSONAL)
    event = events("clinician.created")[0]
    assert json.loads(json.dumps(event.after))["family_name"] == PERSONAL_VALUE
    assert clinician.family_name == "Zzfamily"


def test_directory_writes_accept_typed_records_and_reject_ambiguous_inputs(
    keeper, supervisor, clinic, hospital, scheme
):
    clinician = record_clinician(keeper, clinic, identifiers=[(scheme, "Old")])
    identifier = clinician.identifiers.get()
    link = clinician.affiliations.get()
    updates = [
        (update_clinician, "clinician_id", clinician, dict(actor=keeper, notes="Updated")),
        (update_identifier, "identifier_id", identifier, dict(actor=keeper, is_active=False)),
        (update_affiliation, "affiliation_id", link, dict(actor=keeper, is_active=False)),
        (update_scheme, "scheme_id", scheme, dict(actor=supervisor, name="Updated")),
    ]
    before = AuditEvent.objects.count()
    for update, field, record, kwargs in updates:
        kwargs["reason"] = "Corrected"
        for revision in (True, False, "1", 1.0, 0, -1, None):
            with pytest.raises(ValidationError, match="revision"):
                update(**{field: record}, **kwargs, expected_revision=revision)
        for bad in (str(record.pk), True, 0, -1, None, float(record.pk), clinic, type(record)()):
            with pytest.raises(ValidationError, match=services.NOT_A_RECORD):
                update(**{field: bad}, **kwargs, expected_revision=1)
        record.refresh_from_db()
        assert record.revision == 1
    for add, kwargs in [
        (add_identifier, {"scheme": scheme, "value": "New"}),
        (add_affiliation, {"client_id": hospital}),
    ]:
        for bad in (str(clinician.pk), True, 0, None, clinic, Clinician()):
            with pytest.raises(ValidationError, match=services.NOT_A_RECORD):
                add(actor=keeper, clinician_id=bad, **kwargs)
    assert AuditEvent.objects.count() == before

    for update, field, record, kwargs in updates:
        saved = update(**{field: record}, **kwargs, expected_revision=1)
        assert saved.pk == record.pk and saved.revision == 2
    assert add_identifier(actor=keeper, clinician_id=clinician, scheme=scheme, value="New").pk
    assert add_affiliation(actor=keeper, clinician_id=clinician, client_id=hospital).pk
