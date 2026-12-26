"""The patient-information safeguards of the frame (docs/safeguards.md), exercised without a patient
record: who may view patient information (core.patient_information.may_view), Confirm it is you
before the first reveal in a session (core.reveal_confirmation, its page and its answer to a
reveal), the record of each reveal (core.access), answers never stored by the browser, and the rule
that keeps patient-marked fields out of audit details, kept typing and notices.

The reveal below is a probe that stands in for the first record that holds patient information:
it decides in one transaction, holding the acting account, the permission and the confirmation
before it reads anything, and records the read with the answer. The probe reveals a client
organization's name in place of a patient's details."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import include, path, reverse
from django.views.decorators.cache import never_cache

from accounts.acting import hold_actor
from accounts.kept import keepable
from accounts.models import User
from accounts.roles import CAPABILITIES, PATIENT_CAPABILITY, has_capability
from clients.forms import ContactForm
from clients.models import Client, ClientContact
from clients.services import add_contact
from core import access, reveal_confirmation, reveal_confirmation_views
from core.audit import record_event, snapshot
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from core.patient_information import PATIENT_VALUE, field_names, marked, may_view
from jobs import outbox

PASSWORD = "probe-password-5521!"
CONFIRM = "/account/confirm-reveal/"


@never_cache
def probe_reveal(request, pk):
    with transaction.atomic():
        actor = hold_actor(request.user)
        if actor is None or not may_view(actor):
            raise PermissionDenied
        if not reveal_confirmation.may_reveal(request):
            return reveal_confirmation_views.ask(request)
        record = get_object_or_404(Client, pk=pk)
        access.note(request, access.AccessKind.RECORD, target=record)
        return HttpResponse(record.name)


urlpatterns = [
    path("probe/reveal/<int:pk>/", probe_reveal, name="probe-reveal"),
    path("", include("config.urls")),
]


@pytest.fixture(autouse=True)
def probe_urls(settings):
    settings.ROOT_URLCONF = __name__


@pytest.fixture
def make_user(db):
    def make(name, *roles, client=None, password=PASSWORD, grant=False):
        user = User.objects.create_user(name, f"{name}@example.invalid", password, client=client)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        if grant:
            user.user_permissions.add(capability())
        return user

    return make


def capability():
    return Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")


@pytest.fixture
def record(db):
    return Client.objects.create(name="Example Probe Practice", account_number="EXPROBE")


@pytest.fixture
def pathologist(make_user):
    return make_user("probe_pathologist", "pathologist", grant=True)


def sign_in(client, user):
    response = client.post(reverse("account_login"), {"login": user.username, "password": PASSWORD})
    assert response.status_code == 302, response.content[:500]


def reveal(client, record, **headers):
    return client.get(reverse("probe-reveal", args=[record.pk]), headers=headers)


def ask_on():
    return RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)


# Who may view patient information


def test_the_capability_is_declared_and_no_role_implies_it(make_user):
    # The release's explicit capabilities.
    assert CAPABILITIES == {
        PATIENT_CAPABILITY: "Can view patient information",
        "use_emergency_access": "Can use emergency access",
        "sign_out_cases": "Can sign out cases",
        "review_access_records": "Can review access records",
        "supervise_cytology": "Can supervise cytology",
        "rescreen_gynecologic_cytology": "Can rescreen gynecologic cytology",
        "authorize_disposal": "Can authorize disposal",
        "record_clinical_results": "Can record clinical results",
        "review_clinical_results": "Can review clinical results",
    }
    assert capability().name == "Can view patient information"
    for role in ("admin", "supervisor", "pathologist", "histotechnologist", "client_services"):
        assert not may_view(make_user(f"no_grant_{role}", role))


@pytest.mark.django_db
def test_may_view_needs_a_role_and_the_grant(make_user, record):
    assert may_view(make_user("granted", "pathologists_assistant", grant=True))
    group = Group.objects.create(name="patient-viewers")
    group.permissions.add(capability())
    through_group = make_user("through_group", "cytotechnologist")
    through_group.groups.add(group)
    assert may_view(through_group)
    # A grant without a laboratory role, a superuser, a portal account or an inactive account:
    # nothing.
    assert not may_view(make_user("grant_only", grant=True))
    superuser = User.objects.create_superuser("probe_super", "s@example.invalid", PASSWORD)
    assert not may_view(superuser)
    portal = make_user("probe_portal", "pathologist", client=record, grant=True)
    assert not has_capability(portal, PATIENT_CAPABILITY) and not may_view(portal)
    gone = make_user("probe_gone", "pathologist", grant=True)
    gone.is_active = False
    assert not may_view(gone)


# The reveal and Confirm it is you


def test_off_reveals_without_asking_and_records_the_read(client, pathologist, record):
    sign_in(client, pathologist)
    response = reveal(client, record)
    assert response.status_code == 200 and response.content == record.name.encode()
    # Never stored by the browser (accounts.sessions.NoStoreMiddleware, and the view).
    assert "no-store" in response["Cache-Control"]
    row = AccessRecord.objects.get()
    assert (row.account, row.kind, row.object_type, row.object_id) == (
        pathologist,
        "record",
        "clients.client",
        str(record.pk),
    )


def test_without_the_permission_nothing_is_revealed(client, make_user, record):
    sign_in(client, make_user("probe_histotech", "histotechnologist"))
    assert reveal(client, record).status_code == 403
    assert not AccessRecord.objects.exists()


@pytest.mark.confirmation
def test_on_asks_first_and_reads_nothing(client, pathologist, record):
    ask_on()
    sign_in(client, pathologist)
    page = reverse("clients:client-detail", args=[record.pk])
    response = reveal(client, record, HX_Request="true", HX_Current_URL=f"http://testserver{page}")
    assert response.status_code == 204
    assert response["HX-Redirect"] == f"{CONFIRM}?next={page.replace('/', '%2F')}"
    assert "no-store" in response["Cache-Control"]
    response = reveal(client, record)
    assert response.status_code == 302 and response["Location"].startswith(CONFIRM)
    assert not AccessRecord.objects.exists()


@pytest.mark.confirmation
def test_another_site_is_not_where_the_confirmation_returns(client, pathologist, record):
    ask_on()
    sign_in(client, pathologist)
    response = reveal(client, record, HX_Request="true", HX_Current_URL="https://elsewhere.test/")
    assert response["HX-Redirect"] == CONFIRM
    response = client.get(CONFIRM, {"next": "https://elsewhere.test/"})
    assert response.status_code == 200
    assert 'value="https://elsewhere.test/"' not in response.content.decode()


@pytest.mark.confirmation
def test_the_password_confirms_for_the_session(client, pathologist, record):
    ask_on()
    sign_in(client, pathologist)
    back = reverse("clients:client-detail", args=[record.pk])
    page = client.get(CONFIRM, {"next": back})
    assert page.status_code == 200 and 'name="confirm_password"' in page.content.decode()
    refused = client.post(CONFIRM, {"next": back, "confirm_password": "wrong-password-0000"})
    assert refused.status_code == 200 and reveal_confirmation.SESSION_KEY not in client.session
    confirmed = client.post(CONFIRM, {"next": back, "confirm_password": PASSWORD})
    assert confirmed.status_code == 302 and confirmed["Location"] == back
    assert reveal(client, record).status_code == 200
    assert reveal(client, record).status_code == 200  # not asked again in this session
    assert AccessRecord.objects.count() == 2


@pytest.mark.confirmation
def test_signing_in_again_asks_again(client, pathologist, record):
    ask_on()
    sign_in(client, pathologist)
    client.post(CONFIRM, {"next": "/", "confirm_password": PASSWORD})
    assert reveal(client, record).status_code == 200
    client.post(reverse("account_logout"))
    sign_in(client, pathologist)
    assert reveal(client, record).status_code == 302


@pytest.mark.confirmation
def test_a_mark_of_another_account_does_not_count(client, pathologist, make_user, record):
    ask_on()
    other = make_user("probe_other", "pathologist", grant=True)
    sign_in(client, pathologist)
    session = client.session
    session[reveal_confirmation.SESSION_KEY] = [other.pk, "not-this-sign-in"]
    session.save()
    assert reveal(client, record).status_code == 302


@pytest.mark.confirmation
def test_turning_the_rule_off_reveals_again(client, pathologist, record):
    rule = ask_on()
    sign_in(client, pathologist)
    assert reveal(client, record).status_code == 302
    rule.first_reveal = False
    rule.save()
    assert reveal(client, record).status_code == 200


@pytest.mark.confirmation
def test_only_staff_open_the_confirmation_page(client, make_user, record):
    ask_on()
    portal = make_user("probe_portal_page", client=record)
    sign_in(client, portal)
    assert client.get(CONFIRM).status_code == 403
    client.post(reverse("account_logout"))
    assert client.get(CONFIRM).status_code == 302  # to sign in


@pytest.mark.confirmation
def test_without_a_rule_the_confirmation_page_goes_straight_back(client, pathologist):
    sign_in(client, pathologist)
    response = client.get(CONFIRM, {"next": "/clients/"})
    assert response.status_code == 302 and response["Location"] == "/clients/"


@pytest.mark.django_db(transaction=True)
def test_may_reveal_is_decided_inside_a_transaction(rf, pathologist):
    request = rf.get("/")
    request.user = pathologist
    with pytest.raises(RuntimeError):
        reveal_confirmation.may_reveal(request)


# Patient-marked fields: audit details, kept typing, notices


@pytest.fixture
def supervisor(make_user):
    return make_user("probe_supervisor", "supervisor")


def test_audit_details_say_a_marked_field_changed_never_what_it_held(supervisor, record):
    with marked(ClientContact, "name", "phone"):
        assert {"name", "phone"} <= field_names()
        contact = add_contact(
            actor=supervisor,
            client_id=record.pk,
            name="Synthetic Patient Name",
            role="Probe",
            email="probe@example.invalid",
            phone="555-0199",
            responsibilities=[],
            sites=[],
        )
        event = AuditEvent.objects.filter(object_type="clients.clientcontact").latest("occurred_at")
        assert event.after["name"] == PATIENT_VALUE and event.after["phone"] == PATIENT_VALUE
        assert event.after["email"] == "probe@example.invalid"
        assert "Synthetic Patient Name" not in str(event.after)
        assert snapshot(contact)["name"] == PATIENT_VALUE
        with transaction.atomic():
            direct = record_event(
                actor=supervisor,
                action="probe.changed",
                obj=contact,
                before={"name": "Synthetic Old Name", "role": "Probe"},
                after={"name": "Synthetic New Name", "role": "Probe"},
            )
        assert direct.before == {"name": PATIENT_VALUE, "role": "Probe"}
        assert direct.after == {"name": PATIENT_VALUE, "role": "Probe"}
    # Unmarked again once the block ends.
    assert "name" not in field_names() and snapshot(contact)["name"] == "Synthetic Patient Name"


def test_kept_typing_never_keeps_a_marked_field(record):
    names, *_ = keepable(ContactForm(client=record))
    assert "name" in names and "email" in names
    with marked(ClientContact, "name"):
        names, *_ = keepable(ContactForm(client=record))
    assert "name" not in names and "email" in names

    class Listed(ContactForm):
        patient_information_fields = ("email",)

    names, *_ = keepable(Listed(client=record))
    assert "email" not in names and "name" in names


def test_a_notice_never_carries_a_marked_field(supervisor):
    with marked("cases.patient", "birth_date"), transaction.atomic():
        with pytest.raises(ValueError, match="never carries patient information"):
            outbox.record(
                recipient=supervisor,
                topic="probe",
                object_id=1,
                reference="EX-0001",
                events=["changed"],
                data={"birth_date": "2000-01-01"},
            )
        notice = outbox.record(
            recipient=supervisor,
            topic="probe",
            object_id=1,
            reference="EX-0001",
            events=["changed"],
            data={"status": "ready"},
        )
    assert notice.reference == "EX-0001"
