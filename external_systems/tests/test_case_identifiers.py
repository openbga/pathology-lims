"""The identifiers other systems gave a case: who records them, exactly as written, what is refused
and audited, what the pages show, and what the database refuses whatever writes it."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.urls import resolve, reverse

from accounts.kept import keepable
from cases.models import Case
from cases.tests.issued import cancel_case
from clients.models import IdentifierScheme
from core.models import AccessRecord, AuditEvent
from external_systems import services
from external_systems.forms import IdentifierForm
from external_systems.models import ALREADY_RECORDED, CaseIdentifier, ExternalSystem

from .conftest import ORDER
from .test_pages import body, url
from .test_services import refused

pytestmark = pytest.mark.django_db


def remove(actor, identifier, reason="Another case's order", **changes):
    values = {"case_id": identifier.case_id, "identifier_id": identifier.pk, **changes}
    return services.remove_identifier(actor=actor, reason=reason, **values)


def test_an_identifier_is_kept_as_written_and_removed_with_a_reason(identify, accessioner, case):
    identifier = identify(value=f"  {ORDER} ")
    assert (identifier.value, identifier.added_by) == (ORDER, accessioner)
    assert refused(identify) == ALREADY_RECORDED
    identify(value=ORDER.upper())  # written otherwise, it is another identifier
    assert "reason is required" in refused(remove, accessioner, identifier, reason=" ")
    remove(accessioner, identifier)
    assert refused(remove, accessioner, identifier) == services.IDENTIFIER_REMOVED
    identify()
    events = AuditEvent.objects.filter(object_type="external_systems.caseidentifier")
    added = events.filter(action="case_identifier.added").order_by("occurred_at")[0]
    removed = events.get(action="case_identifier.removed")
    assert (added.after["case"], added.after["scheme_name"]) == (case.pk, "Order number")
    assert (removed.reason, removed.actor) == ("Another case's order", accessioner)
    # The identifier stays on its record and out of the change history.
    for event in events:
        assert "0042" not in f"{event.before}{event.after}"


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing"])
def test_other_roles_change_nothing(client, make_user, identify, case, role):
    identifier = identify()
    actor = make_user("other", role)
    with pytest.raises(PermissionDenied):
        identify(actor=actor, value="Another")
    with pytest.raises(PermissionDenied):
        remove(actor, identifier)
    client.force_login(actor)
    page = body(client, url("identifiers", case.pk))
    assert ORDER in page and "Add identifier" not in page
    assert url("identifier-remove", case.pk, identifier.pk) not in page
    for address in (
        url("identifier-add", case.pk),
        url("identifier-remove", case.pk, identifier.pk),
    ):
        assert client.get(address).status_code == 403
        assert client.post(address, {}).status_code == 403


def test_what_an_identifier_refuses(identify, accessioner, case, another_case, order_scheme):
    patient = IdentifierScheme.objects.create(kind="patient", code="NUM", name="Record number")
    for scheme_id in (patient.pk, 999):
        assert refused(identify, scheme_id=scheme_id) == services.SCHEME_NOT_OFFERED
    assert refused(identify, system_id=999) == services.SYSTEM_MISSING
    assert refused(identify, case_id=999) == services.CASE_MISSING
    assert "letter or digit" in refused(identify, value=" -/ ")
    assert "100 characters" in refused(identify, value="1" * 101)
    for hidden in ("4\u200b2", "4\n2", "4\u20282"):
        assert refused(identify, value=hidden) == services.INVISIBLE
    identifier = identify()
    assert (
        refused(remove, accessioner, identifier, case_id=another_case.pk)
        == services.IDENTIFIER_MISSING
    )
    IdentifierScheme.objects.filter(pk=order_scheme.pk).update(is_active=False)
    assert refused(identify, value="New") == services.SCHEME_NOT_OFFERED


def test_a_retired_system_gives_no_new_identifier_and_keeps_the_old(
    client, accessioner, identify, change, case
):
    identify()
    change(is_active=False)
    assert refused(identify, value="New") == services.SYSTEM_INACTIVE
    client.force_login(accessioner)
    page = body(client, url("identifiers", case.pk))
    assert ORDER in page and "(retired)" in page
    assert "An administrator needs to add the other system" in page


def test_a_cancelled_case_takes_no_change(client, accessioner, identify, case):
    identifier = identify()
    cancel_case(actor=accessioner, case_id=case.pk, reason="Accessioned twice")
    assert refused(identify, value="New") == services.CASE_MISSING
    assert refused(remove, accessioner, identifier) == services.CASE_MISSING
    client.force_login(accessioner)
    assert client.get(url("identifiers", case.pk)).status_code == 404
    assert client.get(url("identifier-add", case.pk)).status_code == 404


def test_an_accessioner_adds_and_removes_one_on_the_pages(
    client, accessioner, case, another_case, system, order_scheme
):
    client.force_login(accessioner)
    assert f'href="{url("identifiers", case.pk)}"' in body(
        client, reverse("cases:detail", args=[case.pk])
    )
    add = url("identifier-add", case.pk)
    # The only system and the only scheme are chosen already.
    assert client.get(add).context["form"].initial == {
        "system": system.pk,
        "scheme": order_scheme.pk,
    }
    data = {"system": system.pk, "scheme": order_scheme.pk, "value": "4\u200b2"}
    failed = client.post(add, data)
    assert services.INVISIBLE in failed.context["form"].errors["value"]
    assert failed.context["form"]["value"].value() == "4\u200b2"
    before = AccessRecord.objects.count()
    saved = client.post(add, {**data, "value": ORDER})
    assert saved["Location"] == url("identifiers", case.pk)
    page = body(client, saved["Location"])
    assert ORDER in page and "Order number from Slide images added" in page
    assert AccessRecord.objects.count() == before + 1
    identifier = CaseIdentifier.objects.get()
    assert client.get(url("identifier-remove", another_case.pk, identifier.pk)).status_code == 404
    gone = url("identifier-remove", case.pk, identifier.pk)
    assert ORDER in body(client, gone)
    client.post(gone, {"reason": "Typed on the wrong case"})
    page = body(client, url("identifiers", case.pk))
    assert ORDER not in page and "Typed on the wrong case" in page
    # A colleague who still has the form open is told, and changes nothing.
    late = client.post(gone, {"reason": "Late"}, follow=True)
    assert services.IDENTIFIER_REMOVED in late.content.decode()
    identifier.refresh_from_db()
    assert identifier.removal_reason == "Typed on the wrong case"


def test_the_page_says_when_no_case_scheme_is_set_up(client, accessioner, case, system):
    IdentifierScheme.objects.create(kind="patient", code="NUM", name="Record number")
    client.force_login(accessioner)
    page = body(client, url("identifiers", case.pk))
    assert "A laboratory supervisor needs to add an identifier scheme" in page
    assert url("identifier-add", case.pk) not in page


def test_a_portal_account_opens_nothing(client, make_user, clinic, identify, case):
    identifier = identify()
    client.force_login(make_user("portal", client=clinic))
    for name, args in (
        ("identifiers", []),
        ("identifier-add", []),
        ("identifier-remove", [identifier.pk]),
    ):
        assert client.get(url(name, case.pk, *args)).status_code == 403


def test_the_typed_identifier_is_never_kept_or_reported():
    assert keepable(IdentifierForm())[0] == ["system", "scheme"]
    for name, args in (
        ("identifiers", [1]),
        ("identifier-add", [1]),
        ("identifier-remove", [1, 2]),
    ):
        assert resolve(url(name, *args)).func.handles_patient_information


def test_a_supervisor_adds_a_scheme_for_cases(client, make_user):
    client.force_login(make_user("keeper", "supervisor"))
    data = {"name": "Encounter number", "code": "enc", "kind": "case"}
    assert client.post(reverse("clinicians:scheme-create"), data).status_code == 302
    assert list(IdentifierForm().fields["scheme"].queryset) == [
        IdentifierScheme.objects.get(code="ENC")
    ]
    listing = client.get(reverse("clinicians:scheme-list"), {"kind": "case"})
    assert [scheme.code for scheme in listing.context["page_obj"]] == ["ENC"]


def test_the_pages_queries_do_not_grow_with_the_identifiers(
    client, accessioner, case, identify, django_assert_max_num_queries
):
    from django.test.utils import CaptureQueriesContext

    identify()
    client.force_login(accessioner)
    client.get(url("identifiers", case.pk))
    with CaptureQueriesContext(connection) as one:
        client.get(url("identifiers", case.pk))
    for number in range(4):
        identify(value=f"N{number}")
    with django_assert_max_num_queries(len(one)):
        client.get(url("identifiers", case.pk))


def test_the_database_keeps_every_identifier(identify, accessioner, case, system):
    identifier = identify()
    rows = CaseIdentifier.objects.filter(pk=identifier.pk)
    patient = IdentifierScheme.objects.create(kind="patient", code="NUM", name="Record number")
    new = {"case": case, "system": system, "scheme": identifier.scheme, "added_by": accessioner}
    for attempt in (
        rows.delete,
        lambda: rows.update(value="Other"),
        lambda: rows.update(removed_at=identifier.added_at),
        # A removal changes nothing else.
        lambda: rows.update(
            removed_at=identifier.added_at,
            removed_by=accessioner,
            removal_reason="Wrong",
            value="Other",
        ),
        lambda: CaseIdentifier.objects.create(**new, value=ORDER),
        lambda: CaseIdentifier.objects.create(**new, value=" 7"),
        lambda: CaseIdentifier.objects.create(**new, value=""),
        lambda: CaseIdentifier.objects.create(**{**new, "scheme": patient}, value="7"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            attempt()
    remove(accessioner, identifier)
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(removed_at=None, removed_by=None, removal_reason="")


@pytest.mark.django_db(transaction=True)
def test_two_people_adding_or_removing_one_identifier_write_it_once(identify, accessioner):
    def both(call):
        ready = Barrier(2)

        def send(_number):
            try:
                ready.wait(10)
                call()
                return "saved"
            except ValidationError as exc:
                return exc.messages[0]
            finally:
                connection.close()

        with ThreadPoolExecutor(2) as pool:
            return sorted(pool.map(send, range(2)))

    assert both(identify) == sorted([ALREADY_RECORDED, "saved"])
    identifier = CaseIdentifier.objects.get()
    assert both(lambda: remove(accessioner, identifier)) == sorted(
        [services.IDENTIFIER_REMOVED, "saved"]
    )
    assert AuditEvent.objects.filter(action="case_identifier.removed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_cancellation_or_retirement_waits_for_an_identifier_being_added(
    identify, case, system, order_scheme
):
    def free(row):
        """Whether another connection can take the row to change it now."""
        try:
            with transaction.atomic():
                type(row).objects.select_for_update(nowait=True).get(pk=row.pk)
            return True
        except OperationalError:
            return False
        finally:
            connection.close()

    held = [Case.objects.get(pk=case.pk), ExternalSystem.objects.get(), order_scheme]
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            identify()
            assert list(pool.map(free, held)) == [False, False, False]
        assert list(pool.map(free, held)) == [True, True, True]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("migration", "statement", "why"),
    [
        (
            "external_systems.migrations.0004_case_identifier_rules",
            "REVERSE",
            "case identifiers are recorded",
        ),
        ("clients.migrations.0008_case_identifier_schemes", "REVERSE_GUARD", "1 case identifier"),
    ],
)
def test_the_migrations_are_not_unapplied_while_one_is_recorded(
    identify, migration, statement, why
):
    identify()
    with pytest.raises(IntegrityError, match=why), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(getattr(import_module(migration), statement))
