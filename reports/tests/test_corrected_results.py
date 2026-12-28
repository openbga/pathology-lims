"""The list of signed clinical cases with a corrected result that waits for an amendment, and the
dashboard figure that counts it. Synthetic data only."""

import re
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.models import Case
from cases.services import accession_case
from catalog.models import Priority
from clinical import services
from clinical.models import ClinicalResultReview
from clinical.results import Limit
from clinical.tests.test_orders import place
from clinical.tests.test_results import record, without
from reports import clinical_fields
from reports.amendment_queues import corrected_results
from reports.dashboard import CORRECTED_RESULTS
from reports.models import ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, review
from reports.tests.conftest import PASSWORD, grant_sign_out, sign
from reports.tests.test_amendment_queues import assert_no_documents, figure
from reports.tests.test_clinical_corrections import COUNT, PROTEIN
from reports.tests.test_clinical_corrections import correct as correct
from reports.tests.test_clinical_corrections import signed as signed
from reports.tests.test_delivery_pages import assert_private, html, noted, url
from reports.tests.test_delivery_queue import listed

pytestmark = pytest.mark.django_db


@pytest.fixture
def waits(client):
    """The list and the figure agree on this reader's rows: (number, tests waiting), in order."""

    def check(reader, *expected, since=None):
        client.force_login(reader)
        item = figure(client, CORRECTED_RESULTS)
        rows = list(listed(client, item["url"]))
        assert [(row["number"], row["waiting"]) for row in rows] == list(expected)
        assert item["count"] == len(expected)
        assert item["oldest_at"] == (rows[0]["since"] if rows else None)
        if since is not None:
            assert rows[0]["since"] == since

    return check


def reviewed_at(order, sequence):
    return ClinicalResultReview.objects.get(
        result__order=order, result__sequence=sequence
    ).reviewed_at


def correct_and_review(recorder, reviewer, order, *values, expected=1, **more):
    made = record(recorder, order, *values, expected=expected, why=WHY, **more)
    review(reviewer, order, result=expected + 1)
    return made


# --- When a case waits ----------------------------------------------------------------------------


def test_a_case_waits_from_the_review_until_an_amendment_gives_the_result(
    waits, signer, viewer_signer, reviewer, case, signed, correct, ordered
):
    waits(signer)
    made = correct("Negative", reviewed=False)
    waits(signer)
    review(reviewer, ordered[1], result=2)
    since = reviewed_at(ordered[1], 2)
    # Nobody is assigned to the case: every pathologist who can amend it has the same row.
    for reader in (signer, viewer_signer):
        waits(reader, (signed.number, 1), since=since)
    # A draft that chooses the result changes nothing yet, and neither does an addendum.
    saved(viewer_signer, case, signed, reason=WHY, values=[(PROTEIN, str(made.pk))])
    added = addendum(signer, case, signed, text="Synthetic note.")
    waits(signer, (signed.number, 1), since=since)
    # An amendment that leaves the result out is the report to amend from now on, also when it
    # replaces an addendum.
    second = amendment(signer, case, added)
    waits(signer, (second.number, 1), since=since)
    addendum(signer, case, second, text="Another note.")
    waits(signer, (second.number, 1), since=since)
    amendment(signer, case, second, reason=WHY, values=[(PROTEIN, str(made.pk))])
    for reader in (signer, viewer_signer):
        waits(reader)


def test_the_latest_result_decides(waits, signer, reviewer, signed, correct, ordered):
    correct("Negative")
    waits(signer, (signed.number, 1), since=reviewed_at(ordered[1], 2))
    # Corrected again: the earlier review no longer counts, and the wait starts anew.
    correct("1+", reviewed=False)
    waits(signer)
    review(reviewer, ordered[1], result=3)
    waits(signer, (signed.number, 1), since=reviewed_at(ordered[1], 3))
    # Back to what the report gives: nothing to amend.
    correct("Trace", reviewed=False)
    waits(signer)
    review(reviewer, ordered[1], result=4)
    waits(signer)


def test_each_corrected_test_counts_until_the_last_is_amended(
    waits, signer, recorder, reviewer, case, signed, correct, ordered
):
    protein = correct("Negative")
    count = correct_and_review(recorder, reviewer, ordered[0], Decimal("114.5"), "None", "")
    waits(signer, (signed.number, 2), since=reviewed_at(ordered[1], 2))
    second = amendment(signer, case, signed, reason=WHY, values=[(PROTEIN, str(protein.pk))])
    waits(signer, (second.number, 1), since=reviewed_at(ordered[0], 2))
    third = amendment(signer, case, second, reason=WHY, values=[(COUNT, str(count.pk))])
    waits(signer)
    # Wrong once more after the amendment that corrected it.
    correct("Trace")
    waits(signer, (third.number, 1), since=reviewed_at(ordered[1], 3))


def test_a_result_corrected_before_the_report_was_signed_does_not_wait(
    waits, signer, recorder, reviewer, case, ready, ordered, synthetic_pdf
):
    correct_and_review(recorder, reviewer, ordered[1], "Negative")
    waits(signer)
    version = sign(signer, case)
    waits(signer)
    correct_and_review(recorder, reviewer, ordered[1], "Trace", expected=2)
    waits(signer, (version.number, 1))


def test_a_test_cancelled_and_ordered_again_is_compared_by_its_standing_order(
    waits, accessioner, signer, recorder, reviewer, case, ready, ordered, parts, protein,
    synthetic_pdf,
):  # fmt: skip
    correct_and_review(recorder, reviewer, ordered[1], "Negative")
    services.cancel_order(
        actor=accessioner, case_id=case.pk, order_id=ordered[1].pk, reason=WHY, result=2
    )
    (again,) = place(accessioner, parts[1], protein)
    record(recorder, again, "Trace")
    review(reviewer, again)
    version = sign(signer, case)
    waits(signer)
    correct_and_review(recorder, reviewer, again, "1+")
    waits(signer, (version.number, 1), since=reviewed_at(again, 2))


def test_the_same_test_on_two_specimens_is_compared_with_its_own(
    waits, accessioner, signer, recorder, reviewer, case, parts, protein, lab, synthetic_pdf
):
    first, second = (place(accessioner, part, protein)[0] for part in parts)
    for order, value in ((first, "Trace"), (second, "Negative")):
        record(recorder, order, value)
        review(reviewer, order)
    version = sign(signer, case)
    # What the report gives for specimen A is still a wrong result for specimen B.
    correct_and_review(recorder, reviewer, second, "Trace")
    waits(signer, (version.number, 1), since=reviewed_at(second, 2))
    correct_and_review(recorder, reviewer, second, "Negative", expected=2)
    waits(signer)


def test_two_tests_on_one_specimen_are_each_compared_with_their_own(
    waits, accessioner, signer, recorder, reviewer, case, parts, count, protein, lab, synthetic_pdf
):
    counted, tested = place(accessioner, parts[0], count, protein)
    (other,) = place(accessioner, parts[1], protein)
    if counted.test_id != count.pk:
        counted, tested = tested, counted
    record(recorder, counted, Decimal("141.5"), "None", "")
    record(recorder, tested, "Trace")
    record(recorder, other, "Trace")
    for order in (counted, tested, other):
        review(reviewer, order)
    version = sign(signer, case)
    correct_and_review(recorder, reviewer, tested, "Negative")
    waits(signer, (version.number, 1), since=reviewed_at(tested, 2))
    correct_and_review(recorder, reviewer, tested, "Trace", expected=2)
    waits(signer)


NOTHING = (None, "", "")


@pytest.mark.parametrize(
    ("values", "missing", "differs"),
    [
        ((Decimal("141.5"), "None", ""), (), False),
        ((Decimal("141.50"), "None", ""), (), False),
        ((Decimal("141.4"), "None", ""), (), True),
        ((Limit("<", Decimal("141.5")), "None", ""), (), True),
        ((Limit(">", Decimal("141.5")), "None", ""), (), True),
        ((Decimal("141.5"), "Present", ""), (), True),
        ((Decimal("141.5"), "None", 'Invented "note" \\ é'), (), True),
        (NOTHING, ("HGB", "CLOT", "NOTE"), True),
    ],
)
def test_the_list_compares_a_result_as_the_case_page_does(
    signer, recorder, reviewer, case, signed, ordered, values, missing, differs
):
    correct_and_review(recorder, reviewer, ordered[0], Decimal(9), "Present", "Another value")
    assert corrected_results(signer).exists()
    more = without(ordered[0], *missing) if missing else {}
    correct_and_review(recorder, reviewer, ordered[0], *values, expected=2, **more)
    assert (clinical_fields.unreported(case.pk) == {ordered[0].pk}) == differs
    assert corrected_results(signer).exists() == differs


# --- Who reads it, and what it shows --------------------------------------------------------------


def test_only_pathologists_who_can_amend_read_the_list(
    client,
    signer,
    viewer_signer,
    recorder,
    reviewer,
    supervisor,
    make_user,
    clinic,
    signed,
    correct,
):
    correct("Negative")
    route = url("corrected_results")
    assert client.get(route).status_code == 302
    pathologist = make_user("reader", "pathologist")
    admin = grant_sign_out(make_user("power", "admin", is_superuser=True))
    portal = make_user("portal", "supervisor", client=clinic)
    for user in (portal, recorder, reviewer, supervisor, admin, pathologist, signer, viewer_signer):
        client.force_login(user)
        allowed = user in (signer, viewer_signer)
        response = client.get(route)
        assert response.status_code == (200 if allowed else 403), user
        assert not noted(response).exists()
        assert client.post(route).status_code in ((405,) if allowed else (403, 405))
        if user in (admin, pathologist, signer):
            assert (route in html(client.get(reverse("signout:worklist")))) == allowed
            board = client.get(reverse("dashboard"), {"role": "pathologist"})
            shown = {item["key"] for item in board.context["figures"]}
            assert (CORRECTED_RESULTS.key in shown) == allowed
            assert not any(row["key"] == CORRECTED_RESULTS.key for row in board.context["absent"])
    signer.user_permissions.clear()
    client.force_login(signer)
    assert client.get(route).status_code == 403


def test_the_row_opens_the_amendment_and_shows_no_result_or_reason(
    client, signer, case, signed, correct
):
    made = correct("Zz-invented value")
    client.force_login(signer)
    with CaptureQueriesContext(connection) as queries:
        assert figure(client, CORRECTED_RESULTS)["count"] == 1
        response = client.get(url("corrected_results"))
    # The database compares the signed document with the values and answers with neither.
    assert_no_documents(queries)
    assert not any("clinical_clinicalresultvalue" in query["sql"] for query in queries)
    for row in response.context["page_obj"]:
        assert set(row) == {"number", "waiting", "since", "priority_name", "demonstration"}
    assert_private(response)
    text = html(response)
    for hidden in ("Zz-invented value", "Trace", WHY, "Protein"):
        assert hidden not in text
    amend = url("amend", signed.number)
    assert re.search(rf'<a class="vr-row-link" href="{re.escape(amend)}">{signed.number}</a>', text)
    client.post(amend, {"category": "", "reason": ""})
    saved(signer, case, signed, reason=WHY, values=[(PROTEIN, str(made.pk))])
    assert "Zz-invented value" in html(client.get(amend))


# --- Many cases -----------------------------------------------------------------------------------


def test_the_dashboard_and_the_list_use_fixed_queries_for_one_or_forty_cases(
    client,
    settings,
    synthetic_pdf,
    accessioner,
    recorder,
    reviewer,
    signer,
    clinical_args,
    protein,
    routine,
    lab,
):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    signer.set_password(PASSWORD)
    signer.save(update_fields=["password"])
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=routine.position - 1)

    def issue(**extra):
        cache.clear()  # independent signatures in this batch of synthetic cases
        args = clinical_args(**extra)
        args["parts"] = args["parts"][:1]
        case = Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)
        (order,) = place(accessioner, case.parts.get(), protein)
        record(recorder, order, "Trace")
        review(reviewer, order)
        version = ReportVersion.objects.get(pk=sign(signer, case).pk)
        correct_and_review(recorder, reviewer, order, "Negative")
        return version, order

    first, order = issue(priority=urgent, demonstration=True)
    client.force_login(signer)

    def measure(expected):
        figure(client, CORRECTED_RESULTS)
        with CaptureQueriesContext(connection) as board:
            item = figure(client, CORRECTED_RESULTS)
        assert item["count"] == expected and item["oldest_at"] == reviewed_at(order, 2)
        assert item["ahead"] == item["demonstration"] == 1
        with CaptureQueriesContext(connection) as rows:
            page = listed(client, item["url"])
        assert page.paginator.count == expected and len(page) == min(25, expected)
        assert page[0]["number"] == first.number and page[0]["demonstration"]
        assert [row["number"] for row in listed(client, item["ahead_url"])] == [first.number]
        return len(board), len(rows)

    one = measure(1)
    for _ in range(39):
        issue()
    assert measure(40) == one
    base = url("corrected_results")
    assert len(listed(client, base + "?page=2")) == 15
    assert listed(client, base + "?q=" + first.number).paginator.count == 1
    assert not listed(client, base + "?q=Negative")
    assert not listed(client, base + "?ahead=wrong")
    assert listed(client, base + "?sort=priority")[0]["number"] == first.number
