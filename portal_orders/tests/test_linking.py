"""Linking an order to a case accessioned without it, and removing a wrong link: what staff compare
before they save, which cases are refused, who wins when two people act at once, and what the
practice and the patient's activity report see."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries
from accounts.confirmation import PASSWORD_FIELD
from cases.models import Case, Part
from cases.tests.test_correction_services import cancel, correct, correct_part, move
from clients.tests.conftest import PASSWORD
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from labels.tests.test_concurrency import waiting
from patients.models import Patient
from patients.services import create_patient
from portal_orders import linking
from portal_orders.closing import reopen_order
from portal_orders.models import OrderAccession, OrderUnlinking

from .conftest import BORN, FAMILY, GIVEN, PATIENT_TEXT, REFERENCE
from .test_accession import accession as accession
from .test_accession import catalog as catalog
from .test_accession import page
from .test_accession import patient as patient
from .test_closing import at_once, main, order_shown, split
from .test_closing import close as close
from .test_closing import keeper as keeper

pytestmark = pytest.mark.django_db
REASON = "The requisition was not in the bag."
WRONG = "The order belongs to another case."
NOTHING = "Nothing was saved"


@pytest.fixture
def plain(details, accession):
    """A case of the organization, accessioned without an order."""

    received = SimpleNamespace(pk=None, collected_on=details["collected_on"])

    def make(**changes):
        return Case.objects.get(pk=accession(received, portal_order=None, **changes).pk)

    return make


@pytest.fixture
def join(viewer):
    """link_case, after the comparison a person makes on the page."""

    def make(order, case, actor=None, shown=None, reason=REASON):
        actor = actor or viewer
        if shown is None:
            shown = linking.evidence(actor, order, linking.find_case(actor, order, case.number))
        return linking.link_case(
            actor=actor, order_id=order.pk, case_number=case.number, shown=shown, reason=reason
        )

    return make


@pytest.fixture
def part_from(viewer):
    def make(link, actor=None):
        return linking.unlink_case(
            actor=actor or viewer, order_id=link.order_id, seen=link.pk, reason=WRONG
        )

    return make


@pytest.fixture
def colleague(make_user):
    user = make_user("colleague", "client_services")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return user


def form_of(response, **changes):
    """What a browser posts from the page as drawn."""
    form = response.context["form"]
    data = {name: form[name].value() or "" for name in ("shown", "case_number", "reason")}
    return data | {"compared": "on", "reason": REASON} | changes


# --- Linking ------------------------------------------------------------------------------------


def test_the_case_is_compared_with_the_order_before_it_is_linked(
    client, submit, plain, viewer, patient, hale
):
    order, case = submit(), plain()
    before = Case.objects.filter(pk=case.pk).values().get()
    client.force_login(viewer)
    assert page("link", order) in main(client.get(page("detail", order)))
    opened = client.get(page("link", order))
    assert "no-store" in opened["Cache-Control"]
    for text in (*PATIENT_TEXT, "Skin of scalp, punch"):
        assert text in main(opened)
    assert 'name="compared"' not in main(opened)

    # Linked in one step, or without the page having shown the case, it is only shown.
    first = client.post(
        page("link", order), {"case_number": case.number.lower(), "compared": "on", "reason": "x"}
    )
    shown = main(first)
    assert first.status_code == 200 and not OrderAccession.objects.exists()
    on_case = shown.split("Patient on the case", 1)[1]
    for text in (patient.number, "Skin of left forearm, shave", "2026-03-02", case.number):
        assert text in on_case
    for private in (FAMILY, GIVEN, BORN.isoformat()):
        assert private not in on_case
    for detail in ("name", "birth-date"):
        assert reverse("patients:reveal", args=[patient.pk, detail]) in on_case
    assert not first.context["form"]["compared"].value()

    unchecked = client.post(page("link", order), form_of(first, compared=""))
    assert list(unchecked.context["form"].errors) == ["compared"]
    assert unchecked.context["form"]["reason"].value() == REASON
    unexplained = client.post(page("link", order), form_of(first, reason=" "))
    assert list(unexplained.context["form"].errors) == ["reason"]
    assert unexplained.context["form"]["compared"].value()
    assert not OrderAccession.objects.exists()

    saved = client.post(page("link", order), form_of(first))
    assert saved.status_code == 302 and saved.url == page("detail", order)
    link = OrderAccession.objects.get()
    assert (link.order, link.case, link.accessioned_by, link.reason) == (
        order,
        case,
        viewer,
        REASON,
    )
    assert Case.objects.filter(pk=case.pk).values().get() == before
    detail = main(client.get(saved.url))
    for text in (f"Linked to case {case.number}", REASON, "receiver", page("unlink", order)):
        assert text in detail
    for name in ("accession", "link", "close"):
        assert page(name, order) not in detail
        moved = client.get(page(name, order), follow=True)
        assert moved.redirect_chain[0][0] == page("detail", order)
        assert case.number in moved.content.decode()
    event = AuditEvent.objects.get(action="portal_order.linked")
    assert (event.actor, event.object_id, event.reason) == (viewer, str(order.pk), REASON)
    assert event.after == {
        "number": order.number,
        "link": link.pk,
        "case": case.pk,
        "case_number": case.number,
    }


def test_each_comparison_leaves_an_access_record_for_the_order_and_the_patient(
    client, submit, plain, viewer, patient
):
    order, case = submit(), plain()
    client.force_login(viewer)
    client.get(page("link", order))
    client.post(page("link", order), {"case_number": case.number, "show_case": "1"})
    records = AccessRecord.objects.filter(account=viewer)
    assert records.filter(kind="revealed", object_id=str(order.pk)).count() == 2
    read = records.get(object_type="cases.case")
    assert (read.kind, read.object_id, read.patient_at_read_id) == (
        "record",
        str(case.pk),
        patient.pk,
    )


def test_a_case_that_cannot_take_the_order_is_refused_with_the_reason(
    client, submit, plain, accession, viewer, hospital
):
    order, taken = submit(), submit()
    own = Case.objects.get(pk=accession(taken).pk)
    cancelled, foreign = plain(), plain(client=hospital)
    cancel(viewer, cancelled)
    client.force_login(viewer)
    for number, message in (
        ("", "Enter the case number"),
        ("S99-999999", linking.NOT_FOUND),
        (own.number, f"already has order {taken.number}"),
        (cancelled.number, "is cancelled"),
        (foreign.number, "is not a case of"),
    ):
        for extra in ({"show_case": "1"}, {"compared": "on", "reason": REASON, "shown": "1:x"}):
            answer = client.post(page("link", order), {"case_number": number} | extra)
            assert message in str(answer.context["form"].errors["case_number"]), number
            assert answer.context["case"] is None
    assert OrderAccession.objects.count() == 1
    assert not AccessRecord.objects.filter(account=viewer, object_type="cases.case").exists()


@pytest.mark.parametrize("kind", ["nongyn_cytology", "gyn_cytology", "clinical", "consultation"])
def test_only_a_surgical_pathology_case_is_linked(submit, plain, viewer, monkeypatch, kind):
    order, case = submit(), plain()
    read = linking.case_facts
    monkeypatch.setattr(
        linking, "case_facts", lambda *args, **kw: replace(read(*args, **kw), case_kind=kind)
    )
    with pytest.raises(ValidationError, match="is not a surgical pathology case"):
        linking.find_case(viewer, order, case.number)


def test_a_case_the_person_cannot_open_reads_as_one_that_does_not_exist(
    submit, plain, viewer, monkeypatch
):
    order, case = submit(), plain()
    monkeypatch.setattr(linking, "case_records", lambda user: Case.objects.none())
    with pytest.raises(ValidationError) as caught:
        linking.find_case(viewer, order, case.number)
    assert caught.value.message_dict == {"case_number": [linking.NOT_FOUND]}


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing", None])
def test_linking_needs_the_role(client, submit, plain, make_user, orderer, join, role):
    order, case = submit(), plain()
    user = make_user("someone", role) if role else orderer
    refused(client, user, order, case, join)


def test_linking_needs_the_capability(client, submit, plain, keeper, join):
    order, case = submit(), plain()
    client.force_login(keeper)
    assert page("link", order) not in main(client.get(page("detail", order)))
    refused(client, keeper, order, case, join)


def refused(client, user, order, case, join):
    link = join(order, case)
    client.force_login(user)
    for name in ("link", "unlink"):
        for answer in (
            client.get(page(name, order)),
            client.post(page(name, order), {"case_number": case.number, "show_case": "1"}),
        ):
            assert answer.status_code == 403 and FAMILY.encode() not in answer.content
    with pytest.raises(PermissionDenied):
        join(order, case, actor=user, shown="x")
    with pytest.raises(PermissionDenied):
        linking.unlink_case(actor=user, order_id=order.pk, seen=link.pk, reason=WRONG)
    assert not AccessRecord.objects.filter(account=user, kind="revealed").exists()
    assert not OrderUnlinking.objects.exists()


def test_an_address_that_names_no_order_is_not_found(client, viewer):
    client.force_login(viewer)
    for name in ("link", "unlink"):
        address = reverse(f"portal_orders:{name}", args=["RQ-999999"])
        assert client.get(address).status_code == client.post(address).status_code == 404


@pytest.mark.confirmation
def test_the_page_waits_for_confirm_it_is_you(client, submit, viewer):
    order = submit()
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    client.force_login(viewer)
    address, back = page("link", order), page("detail", order)
    asked = client.get(address, HTTP_REFERER=back)
    assert asked.status_code == 302 and asked.url.startswith(reverse("account-confirm-reveal"))
    assert not AccessRecord.objects.filter(kind="revealed").exists()
    client.post(reverse("account-confirm-reveal"), {PASSWORD_FIELD: PASSWORD, "next": back})
    assert FAMILY.encode() in client.get(address).content


# --- What changed since the page showed the case ------------------------------------------------


@pytest.fixture
def changes(viewer, make_user, patient, sex):
    """Each change to a case or its patient that the comparison must not survive."""
    other = create_patient(
        actor=viewer, family_name="Zzother", given_names="Example", birth_date=BORN, sex=sex
    )
    supervisor = make_user("mover", "supervisor")
    supervisor.user_permissions.set(viewer.user_permissions.all())
    return {
        "moved": lambda case: move(supervisor, case, patient, Patient.objects.get(pk=other.pk)),
        "corrected": lambda case: correct(
            viewer, case, details={"clinical_history": "Corrected history."}
        ),
        "part corrected": lambda case: correct_part(
            viewer, case, Part.objects.get(case=case), site_text="Skin of right forearm"
        ),
        "patient corrected": lambda case: Patient.objects.filter(pk=patient.pk).update(
            revision=patient.revision + 1
        ),
    }


@pytest.mark.parametrize("change", ["moved", "corrected", "part corrected", "patient corrected"])
def test_a_case_changed_after_it_was_shown_is_shown_again(
    client, submit, plain, viewer, changes, change
):
    order, case = submit(), plain()
    client.force_login(viewer)
    first = client.post(page("link", order), {"case_number": case.number, "show_case": "1"})
    typed = form_of(first)
    if change == "patient corrected":
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            changes[change](case)
            cursor.execute("SET LOCAL session_replication_role = origin")
    else:
        changes[change](case)
    late = client.post(page("link", order), typed)
    assert late.status_code == 200 and NOTHING in str(late.context["form"].errors)
    assert not late.context["form"]["compared"].value()
    assert late.context["form"]["reason"].value() == REASON
    assert late.context["form"]["shown"].value() != typed["shown"]
    if change == "part corrected":
        assert "Skin of right forearm" in main(late)
    # Said also when another field is refused at the same time.
    unexplained = client.post(page("link", order), typed | {"reason": ""})
    assert NOTHING in str(unexplained.context["form"].non_field_errors())
    assert unexplained.context["form"].errors["reason"]
    assert not unexplained.context["form"]["compared"].value()
    assert not OrderAccession.objects.exists()
    assert client.post(page("link", order), form_of(late)).status_code == 302


def test_a_case_cancelled_or_another_case_entered_after_the_comparison_saves_nothing(
    client, submit, plain, viewer
):
    order, case, second = submit(), plain(), plain()
    client.force_login(viewer)
    first = client.post(page("link", order), {"case_number": case.number, "show_case": "1"})
    for reason in ("", REASON):
        swapped = client.post(
            page("link", order), form_of(first, case_number=second.number, reason=reason)
        )
        assert "case shown above" in str(swapped.context["form"].errors["case_number"])
    assert swapped.context["case"].pk == second.pk
    assert not swapped.context["form"]["compared"].value()
    cancel(viewer, case)
    late = client.post(page("link", order), form_of(first))
    assert "is cancelled" in str(late.context["form"].errors["case_number"])
    assert late.context["case"] is None and late.context["form"]["reason"].value() == REASON
    assert not OrderAccession.objects.exists()


def test_a_link_made_and_removed_meanwhile_needs_a_new_comparison(
    submit, plain, viewer, join, part_from
):
    order, case = submit(), plain()
    shown = linking.evidence(viewer, order, linking.find_case(viewer, order, case.number))
    part_from(join(order, case))
    with pytest.raises(ValidationError, match=NOTHING):
        join(order, case, shown=shown)


# --- A wrong link -------------------------------------------------------------------------------


def test_a_wrong_link_is_removed_and_both_can_be_linked_again(
    client, submit, plain, viewer, orderer, join
):
    order, case, right = submit(), plain(), plain()
    address = reverse("portal:order", args=[order.number])
    client.force_login(orderer)
    before = order_shown(client.get(address))
    link = join(order, case)
    with_case = order_shown(client.get(address))
    assert case.number in with_case and "Not accessioned" not in with_case
    for private in (REASON, "receiver", "Linked", "linked"):
        assert private not in with_case

    client.force_login(viewer)
    without_file = reverse("cases:list") + "?files=none"
    assert [row["case_pk"] for row in client.get(without_file).context["page_obj"]] == [right.pk]
    form = client.get(page("unlink", order))
    assert REASON in main(form) and case.number in main(form)
    for private in (*PATIENT_TEXT, REFERENCE):
        assert private not in main(form)
    typed = {"seen": form.context["form"]["seen"].value()}
    empty = client.post(page("unlink", order), typed | {"reason": " "})
    assert empty.context["form"].errors["reason"]
    saved = client.post(page("unlink", order), typed | {"reason": WRONG})
    assert saved.url == page("detail", order)
    detail = main(client.get(saved.url))
    assert detail.index(REASON) < detail.index(WRONG) and "Not accessioned" in detail
    assert page("link", order) in detail and page("unlink", order) not in detail
    removal = OrderUnlinking.objects.get()
    assert (removal.link, removal.removed_by) == (link, viewer)
    event = AuditEvent.objects.get(action="portal_order.unlinked")
    assert (event.actor, event.reason) == (viewer, WRONG)
    assert event.before == {"link": link.pk, "case": case.pk, "case_number": case.number}
    assert event.after == {"number": order.number}
    listed = {row["case_pk"] for row in client.get(without_file).context["page_obj"]}
    assert listed == {case.pk, right.pk}
    # Sent again, or opened with no link left.
    again = client.post(page("unlink", order), typed | {"reason": WRONG})
    assert "receiver already removed this link" in str(again.context["form"].errors)
    moved = client.get(page("unlink", order), follow=True)
    assert moved.redirect_chain[0][0] == page("detail", order)
    assert f"{order.number} has no link to remove" in moved.content.decode()
    client.force_login(orderer)
    assert order_shown(client.get(address)) == before

    join(order, right)
    join(submit(), case)
    assert OrderAccession.kept().count() == 2 and OrderAccession.objects.count() == 3


def test_an_accession_from_the_order_and_a_cancelled_case_keep_their_link(
    client, submit, plain, accession, viewer, join, part_from, close
):
    order, late = submit(), submit()
    accession(order)
    own = OrderAccession.objects.get()
    with pytest.raises(ValidationError, match="was accessioned from this order"):
        part_from(own)
    client.force_login(viewer)
    assert page("unlink", order) not in main(client.get(page("detail", order)))
    case = plain()
    link = join(late, case)
    form = client.get(page("unlink", late))
    cancel(viewer, case)
    answer = client.post(
        page("unlink", late), {"seen": form.context["form"]["seen"].value(), "reason": WRONG}
    )
    assert "is cancelled" in str(answer.context["form"].errors) and WRONG in main(answer)
    with pytest.raises(ValidationError, match="is cancelled"):
        part_from(link)
    # The order is free again: linked, accessioned or closed.
    detail = main(client.get(page("detail", late)))
    for name in ("accession", "link", "close"):
        assert page(name, late) in detail
    join(late, plain())
    assert not OrderUnlinking.objects.exists()


def test_a_closed_order_or_one_with_a_case_is_not_linked(
    client, submit, plain, accession, close, viewer, join
):
    closed, taken, case = submit(), submit(), plain()
    client.force_login(viewer)
    first = client.post(page("link", closed), {"case_number": case.number, "show_case": "1"})
    close(closed)
    assert page("link", closed) not in main(client.get(page("detail", closed)))
    late = client.post(page("link", closed), form_of(first))
    assert f"closed {closed.number}" in str(late.context["form"].errors)
    moved = client.get(page("link", closed), follow=True)
    assert f"{closed.number} is closed" in moved.content.decode()
    own = accession(taken)
    with pytest.raises(ValidationError, match=f"already has case {own.number}"):
        join(taken, case, shown="x")
    assert OrderAccession.objects.count() == 1


# --- At once ------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_change_waits_for_the_one_before_it_and_then_reads_it(
    submit, plain, accession, close, viewer, colleague, join, part_from
):
    """Each pair of changes overlaps: the second holds still until the first commits."""
    one, two, three, four, five = (submit() for _ in range(5))
    shared, spare, kept, left = (plain() for _ in range(4))
    wrong = join(five, left)

    def shown(order, case):
        return linking.evidence(colleague, order, linking.find_case(colleague, order, case.number))

    seen = {
        "order": shown(one, spare),
        "case": shown(two, shared),
        "accession": shown(two, kept),
        "cancel": shown(four, kept),
    }
    for first, second, message in (
        (
            lambda: join(one, shared),
            lambda: join(one, spare, actor=colleague, shown=seen["order"]),
            f"{one.number} already has case {shared.number}",
        ),
        (
            lambda: accession(two),
            lambda: join(two, kept, actor=colleague, shown=seen["accession"]),
            f"{two.number} already has case",
        ),
        (
            lambda: join(three, spare),
            lambda: close(three, actor=colleague),
            f"{three.number} has case {spare.number}",
        ),
        (
            lambda: cancel(viewer, kept),
            lambda: join(four, kept, actor=colleague, shown=seen["cancel"]),
            "is cancelled",
        ),
        (
            lambda: part_from(wrong),
            lambda: part_from(wrong, actor=colleague),
            "receiver already removed this link",
        ),
    ):
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                first()
                late = waiting(pool, second)
            with pytest.raises(ValidationError, match=message):
                late.result(timeout=10)
    assert OrderUnlinking.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_orders_linked_to_one_case_at_once_leave_one_link(
    submit, plain, viewer, colleague, join
):
    first, second, case = submit(), submit(), plain()
    saved, refused_ = split(
        at_once(lambda: join(first, case), lambda: join(second, case, actor=colleague))
    )
    assert len(saved) == len(refused_) == 1
    assert f"already has order {saved[0].order.number}" in str(refused_[0])
    assert OrderAccession.objects.count() == 1


# --- The activity report ------------------------------------------------------------------------


def test_the_patients_activity_report_keeps_each_link_and_removal(
    reader, submit, plain, join, part_from
):
    order, case = submit(), plain()
    for _ in range(2):  # the same order and case, linked twice
        part_from(join(order, case))
    listed = entries(reader)
    events = AuditEvent.objects.filter(action__in=("portal_order.linked", "portal_order.unlinked"))
    assert events.count() == 4
    for event in events:
        entry = listed[("change", str(event.pk))]
        assert entry["case_id"] == case.pk and entry["patient"] is not None
        assert not [text for text in PATIENT_TEXT if text in f"{event.before} {event.after}"]


# --- The database -------------------------------------------------------------------------------


def test_the_database_keeps_links_and_refuses_what_the_service_refuses(
    submit, plain, accession, close, viewer, hospital, join, part_from
):
    order, closed, taken, free, lost = (submit() for _ in range(5))
    case, spare, foreign, gone = plain(), plain(), plain(client=hospital), plain()
    accession(taken)
    own = OrderAccession.objects.get()
    close(closed)
    link = join(order, case)
    removed = part_from(join(free, spare))
    void = join(lost, gone)
    cancel(viewer, gone)
    cancelled = plain()
    cancel(viewer, cancelled)

    def insert(order, case, reason=REASON):
        return lambda: OrderAccession.objects.create(
            order=order, case=case, accessioned_by=viewer, reason=reason
        )

    def remove(link, reason=WRONG):
        return lambda: OrderUnlinking.objects.create(link=link, reason=reason, removed_by=viewer)

    for change in (
        insert(order, spare),
        insert(free, case),
        insert(free, own.case),
        insert(closed, spare),
        insert(free, cancelled),
        insert(free, foreign),
        insert(free, spare, reason=" \n"),
        remove(own),
        remove(void),
        remove(link, reason=" "),
        remove(removed.link),
        lambda: OrderAccession.objects.filter(pk=link.pk).update(reason="Another reason."),
        lambda: OrderAccession.objects.filter(pk=link.pk).delete(),
        lambda: OrderUnlinking.objects.filter(pk=removed.pk).update(reason="Another reason."),
        lambda: OrderUnlinking.objects.filter(pk=removed.pk).delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    insert(free, spare)()
    remove(link)()


def test_the_rules_are_unapplied_only_while_no_order_was_linked_afterwards(submit, plain, join):
    rules = import_module("portal_orders.migrations.0008_order_linking_rules")
    source = "SELECT prosrc FROM pg_proc WHERE proname = %s"
    names = ("portal_orders_accession_is_allowed", "portal_orders_closing_is_allowed")
    with connection.cursor() as cursor:
        cursor.execute(rules.REVERSE_GUARD + rules.DROP)
        for name in names:
            cursor.execute(source, [name])
            assert "orderunlinking" not in cursor.fetchone()[0]
        cursor.execute(rules.CREATE)
        for name in names:
            cursor.execute(source, [name])
            assert "orderunlinking" in cursor.fetchone()[0]
        join(submit(), plain())
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
            cursor.execute(rules.REVERSE_GUARD)


def test_the_history_reads_in_the_order_things_happened(
    client, submit, plain, viewer, join, part_from, close
):
    order = submit()
    reopen_order(
        actor=viewer, order_id=order.pk, seen=close(order).pk, reason="They arrived after all."
    )
    part_from(join(order, plain()))
    client.force_login(viewer)
    history = client.get(page("detail", order)).context["history"]
    assert [entry["title"].split()[0] for entry in history] == [
        "Closed:",
        "Reopened",
        "Linked",
        "Link",
    ]
