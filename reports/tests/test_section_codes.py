"""The laboratory's code for each report section (reports.section_codes): who keeps them, what a
save checks and records, the database rules that keep every set, and the setup pages. Synthetic
data only."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.urls import reverse

from accounts.roles import ROLES
from catalog.services import NO_CHANGE
from core.models import AuditEvent
from reports import data_copy, services
from reports.models import ReportVersion, SectionCodes
from reports.section_codes import CHANGED, CODE_FORM, save_section_codes
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import sign
from reports.tests.test_review_round1_storage import migrate, restore_release

pytestmark = pytest.mark.django_db

SYSTEM = "https://example.org/section-codes"
PAGE = "reports:section_codes"
EDIT = "reports:section_codes_edit"
REASON = "Agreed with the synthetic receiver."


@pytest.fixture(autouse=True)
def laboratory(lab):
    return lab


def save(actor, revision=0, *, system=SYSTEM, reason=REASON, codes=None, **own):
    return save_section_codes(
        actor=actor,
        expected_revision=revision,
        system=system,
        codes=own if codes is None else codes,
        reason=reason,
    )


# --- The service --------------------------------------------------------------------------------


def test_each_save_adds_a_set_with_its_reason_and_event(supervisor):
    first = save(supervisor, diagnosis=" DX-1 ", gross="")
    second = save(supervisor, 1, diagnosis="DX-1", gross="GR-1")
    assert [(row.revision, row.codes) for row in SectionCodes.objects.all()] == [
        (1, {"diagnosis": "DX-1"}),
        (2, {"diagnosis": "DX-1", "gross": "GR-1"}),
    ]
    assert first.saved_by == second.saved_by == supervisor
    events = {
        event.object_id: event for event in AuditEvent.objects.filter(action="sectioncodes.saved")
    }
    assert events[str(first.pk)].before == {}
    assert events[str(second.pk)].before == {"system": SYSTEM, "codes": {"diagnosis": "DX-1"}}
    assert events[str(second.pk)].after["codes"]["gross"] == "GR-1"
    assert events[str(second.pk)].reason == REASON


def test_a_save_that_changes_nothing_or_follows_an_older_page_is_refused(supervisor):
    with pytest.raises(ValidationError, match=NO_CHANGE):
        save(supervisor, system="", codes={})
    save(supervisor, diagnosis="DX-1")
    with pytest.raises(ValidationError, match=NO_CHANGE):
        save(supervisor, 1, diagnosis="DX-1")
    for stale in (0, 2, None, "1", True):
        with pytest.raises(ValidationError, match=CHANGED):
            save(supervisor, stale, diagnosis="DX-2")
    assert SectionCodes.objects.count() == 1


@pytest.mark.parametrize(
    ("change", "field", "message"),
    [
        ({"codes": {"diagnosis": "DX 1"}}, "diagnosis", CODE_FORM),
        ({"codes": {"diagnosis": "D" * 101}}, "diagnosis", "Keep the code to 100 characters."),
        ({"system": "two words", "codes": {}}, "system", None),
        ({"system": "https://example.org/" + "a" * 250, "codes": {}}, "system", None),
        ({"codes": {"diagnosis": "D"}, "reason": " "}, "reason", None),
        ({"codes": {"diagnosis": "D"}, "reason": "r" * 1001}, "reason", None),
        ({"codes": {"unknown": "D"}}, None, "Choose sections from the list."),
        ({"codes": ["diagnosis"]}, None, "Choose sections from the list."),
    ],
)
def test_an_invalid_set_is_refused(supervisor, change, field, message):
    with pytest.raises(ValidationError) as error:
        save(supervisor, **change)
    if field:
        assert field in error.value.message_dict
    if message:
        assert message in str(error.value)
    assert not SectionCodes.objects.exists()


@pytest.mark.parametrize("role", ROLES)
def test_only_the_keepers_of_the_lists_read_or_change_the_codes(client, make_user, role):
    user = make_user(f"codes-{role}", role)
    allowed = role in {"supervisor", "admin"}
    client.force_login(user)
    for name in (PAGE, EDIT):
        assert client.get(reverse(name)).status_code == (200 if allowed else 403)
    if allowed:
        save(user, diagnosis="DX-1")
    else:
        with pytest.raises(PermissionDenied):
            save(user, diagnosis="DX-1")
        assert client.post(reverse(EDIT), {"diagnosis": "DX-1"}).status_code == 403
    assert SectionCodes.objects.exists() == allowed


def test_a_portal_account_is_refused(client, make_user, clinic):
    client.force_login(make_user("codes-portal", client=clinic))
    assert client.get(reverse(PAGE)).status_code in (403, 404)


# --- Signing at the same time -------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_save_waits_for_a_signature_in_progress_and_starts_after_it(
    synthetic_pdf, signer, drafted, supervisor, monkeypatch
):
    held, release = Event(), Event()
    write = services._write

    def paused(*args, **kwargs):
        held.set()
        assert release.wait(20)
        return write(*args, **kwargs)

    monkeypatch.setattr(services, "_write", paused)

    def run(work):
        try:
            return work()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        signing = pool.submit(run, lambda: sign(signer, drafted).pk)
        try:
            assert held.wait(20)
            saving = pool.submit(run, lambda: save(supervisor, diagnosis="DX-1").after_version)
            with pytest.raises(TimeoutError):
                saving.result(timeout=1)
        finally:
            release.set()
        version = signing.result(timeout=30)
        assert saving.result(timeout=30) == version
    assert data_copy.codes_for(version) is None
    assert data_copy.codes_for(version + 1).revision == 1


# --- The database -------------------------------------------------------------------------------


def insert(supervisor, **changes):
    row = {"revision": 1, "after_version": 0, "codes": {"diagnosis": "DX-1"}, "reason": REASON}
    return SectionCodes(saved_by=supervisor, **{**row, **changes}).save(force_insert=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"revision": 2},
        {"after_version": 5},
        {"codes": ["diagnosis"]},
        {"codes": {"diagnosis": "DX 1"}},
        {"codes": {"diagnosis": ""}},
        {"codes": {"diagnosis": 1}},
        {"reason": " "},
    ],
)
def test_the_database_refuses_an_irregular_set(supervisor, changes):
    with pytest.raises(DatabaseError), transaction.atomic():
        insert(supervisor, **changes)
    insert(supervisor)


def test_the_database_starts_a_set_after_the_newest_version(
    synthetic_pdf, signer, drafted, supervisor
):
    newest = sign(signer, drafted).pk
    with pytest.raises(DatabaseError, match="start it after the newest report"):
        with transaction.atomic():
            insert(supervisor, after_version=newest - 1)
    insert(supervisor, after_version=newest)


def test_the_database_keeps_every_set(supervisor):
    row = save(supervisor, diagnosis="DX-1")
    for change in (
        lambda: SectionCodes.objects.filter(pk=row.pk).update(codes={}),
        lambda: SectionCodes.objects.filter(pk=row.pk).delete(),
    ):
        with pytest.raises(DatabaseError, match="kept as saved"), transaction.atomic():
            change()


@pytest.mark.django_db(transaction=True)
def test_the_migration_keeps_signed_versions_and_is_not_reversed_once_codes_exist(
    synthetic_pdf, signer, drafted, supervisor
):
    version = sign(signer, drafted)
    rows = ReportVersion.objects.order_by("pk").values("pk", "number", "content", "content_sha256")
    kept = list(rows)
    with restore_release():
        migrate(("reports", "0026_remote_sites"))
        assert "reports_sectioncodes" not in connection.introspection.table_names()
        migrate(("reports", "0027_section_codes"))
        assert list(rows) == kept
        assert save(supervisor, diagnosis="DX-1").after_version == version.pk
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0027"):
            migrate(("reports", "0026_remote_sites"))
        assert SectionCodes.objects.count() == 1


# --- The pages ----------------------------------------------------------------------------------


def test_the_page_lists_every_section_and_the_history(client, supervisor):
    client.force_login(supervisor)
    text = client.get(reverse(PAGE)).content.decode()
    assert "No code ships with the software" in text
    assert text.count("No code<") == len(data_copy.SECTIONS)
    save(supervisor, diagnosis="DX-1")
    save(supervisor, 1, diagnosis="DX-2")
    text = client.get(reverse(PAGE)).content.decode()
    assert "No code ships with the software" not in text and SYSTEM in text and "DX-2" in text
    assert "Revision 1 saved" in text and "Revision 2 saved" in text and REASON in text
    for title in data_copy.SECTIONS.values():
        assert title in text


def test_the_form_saves_and_keeps_typing_after_a_refusal(client, supervisor):
    client.force_login(supervisor)
    data = {"expected_revision": 0, "system": SYSTEM, "diagnosis": "DX-1", "reason": REASON}
    refused = client.post(reverse(EDIT), {**data, "gross": "two words"})
    assert refused.status_code == 200
    body = refused.content.decode()
    assert CODE_FORM in body and 'value="DX-1"' in body and 'value="two words"' in body
    assert client.post(reverse(EDIT), data).url == reverse(PAGE)
    assert SectionCodes.objects.get().codes == {"diagnosis": "DX-1"}
    stale = client.post(reverse(EDIT), {**data, "diagnosis": "DX-2"})
    assert stale.status_code == 200 and CHANGED in stale.content.decode()
    form = client.get(reverse(EDIT)).content.decode()
    assert 'value="DX-1"' in form and SYSTEM in form
