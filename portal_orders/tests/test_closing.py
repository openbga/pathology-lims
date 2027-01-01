"""Closing an order that will not be accessioned, and reopening it: what staff see before they save,
what a closed order refuses, who wins when two people act at once, and what the practice sees."""

import re
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries
from cases.models import Case
from cases.tests.test_correction_services import cancel
from clients.models import PortalAccess
from core.models import AccessRecord, AuditEvent
from labels.tests.test_concurrency import waiting
from portal_orders.closing import close_order, reopen_order
from portal_orders.models import OrderAccession, OrderClosing, OrderReopening

from .conftest import PATIENT_TEXT, REFERENCE
from .test_accession import accession as accession
from .test_accession import catalog as catalog
from .test_accession import page
from .test_accession import patient as patient
from .test_accession import posted as posted

pytestmark = pytest.mark.django_db
REASON = "The practice called about it."
ACCESSION_RULE = "portal_orders_accession_is_allowed"


@pytest.fixture
def keeper(make_user):
    """Staff who accession cases, without Can view patient information."""
    return make_user("keeper", "client_services")


@pytest.fixture
def close(keeper):
    def make(order, actor=None, replacement=None, seen=None):
        return close_order(
            actor=actor or keeper,
            order_id=order.pk,
            seen=seen,
            outcome="replaced" if replacement else "withdrawn",
            replacement=replacement.number if replacement else "",
            reason=REASON,
        )

    return make


@pytest.fixture
def reopen(keeper):
    def make(closing, actor=None):
        return reopen_order(
            actor=actor or keeper,
            order_id=closing.order_id,
            seen=closing.pk,
            reason="The specimens arrived.",
        )

    return make


@pytest.fixture
def pair(submit):
    """An order and the corrected one sent in its place."""
    return submit(), submit(submitter_reference="REF-78", requested_examination="Corrected request")


def main(response):
    """The page without its help, which also says Withdrawn and Accession case."""
    return response.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]


def order_shown(response):
    """The order on the practice's page, without the time the page was drawn."""
    return main(response).rsplit("</table>", 1)[0]


def at_once(*calls):
    """Run the calls together and return each one's result or its refusal."""

    def run(call):
        try:
            return call()
        except ValidationError as exc:
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def split(results):
    refused = [item for item in results if isinstance(item, ValidationError)]
    return [item for item in results if item not in refused], refused


# --- Closing ------------------------------------------------------------------------------------


def test_a_replacement_is_shown_before_the_order_is_closed(client, keeper, pair):
    order, corrected = pair
    client.force_login(keeper)
    assert page("close", order) in main(client.get(page("detail", order)))
    form = client.get(page("close", order)).context["form"]
    typed = {
        "seen": form["seen"].value() or "",
        "outcome": "replaced",
        "replacement": corrected.number.lower(),
        "reason": REASON,
    }
    first = client.post(page("close", order), typed)
    shown = main(first)
    assert first.status_code == 200 and not OrderClosing.objects.exists()
    assert "Check the order shown below" in shown and REASON in shown
    submitted = timezone.localtime(corrected.submitted_at).strftime("%Y-%m-%d %H:%M")
    for text in ("Corrected request", corrected.clinician_name, submitted):
        assert text in shown
    for body in (shown, main(client.get(page("detail", order)))):
        assert not [value for value in (*PATIENT_TEXT, REFERENCE, "REF-78") if value in body]

    saved = client.post(
        page("close", order), typed | {"shown": first.context["form"]["shown"].value()}
    )
    assert saved.status_code == 302 and saved.url == page("detail", order)
    closing = OrderClosing.objects.get()
    assert (closing.order, closing.replacement, closing.closed_by) == (order, corrected, keeper)
    closed = main(client.get(saved.url))
    for text in ("Replaced by another order", REASON, "keeper"):
        assert text in closed
    assert page("detail", corrected) in closed and page("reopen", order) in closed
    assert page("close", order) not in closed
    event = AuditEvent.objects.get(action="portal_order.closed")
    assert (event.actor, event.object_id, event.reason) == (keeper, str(order.pk), REASON)
    assert event.after == {
        "number": order.number,
        "closing": closing.pk,
        "outcome": "replaced",
        "replacement": corrected.number,
    }
    # Every page that showed what an order asks for is an opening of that order.
    opened = AccessRecord.objects.filter(account=keeper, object_id=str(corrected.pk))
    assert [record.kind for record in opened] == ["record"]


def test_show_order_saves_nothing_and_another_number_is_shown_again(client, keeper, pair, submit):
    order, corrected = pair
    third = submit(requested_examination="Third request")
    client.force_login(keeper)
    shown = client.post(
        page("close", order), {"replacement": corrected.number, "reason": "", "show_order": "1"}
    )
    assert shown.context["replacement"] == corrected and not shown.context["form"].errors
    changed = client.post(
        page("close", order),
        {
            "outcome": "replaced",
            "replacement": third.number,
            "shown": corrected.number,
            "reason": REASON,
        },
    )
    assert changed.context["replacement"] == third and changed.context["form"].errors["replacement"]
    # A refusal of another field keeps the order on the page, so the next save is the last.
    typed = {"outcome": "replaced", "replacement": third.number, "shown": third.number}
    unfinished = client.post(page("close", order), typed | {"reason": ""})
    assert list(unfinished.context["form"].errors) == ["reason"]
    assert unfinished.context["replacement"] == third
    assert unfinished.context["form"]["shown"].value() == third.number
    unchosen = client.post(page("close", order), typed | {"outcome": "", "reason": REASON})
    assert list(unchosen.context["form"].errors) == ["outcome"]
    assert unchosen.context["replacement"] == third
    overlong = client.post(page("close", order), typed | {"replacement": "9" * 21})
    assert len(overlong.context["form"].errors["replacement"]) == 1
    missing = client.post(page("close", order), {"replacement": "", "show_order": "1"})
    assert missing.context["form"].errors["replacement"] and missing.context["replacement"] is None
    assert not OrderClosing.objects.exists()


def test_a_replacement_is_another_order_of_the_organization_that_is_not_closed(
    client, keeper, pair, submit, close, make_user, hospital, hale
):
    from .conftest import link

    order, corrected = pair
    link(hale, hospital)
    other = make_user("other-orderer", client=hospital)
    PortalAccess.objects.create(
        user=other, client=hospital, whole_organization=True, ordering_clinician=hale
    )
    foreign = submit(actor=other, site=None, requested_examination="Foreign request")
    close(corrected)
    client.force_login(keeper)
    for number, message in (
        ("", "Enter the request number"),
        ("RQ-999999", "has no order with this request number"),
        (foreign.number, "has no order with this request number"),
        (order.number, "This is the order you are closing"),
        (corrected.number, f"{corrected.number} is closed"),
    ):
        answer = client.post(
            page("close", order),
            {"outcome": "replaced", "replacement": number, "shown": number, "reason": REASON},
        )
        assert message in str(answer.context["form"].errors["replacement"]), number
        assert "Foreign request" not in main(answer)
    # A number left in place while Withdrawn is chosen is not dropped without a word.
    both = client.post(
        page("close", order),
        {"outcome": "withdrawn", "replacement": foreign.number, "reason": REASON},
    )
    assert both.context["form"].errors["replacement"]
    for field in ("outcome", "reason"):
        data = {"outcome": "withdrawn", "reason": REASON} | {field: " "}
        answer = client.post(page("close", order), data)
        assert answer.context["form"].errors[field]
    assert OrderClosing.objects.count() == 1


def test_an_order_with_a_case_is_not_closed_until_the_case_is_cancelled(
    client, keeper, viewer, submit, accession, close
):
    order = submit()
    client.force_login(keeper)
    opened = client.get(page("close", order))
    assert opened.status_code == 200
    case = accession(order)
    late = client.post(page("close", order), {"outcome": "withdrawn", "reason": REASON})
    assert case.number in str(late.context["form"].errors) and REASON in main(late)
    assert page("close", order) not in main(client.get(page("detail", order)))
    moved = client.get(page("close", order), follow=True)
    assert moved.redirect_chain[0][0] == page("detail", order)
    assert case.number in moved.content.decode() and not OrderClosing.objects.exists()
    cancel(viewer, Case.objects.get(pk=case.pk))
    assert page("close", order) in main(client.get(page("detail", order)))
    assert close(order).order == order


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing", None])
def test_only_staff_who_accession_close_and_reopen(client, submit, close, make_user, orderer, role):
    order, closed = submit(), submit()
    closing = close(closed)
    user = make_user("someone", role) if role else orderer
    client.force_login(user)
    for address in (page("close", order), page("reopen", closed)):
        assert client.get(address).status_code == 403
        assert client.post(address, {"outcome": "withdrawn", "reason": "x"}).status_code == 403
    with pytest.raises(PermissionDenied):
        close(order, actor=user)
    with pytest.raises(PermissionDenied):
        reopen_order(actor=user, order_id=closed.pk, seen=closing.pk, reason="x")
    assert OrderClosing.objects.count() == 1 and not OrderReopening.objects.exists()


def test_an_address_that_names_no_order_is_not_found(client, keeper):
    client.force_login(keeper)
    for name in ("close", "reopen"):
        address = reverse(f"portal_orders:{name}", args=["RQ-999999"])
        assert client.get(address).status_code == client.post(address).status_code == 404


# --- A closed order -----------------------------------------------------------------------------


def test_a_closed_order_takes_no_case(
    client, submit, accession, viewer, patient, posted, close, reopen
):
    order = submit()
    client.force_login(viewer)
    opened = client.post(
        page("accession", order),
        posted(client.get(page("accession", order))) | {"find_patient": "1"},
    )
    closing = close(order)
    assert page("accession", order) not in main(client.get(page("detail", order)))
    late = client.post(page("accession", order), posted(opened, compared="on"))
    assert late.status_code == 200 and f"closed {order.number}" in str(late.context["form"].errors)
    assert late.context["form"]["clinical_history"].value() == "Changing pigmented lesion."
    moved = client.get(page("accession", order), follow=True)
    assert moved.redirect_chain[0][0] == page("detail", order)
    assert f"{order.number} is closed" in moved.content.decode()
    with pytest.raises(ValidationError, match="Nothing was saved"):
        accession(order)
    assert not Case.objects.exists()

    reopen(closing)
    assert client.get(page("accession", order)).status_code == 200
    assert OrderAccession.objects.get(case_id=accession(order).pk).order == order


def test_reopening_keeps_the_closing_and_the_practice_reads_the_order_as_before(
    client, keeper, orderer, submit, close
):
    order = submit()
    client.force_login(orderer)
    address = reverse("portal:order", args=[order.number])
    before = order_shown(client.get(address))
    assert "Download requisition" in before and "Not accessioned" in before
    closing = close(order)
    client.force_login(keeper)
    form = client.get(page("reopen", order))
    assert REASON in main(form)
    empty = client.post(page("reopen", order), {"seen": closing.pk, "reason": " "})
    assert empty.context["form"].errors["reason"]
    typed = {"seen": form.context["form"]["seen"].value(), "reason": "The specimens arrived."}
    assert client.post(page("reopen", order), typed).url == page("detail", order)
    shown = main(client.get(page("detail", order)))
    assert shown.index(REASON) < shown.index("The specimens arrived.")
    assert "Not accessioned" in shown and page("close", order) in shown
    event = AuditEvent.objects.get(action="portal_order.reopened")
    assert (event.actor, event.reason) == (keeper, "The specimens arrived.")
    assert event.before == {"closing": closing.pk, "outcome": "withdrawn"}
    assert event.after == {"number": order.number}
    # Sent again, or reopened by someone else meanwhile.
    again = client.post(page("reopen", order), typed)
    assert f"reopened {order.number}" in str(again.context["form"].errors)
    moved = client.get(page("reopen", order), follow=True)
    assert moved.redirect_chain[0][0] == page("detail", order)
    assert f"{order.number} is not closed" in moved.content.decode()
    assert OrderReopening.objects.count() == 1
    client.force_login(orderer)
    assert order_shown(client.get(address)) == before


def test_a_form_opened_before_the_order_was_closed_and_reopened_is_refused(
    client, keeper, submit, close, reopen
):
    order = submit()
    client.force_login(keeper)
    seen = client.get(page("close", order)).context["form"]["seen"].value() or ""
    closing = close(order)
    typed = {"seen": seen, "outcome": "withdrawn", "reason": "Typed earlier."}
    taken = client.post(page("close", order), typed)
    assert f"closed {order.number}" in str(taken.context["form"].errors)
    assert client.get(page("close", order)).url == page("detail", order)
    reopen(closing)
    stale = client.post(page("close", order), typed)
    assert "was closed and reopened" in str(stale.context["form"].errors)
    assert "Typed earlier." in main(stale)
    fresh = client.get(page("close", order)).context["form"]["seen"].value()
    assert fresh == closing.pk
    assert client.post(page("close", order), typed | {"seen": fresh}).status_code == 302
    assert OrderClosing.objects.filter(order=order).count() == 2


def test_an_order_of_a_deactivated_organization_is_closed_and_reopened(
    client, viewer, submit, clinic, close, reopen
):
    order = submit()
    type(clinic).objects.filter(pk=clinic.pk).update(is_active=False)
    closing = close(order)
    reopen(closing)
    client.force_login(viewer)
    refused = client.get(page("accession", order), follow=True)
    assert "is deactivated" in refused.content.decode()


def test_a_replacement_can_be_closed_later_and_stays_named(client, keeper, pair, submit, close):
    order, corrected = pair
    close(order, replacement=corrected)
    close(corrected, replacement=submit())
    client.force_login(keeper)
    assert page("detail", corrected) in main(client.get(page("detail", order)))


# --- At once ------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_orders_closed_at_once_never_name_each_other(pair, close, make_user):
    order, corrected = pair
    other = make_user("colleague", "client_services")
    saved, refused = split(
        at_once(
            lambda: close(order, replacement=corrected),
            lambda: close(corrected, actor=other, replacement=order),
        )
    )
    assert len(saved) == len(refused) == 1
    assert f"{saved[0].order.number} is closed" in str(refused[0])
    assert OrderClosing.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_change_waits_for_the_one_before_it_and_then_reads_it(
    pair, submit, accession, close, reopen, make_user
):
    """Each pair of changes overlaps: the second holds still until the first commits."""
    other = make_user("colleague", "client_services")
    order, corrected = pair
    closed = close(submit())
    taken = submit()
    for first, second, message in (
        (
            lambda: close(order, replacement=corrected),
            lambda: close(corrected, actor=other, replacement=order),
            f"{order.number} is closed",
        ),
        (lambda: close(corrected), lambda: accession(corrected), f"closed {corrected.number}"),
        (lambda: accession(taken), lambda: close(taken, actor=other), "already has case|has case"),
        (lambda: reopen(closed), lambda: reopen(closed, actor=other), "reopened"),
    ):
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                first()
                late = waiting(pool, second)
            with pytest.raises(ValidationError, match=message):
                late.result(timeout=10)
    assert OrderClosing.objects.count() == 3 and Case.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_one_of_two_people_closes_or_accessions_an_order(submit, accession, close, make_user):
    other = make_user("colleague", "client_services")
    first, second = submit(), submit()
    saved, refused = split(at_once(lambda: close(first), lambda: close(first, actor=other)))
    assert len(saved) == len(refused) == 1 and "Nothing was saved" in str(refused[0])
    assert OrderClosing.objects.count() == 1

    saved, refused = split(at_once(lambda: close(second), lambda: accession(second)))
    assert len(saved) == len(refused) == 1 and "Nothing was saved" in str(refused[0])
    closed = OrderClosing.objects.filter(order=second).count()
    assert closed + Case.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_one_of_two_people_reopens_an_order(submit, close, reopen, make_user):
    closing = close(submit())
    other = make_user("colleague", "client_services")
    saved, refused = split(at_once(lambda: reopen(closing), lambda: reopen(closing, actor=other)))
    assert len(saved) == len(refused) == 1 and "Nothing was saved" in str(refused[0])
    assert OrderReopening.objects.count() == 1


# --- What the lists and the practice see --------------------------------------------------------


def test_each_order_is_under_one_choice_of_the_case_filter(
    client, keeper, submit, accession, close
):
    waiting_order, taken, closed = submit(), submit(), submit()
    accession(taken)
    close(closed)
    client.force_login(keeper)
    for choice, expected in (("none", waiting_order), ("some", taken), ("closed", closed)):
        found = client.get(reverse("portal_orders:list"), {"case": choice})
        assert [row.number for row in found.context["page_obj"]] == [expected.number], choice
    assert "Withdrawn" in main(found)


def test_the_lists_take_the_same_queries_for_one_closed_order_or_forty(
    client, keeper, orderer, submit, close
):
    target = submit()
    close(submit(), replacement=target)
    addresses = ((keeper, "portal_orders:list"), (orderer, "portal:orders"))

    def counts():
        found = []
        for user, name in addresses:
            client.force_login(user)
            client.get(reverse(name), {"per_page": 50})
            with CaptureQueriesContext(connection) as queries:
                assert client.get(reverse(name), {"per_page": 50}).status_code == 200
            found.append(len(queries))
        return found

    before = counts()
    for _ in range(39):
        close(submit(), replacement=target)
    assert counts() == before


def test_the_practice_sees_that_and_when_but_not_why(
    client, orderer, keeper, pair, submit, close, viewer, renderer, lab
):
    (order, corrected), withdrawn = pair, submit()
    close(order, replacement=corrected)
    close(withdrawn)
    day = timezone.localtime(OrderClosing.objects.first().closed_at).strftime("%Y-%m-%d")
    client.force_login(orderer)
    listed = re.sub(r"<[^>]+>", "", main(client.get(reverse("portal:orders"))))
    assert f"Replaced {day}" in listed and f"Withdrawn {day}" in listed
    for closed, label in ((order, "Replaced"), (withdrawn, "Withdrawn")):
        shown = main(client.get(reverse("portal:order", args=[closed.number])))
        requisition = reverse("portal:order-requisition", args=[closed.number])
        assert f"{label} {day}" in re.sub(r"<[^>]+>", "", shown)
        for text in ("Not accessioned", "Print the requisition", requisition, REASON, "keeper"):
            assert text not in shown, text
        assert client.get(requisition).status_code == 404
    opened = reverse("portal:order", args=[corrected.number])
    shown = client.get(reverse("portal:order", args=[order.number]))
    assert opened in main(shown)
    client.force_login(viewer)
    assert client.get(page("requisition", order))["Content-Type"] == "application/pdf"


def test_the_replacement_is_named_only_to_an_account_that_may_open_it(
    client, orderer, submit, north, south, close
):
    order, corrected = submit(), submit(site=south.pk)
    close(order, replacement=corrected)
    access = PortalAccess.objects.get(user=orderer)
    PortalAccess.objects.filter(pk=access.pk).update(whole_organization=False)
    access.sites.add(north)
    client.force_login(orderer)
    shown = client.get(reverse("portal:order", args=[order.number]))
    assert shown.status_code == 200 and "Replaced" in main(shown)
    assert corrected.number not in shown.content.decode()


def test_no_patients_activity_report_names_a_closing(reader, submit, close, reopen):
    reopen(close(submit()))
    listed = entries(reader)
    for event in AuditEvent.objects.filter(
        action__in=("portal_order.closed", "portal_order.reopened")
    ):
        entry = listed[("change", str(event.pk))]
        assert entry["case_id"] is None and entry["patient"] is None


# --- The database -------------------------------------------------------------------------------


def test_the_database_keeps_closings_and_refuses_what_the_service_refuses(
    submit, accession, close, reopen, keeper, viewer, make_user, hospital, hale
):
    from .conftest import link

    order, other, taken, closed, again = (submit() for _ in range(5))
    link(hale, hospital)
    account = make_user("other-orderer", client=hospital)
    PortalAccess.objects.create(
        user=account, client=hospital, whole_organization=True, ordering_clinician=hale
    )
    foreign = submit(actor=account, site=None)
    accession(taken)
    plain = accession(taken, portal_order=None)
    closing, ended = close(closed), close(again)
    reopening = reopen(ended)

    def insert(**values):
        row = {"order": order, "outcome": "withdrawn", "reason": "x", "closed_by": keeper}
        return lambda: OrderClosing.objects.create(**row | values)

    for change in (
        insert(order=taken),
        insert(order=closed),
        insert(reason=" \n"),
        insert(outcome="replaced"),
        insert(replacement=other),
        insert(outcome="lost"),
        *(
            insert(outcome="replaced", replacement=replacement)
            for replacement in (order, foreign, closed)
        ),
        lambda: OrderAccession.objects.create(
            order=closed, case_id=plain.pk, accessioned_by=viewer
        ),
        lambda: OrderReopening.objects.create(closing=ended, reason="x", reopened_by=keeper),
        lambda: OrderReopening.objects.create(closing=closing, reason=" ", reopened_by=keeper),
        lambda: OrderClosing.objects.filter(pk=closing.pk).update(reason="Another reason."),
        lambda: OrderClosing.objects.filter(pk=closing.pk).delete(),
        lambda: OrderReopening.objects.filter(pk=reopening.pk).update(reason="Another reason."),
        lambda: OrderReopening.objects.filter(pk=reopening.pk).delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    assert OrderClosing.objects.count() == 2 and OrderReopening.objects.count() == 1
    insert(outcome="replaced", replacement=other)()


def test_the_rules_are_unapplied_only_while_no_order_was_closed(submit, close):
    rules = import_module("portal_orders.migrations.0006_order_closing_rules")
    with connection.cursor() as cursor:
        cursor.execute(rules.REVERSE_GUARD + rules.DROP)
        cursor.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", [ACCESSION_RULE])
        assert "orderclosing" not in cursor.fetchone()[0]
        cursor.execute(rules.CREATE)
        cursor.execute("SELECT prosrc FROM pg_proc WHERE proname = %s", [ACCESSION_RULE])
        assert "orderclosing" in cursor.fetchone()[0]
        close(submit())
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
            cursor.execute(rules.REVERSE_GUARD)
