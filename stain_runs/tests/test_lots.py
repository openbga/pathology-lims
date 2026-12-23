"""A run keeps the lots it used, and a lot leads back to every run, slide and case."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from cases import selectors as case_selectors
from cases.days import laboratory_date
from cases.tests.issued import cancel_case
from core.models import AuditEvent
from labels.tests.test_concurrency import waiting
from stain_runs import lot_services, selectors, services
from stain_runs.eligibility import histories
from stain_runs.models import Lot, Run
from stain_runs.tests.helpers import abandon_args, close, end_args, scan, start
from stain_runs.tests.test_run_pages import url

pytestmark = pytest.mark.django_db
TODAY = laboratory_date(timezone.now())


def fields(**changes):
    return {
        "name": "Example antibody",
        "manufacturer": "Example supplier",
        "lot_number": "EX-100",
        "expires_on": TODAY + timedelta(days=30),
    } | changes


def record(user, run_id, **changes):
    return lot_services.record_lot(actor=user, run_id=run_id, **fields(**changes))


def posted(**changes):
    values = fields(**changes)
    return values | {"expires_on": values["expires_on"].isoformat()}


def counted(user, *slides, reaction=None):
    pk = start(user, *slides)
    for slide in slides:
        scan(user, pk, slide)
    if reaction:
        close(user, pk, reaction)
    return pk


def test_record_correct_and_remove_keep_every_entry_with_its_reason(histotechnologist, roster):
    run = start(histotechnologist, roster[0])
    first = record(histotechnologist, run, name="  Example   antibody ")
    assert Lot.objects.get(pk=first).name == "Example antibody"
    change = dict(actor=histotechnologist, run_id=run, lot_id=first)
    with pytest.raises(ValidationError, match="Change at least one detail"):
        lot_services.correct_lot(**change, **fields(), reason="Example.")
    with pytest.raises(ValidationError) as missing:
        lot_services.correct_lot(**change, **fields(lot_number="EX-101"), reason=" ")
    assert "reason" in missing.value.error_dict
    second = lot_services.correct_lot(
        **change, **fields(lot_number="EX-101"), reason="Example typing error."
    )
    # A form opened before the correction cannot change the entry it no longer shows.
    for service, more in (
        (lot_services.correct_lot, fields(lot_number="EX-102")),
        (lot_services.remove_lot, {}),
    ):
        with pytest.raises(ValidationError, match="already corrected or removed"):
            service(**change, **more, reason="Example.")
    lot_services.remove_lot(
        actor=histotechnologist, run_id=run, lot_id=second, reason="Example wrong run."
    )
    page = selectors.workspace(histotechnologist, run_id=run)
    assert page.lots == [] and [entry.action for entry in page.lot_entries] == [
        "Lot recorded",
        "Lot corrected",
        "Lot removed",
    ]
    assert page.lot_entries[1].changes == (("Lot number", "EX-100", "EX-101"),)
    assert [entry.lot.reason for entry in page.lot_entries] == [
        "",
        "Example typing error.",
        "Example wrong run.",
    ]
    events = AuditEvent.objects.filter(object_type="stain_runs.lot").order_by("occurred_at")
    assert [event.action for event in events] == [
        lot_services.RECORDED,
        lot_services.CORRECTED,
        lot_services.REMOVED,
    ]
    assert events[1].after == {"run": run, "replaces": first}
    # Removing an entry frees the lot to be recorded again.
    record(histotechnologist, run, lot_number="EX-101")


def test_a_run_lists_a_material_and_lot_once_whatever_the_capitals(supervisor, roster):
    run = start(supervisor, roster[0])
    record(supervisor, run)
    with pytest.raises(ValidationError) as refused:
        record(supervisor, run, name="EXAMPLE ANTIBODY", lot_number="ex-100")
    assert refused.value.message_dict == {"lot_number": [lot_services.DUPLICATE]}
    other = record(supervisor, run, name="Example detection kit")
    with pytest.raises(ValidationError):
        lot_services.correct_lot(
            actor=supervisor, run_id=run, lot_id=other, **fields(), reason="Example."
        )
    # A correction of the capitals alone is not a duplicate of the entry it replaces.
    first = Lot.objects.get(name="Example antibody")
    lot_services.correct_lot(
        actor=supervisor,
        run_id=run,
        lot_id=first.pk,
        **fields(name="Example Antibody"),
        reason="Example.",
    )


def test_a_lot_recorded_after_the_run_ended_needs_a_reason(supervisor, roster):
    run = counted(supervisor, roster[0], reaction="unacceptable")
    with pytest.raises(ValidationError) as refused:
        record(supervisor, run)
    assert set(refused.value.error_dict) == {"reason"}
    record(supervisor, run, reason="Example late entry.")
    page = selectors.workspace(supervisor, run_id=run)
    assert page.outcome == "unacceptable" and len(page.lots) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"name": " "},
        {"manufacturer": ""},
        {"lot_number": "x" * 81},
        {"lot_number": "a\x00b"},
        {"expires_on": None},
        {"expires_on": timezone.now()},
    ],
)
def test_incomplete_details_are_refused_by_field(supervisor, roster, change):
    run = start(supervisor, roster[0])
    with pytest.raises(ValidationError) as refused:
        record(supervisor, run, **change)
    assert set(refused.value.error_dict) == set(change)
    assert not Lot.objects.exists()


def test_only_bench_roles_with_the_whole_roster_record_or_trace_lots(
    client, supervisor, histotechnologist, billing, clinic, make_user, roster, monkeypatch
):
    run = start(supervisor, *roster)
    pk = record(supervisor, run)
    routes = [
        url("lots"),
        url("lot", pk),
        url("lot-record", run),
        url("lot-correct", run, pk),
        url("lot-remove", run, pk),
    ]
    for user in (billing, make_user("example-portal", client=clinic)):
        client.force_login(user)
        assert {client.get(route).status_code for route in routes} == {403}
        assert {client.post(route).status_code for route in routes[2:]} == {403}
        with pytest.raises(PermissionDenied):
            record(user, run, lot_number="EX-2")
        with pytest.raises(PermissionDenied):
            lot_services.remove_lot(actor=user, run_id=run, lot_id=pk, reason="Example.")
    client.force_login(histotechnologist)
    assert {client.get(route).status_code for route in routes} == {200}
    elsewhere = start(supervisor, roster[0])
    assert client.get(url("lot-correct", elsewhere, pk)).status_code == 404
    with pytest.raises(ValidationError):
        lot_services.remove_lot(actor=supervisor, run_id=elsewhere, lot_id=pk, reason="Example.")

    scope = case_selectors.case_records
    hidden = roster[2].part.case_id

    def narrowed(user):
        return scope(user).exclude(pk=hidden)

    monkeypatch.setattr(case_selectors, "case_records", narrowed)
    monkeypatch.setattr(selectors, "case_records", narrowed)
    assert {client.get(route).status_code for route in routes[1:]} == {404}
    assert client.get(routes[0]).context["page_obj"].paginator.count == 0
    with pytest.raises(Run.DoesNotExist):
        record(supervisor, run, lot_number="EX-2")


def test_a_lot_traces_to_every_run_slide_and_case_including_closed_cases(
    client, supervisor, case, another_case, roster
):
    slide, direct, other = roster
    first = start(supervisor, slide, other)
    pk = record(supervisor, first)
    record(supervisor, first, name="Example kit", lot_number="KIT-1")
    scan(supervisor, first, slide)
    close(supervisor, first, "unacceptable")
    repeat = start(supervisor, slide, direct)
    record(
        supervisor,
        repeat,
        name="example ANTIBODY",
        lot_number="ex-100",
        manufacturer="Example other label",
        expires_on=TODAY - timedelta(days=1),
    )
    scan(supervisor, repeat, slide)
    scan(supervisor, repeat, direct)
    unrelated = start(supervisor, other)
    record(supervisor, unrelated, lot_number="EX-1000")
    scan(supervisor, unrelated, other)
    close(supervisor, unrelated)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Example closure.")

    client.force_login(supervisor)
    page = client.get(url("lot", pk))
    rows = page.context["page_obj"].object_list
    assert sorted((row["slide_id"], row["run_id"]) for row in rows) == sorted(
        [(slide.pk, first), (slide.pk, repeat), (direct.pk, repeat)]
    )
    assert {row["case_number"] for row in rows} == {case.number}
    assert {(row["run_id"], row["expired"]) for row in rows} == {(first, False), (repeat, True)}
    assert all(row["case_cancelled"] for row in rows) and b"Cancelled" in page.content
    assert b"Expired before the run" in page.content
    assert another_case.number.encode() not in page.content

    found = client.get(url("lots"), {"q": "ex-100"}).context["page_obj"].object_list
    assert {(row["run_id"], row["counted"], row["cases"]) for row in found} == {
        (first, 1, 1),
        (repeat, 2, 1),
        (unrelated, 1, 1),
    }


def test_the_last_day_of_the_expiry_date_is_not_expired(supervisor, roster):
    run = start(supervisor, roster[0])
    record(supervisor, run, expires_on=TODAY)
    record(supervisor, run, lot_number="EX-OLD", expires_on=TODAY - timedelta(days=1))
    page = selectors.workspace(supervisor, run_id=run)
    assert {entry.lot.lot_number: entry.expired for entry in page.lots} == {
        "EX-100": False,
        "EX-OLD": True,
    }


def test_a_slide_shows_the_lots_of_each_run_without_another_query(
    supervisor, roster, django_assert_num_queries
):
    slide = roster[0]
    first = start(supervisor, slide)
    record(supervisor, first)
    scan(supervisor, first, slide)
    close(supervisor, first, "unacceptable")
    repeat = start(supervisor, slide)
    record(supervisor, repeat, lot_number="EX-200")
    record(supervisor, repeat, name="Example kit", lot_number="KIT-1")
    removed = record(supervisor, repeat, lot_number="EX-300")
    lot_services.remove_lot(actor=supervisor, run_id=repeat, lot_id=removed, reason="Example.")
    scan(supervisor, repeat, slide)
    with django_assert_num_queries(2):  # the account's groups, then the history
        history = histories(supervisor, [slide.pk])[slide.pk]
    assert [(visit.run_id, [lot.lot_number for lot in visit.lots]) for visit in history] == [
        (repeat, ["EX-200", "KIT-1"]),
        (first, ["EX-100"]),
    ]
    assert history[0].lots[0].expires_on == TODAY + timedelta(days=30)


def test_lots_never_change_what_the_end_of_a_run_reviewed(supervisor, roster):
    run = counted(supervisor, roster[0])
    values = end_args(supervisor, run, reaction="acceptable", control_reference="EX-CTRL")
    record(supervisor, run)
    services.end(**values)
    assert selectors.workspace(supervisor, run_id=run).outcome == "acceptable"


def test_abandoned_runs_keep_their_lots(supervisor, roster):
    run = start(supervisor, roster[0])
    record(supervisor, run)
    services.abandon(**abandon_args(supervisor, run))
    assert len(selectors.workspace(supervisor, run_id=run).lots) == 1


def test_pages_record_correct_and_remove_and_keep_refused_input(client, histotechnologist, roster):
    client.force_login(histotechnologist)
    run = start(histotechnologist, roster[0])
    path = url("lot-record", run)
    refused = client.post(path, posted(expires_on=TODAY) | {"expires_on": "2027-13-40"})
    assert refused.context["form"].has_error("expires_on")
    assert refused.context["form"]["lot_number"].value() == "EX-100"
    saved = client.post(path, posted())
    assert saved["Location"] == url("workspace", run)
    repeated = client.post(path, posted())
    assert repeated.context["form"].errors["lot_number"] == [lot_services.DUPLICATE]
    first = Lot.objects.get()
    correct = url("lot-correct", run, first.pk)
    form = client.get(correct).context["form"]
    assert form["lot_number"].value() == "EX-100" and form.fields["reason"].required
    assert client.post(correct, posted(lot_number="EX-9")).context["form"].has_error("reason")
    data = posted(lot_number="EX-9") | {"reason": "Example."}
    assert client.post(correct, data).status_code == 302
    stale = client.post(correct, posted(lot_number="EX-8") | {"reason": "Example two."})
    assert lot_services.CHANGED.encode() in stale.content and b"Example two." in stale.content
    assert client.get(correct)["Location"] == url("workspace", run)
    current = Lot.objects.get(replacement=None)
    remove = url("lot-remove", run, current.pk)
    assert b"EX-9" in client.get(remove).content
    assert client.post(remove, {"reason": "Example three."}).status_code == 302
    page = client.get(url("workspace", run))
    assert b"No lots recorded" in page.content and b"Example three." in page.content
    assert client.get(url("lot", current.pk)).status_code == 404


def test_the_form_asks_for_a_reason_once_the_run_has_ended(client, supervisor, roster):
    client.force_login(supervisor)
    run = counted(supervisor, roster[0])
    path = url("lot-record", run)
    assert "reason" not in client.get(path).context["form"].fields
    close(supervisor, run)
    late = client.post(path, posted())
    assert late.context["form"].has_error("reason") and not Lot.objects.exists()
    assert late.context["form"]["lot_number"].value() == "EX-100"
    assert client.post(path, posted() | {"reason": "Example."}).status_code == 302


def test_a_run_that_ends_while_a_lot_is_saved_asks_for_the_reason(
    client, supervisor, roster, monkeypatch
):
    run = start(supervisor, roster[0])
    scan(supervisor, run, roster[0])
    save = lot_services.record_lot

    def ended_first(**values):
        close(supervisor, run)
        return save(**values)

    monkeypatch.setattr(lot_services, "record_lot", ended_first)
    client.force_login(supervisor)
    page = client.post(url("lot-record", run), posted())
    form = page.context["form"]
    assert form.has_error("reason") and form["lot_number"].value() == "EX-100"
    assert b'name="reason"' in page.content and b"This run has ended" in page.content
    assert not Lot.objects.exists()


def test_lists_keep_a_query_budget(client, supervisor, roster, django_assert_max_num_queries):
    client.force_login(supervisor)
    run = counted(supervisor, *roster)
    pk = record(supervisor, run)
    for number in range(30):
        record(supervisor, run, lot_number=f"MANY-{number}")
    for path in (url("lots"), url("lot", pk)):
        with django_assert_max_num_queries(25):
            assert client.get(path).status_code == 200


def test_the_database_keeps_entries_and_refuses_what_the_service_refuses(supervisor, roster):
    run = counted(supervisor, roster[0])
    elsewhere = start(supervisor, roster[1])
    first = Lot.objects.get(pk=record(supervisor, run))
    for sql in ("UPDATE stain_runs_lot SET id = id", "DELETE FROM stain_runs_lot"):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql)
    base = dict(run_id=run, actor=supervisor, **fields(lot_number="EX-2"))
    for change in (
        {"name": " "},
        {"removed": True},
        {"replaces": first},
        {"replaces": first, "reason": "Example.", "run_id": elsewhere},
        {"replaces": first, "reason": "Example.", "removed": True},
        {"lot_number": "ex-100"},
        {"recorded_at": timezone.now() - timedelta(days=1)},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Lot.objects.create(**(base | change))
    close(supervisor, run)
    with pytest.raises(IntegrityError), transaction.atomic():
        Lot.objects.create(**base)
    Lot.objects.create(**base, reason="Example.")


@pytest.mark.django_db(transaction=True)
def test_two_people_recording_the_same_lot_save_it_once(supervisor, roster):
    run = start(supervisor, roster[0])

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record(supervisor, run)
            later = waiting(pool, record, supervisor, run)
        with pytest.raises(ValidationError) as refused:
            later.result(timeout=20)
    assert refused.value.message_dict == {"lot_number": [lot_services.DUPLICATE]}
    assert Lot.objects.count() == 1
