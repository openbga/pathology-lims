"""Flags on clinical results that need a call, the calls that answer them, who may do either, and
what the database refuses whatever writes it. Synthetic data only."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import RECORD_RESULTS_CAPABILITY
from cases.models import Case
from cases.tests.test_correction_services import cancel as cancel_case
from cases.tests.test_correction_services import correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from clinical import selectors as clinical_selectors
from clinical.tests.conftest import allow_results
from clinical.tests.test_orders import place
from clinical.tests.test_results import record
from clinical.tests.test_returns import confirm, send_back
from reports import call_selectors as read
from reports import calls
from reports.call_models import CallEntry
from reports.call_queue import ROUTE, Scope, outstanding_cases, queue_scopes
from reports.dashboard import (
    ALL_OUTSTANDING_FINDINGS,
    CLINICAL_OUTSTANDING_FINDINGS,
    MY_OUTSTANDING_FINDINGS,
)
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, cancel_with_result, review
from reports.tests.conftest import sign
from reports.tests.test_amendment_queues import figure
from reports.tests.test_call_database import data, insert, valid
from reports.tests.test_call_history import (
    REASON,
    events,
    outstanding,
    raising,
    recording,
    retracting,
    voiding,
)
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_delivery_pages import assert_private, noted, seen, url
from reports.tests.test_delivery_pages import html as whole_page
from reports.tests.test_review_round1_storage import migrate, restore_release
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case

pytestmark = pytest.mark.django_db
VALUE = "987.6"


def html(page):
    """The page itself, without the Help drawer, which explains the same words."""
    return whole_page(page).partition('id="main"')[2].partition("</main>")[0]


def flagging(actor, case, result):
    return {
        "actor": actor,
        "case_id": case.pk,
        "result_id": result.pk,
        "seen": read.call_review(actor, case.pk, "flag").seen,
    }


def flag(actor, case, result):
    return calls.flag_result(**flagging(actor, case, result))


def offered(actor, case):
    return [row["pk"] for row in read.call_review(actor, case.pk, "flag").results]


@pytest.fixture
def result(recorder, ordered):
    """The count of specimen A, recorded and not reviewed."""
    return record(recorder, ordered[0], Decimal(VALUE), "None", "")


# --- Who ------------------------------------------------------------------------------------------


def test_recorders_reviewers_and_signers_flag_an_unreviewed_result_without_its_value(
    case, result, recorder, reviewer, signer, accessioner, supervisor, pathologist, billing,
    make_user, reason,
):  # fmt: skip
    raised(accessioner, case, reason)  # an open hold does not stop a flag
    for user in (accessioner, supervisor, pathologist, billing, make_user("adm", "admin")):
        assert not read.can_flag_result(user)
        with pytest.raises(PermissionDenied):
            read.call_review(user, case.pk, "flag")
        with pytest.raises(PermissionDenied):
            calls.flag_result(actor=user, case_id=case.pk, result_id=result.pk, seen="0" * 64)
    for user in (recorder, reviewer, signer):
        made = flag(user, case, result)
        assert made.clinical_result == result and made.recorded_by == user
        assert made.description == "Cell count (CNT), specimen A"
        audit = events().get(after__entry=made.pk)
        assert audit.action == "case.finding_raised" and audit.after == {
            "entry": made.pk,
            "supersedes": None,
            "description": made.description,
            "clinical_result": result.pk,
        }
        assert outstanding(accessioner, case) == {made.pk}
        # Only these accounts retract it. Whoever reads the log sees it.
        for other in (pathologist, supervisor):
            _, (*_, row) = read.call_history(other, case.pk)
            assert row["outstanding"] and not row["can_retract"]
            with pytest.raises((PermissionDenied, CallEntry.DoesNotExist)):
                read.call_review(other, case.pk, "retract", made.pk)
        calls.retract_finding(**retracting(user, made))
    assert not outstanding(accessioner, case)


def test_a_portal_a_former_holder_and_an_inactive_account_are_refused(
    case, result, recorder, clinic, make_user
):
    ready = flagging(recorder, case, result)
    portal = allow_results(make_user("portal", "histotechnologist", client=clinic))
    inactive = allow_results(make_user("gone", "histotechnologist", is_active=False))
    no_role = allow_results(make_user("no-role"))
    for user in (portal, inactive, no_role):
        assert not read.can_flag_result(user) and not read.can_log(user, clinical=True)
    capability = Permission.objects.get(codename=RECORD_RESULTS_CAPABILITY)
    CapabilityEnd.objects.create(user=recorder, permission=capability, ends_at=case.received_at)
    with pytest.raises(PermissionDenied):
        calls.flag_result(**ready)
    assert not CallEntry.objects.exists()


def test_result_staff_have_the_log_of_clinical_cases_only(
    client, case, result, recorder, reviewer, histotechnologist, another_case, recipient
):
    assert not read.can_log(recorder) and read.can_log(recorder, clinical=True)
    assert not read.can_log(histotechnologist, clinical=True)
    for user in (recorder, reviewer):
        client.force_login(user)
        assert_private(client.get(url("call_log", case.pk)))
        for route in ("call_log", "call_record", "finding_flag_result", "finding_raise"):
            assert client.get(url(route, another_case.pk)).status_code in (403, 404)
        with pytest.raises(Case.DoesNotExist):
            read.call_history(user, another_case.pk)
        lookup = reverse("lookup", args=["call-contacts"])
        assert client.post(lookup, {"case": another_case.pk}).status_code == 404
        found = client.post(lookup, {"case": case.pk}).json()["results"]
        assert [row["value"] for row in found] == [str(recipient.pk)]
        for shown, listed in ((case, True), (another_case, False)):
            page = html(client.get(reverse("cases:detail", args=[shown.pk])))
            assert (url("call_log", shown.pk) in page) == listed
    client.force_login(histotechnologist)
    assert client.get(url("call_log", case.pk)).status_code == 403


# --- What -----------------------------------------------------------------------------------------


def test_only_the_latest_result_of_a_standing_order_is_flagged_and_once(
    case, result, ordered, recorder, reviewer, accessioner, supervisor, parts, protein, reason
):
    trace = record(recorder, ordered[1], "Trace")
    assert offered(recorder, case) == [result.pk, trace.pk]
    first = flag(recorder, case, result)
    assert offered(reviewer, case) == [trace.pk]
    with pytest.raises(ValidationError, match="no current flag"):
        flag(reviewer, case, result)
    corrected = record(recorder, ordered[0], Decimal("98.7"), "None", "", expected=1, why=WHY)
    assert offered(recorder, case) == [corrected.pk, trace.pk]
    # The flag stays with the result it is about, and the log says there is a later one.
    _, (row,) = read.call_history(recorder, case.pk)
    assert row["outstanding"] and row["later_result"]
    second = flag(recorder, case, corrected)
    assert outstanding(recorder, case) == {first.pk, second.pk}
    cancel_with_result(accessioner, ordered[1])
    assert offered(recorder, case) == []
    # Neither rejecting the specimen nor cancelling the order answers a flag.
    (another,) = place(accessioner, parts[0], protein)
    late = record(recorder, another, "Trace")
    assert offered(recorder, case) == [late.pk]
    issue = raised(accessioner, case, reason, part=parts[0], specimen_failure=True)
    decided(supervisor, issue, "reject", reviewed_material=True)
    assert offered(recorder, case) == []
    assert outstanding(recorder, case) == {first.pk, second.pk}
    cancel_case(supervisor, case)
    with pytest.raises(Case.DoesNotExist):
        read.call_review(recorder, case.pk, "flag")
    history, rows = read.call_history(recorder, case.pk)
    assert not history["can_flag_result"] and not any(row["outstanding"] for row in rows)


def test_a_return_and_its_answer_leave_the_flag_as_it_is(case, result, ordered, recorder, reviewer):
    made = flag(recorder, case, result)
    send_back(reviewer, ordered[0])
    assert outstanding(recorder, case) == {made.pk}
    confirm(recorder, ordered[0])
    assert outstanding(recorder, case) == {made.pk}
    assert CallEntry.objects.get().clinical_result == result


def test_a_result_corrected_after_the_form_opened_is_not_flagged(case, result, ordered, recorder):
    opened = flagging(recorder, case, result)
    record(recorder, ordered[0], Decimal("98.7"), "None", "", expected=1, why=WHY)
    with pytest.raises(ValidationError, match="out of date"):
        calls.flag_result(**opened)
    assert not CallEntry.objects.exists()


def test_a_call_after_the_flag_answers_it_and_voiding_the_last_one_does_not(
    case, result, recorder, reviewer, accessioner, recipient, signer, synthetic_pdf, ordered
):
    made = flag(recorder, case, result)
    with pytest.raises(ValidationError, match="at or after the finding was flagged"):
        calls.record_call(
            **recording(recorder, case, recipient, flag=made, occurred_at=case.received_at)
        )
    call = calls.record_call(**recording(recorder, case, recipient, flag=made))
    assert call.finding == made and not outstanding(recorder, case)
    assert read.result_flags(case.pk) == {result.pk: True}
    fixed = calls.record_call(**recording(reviewer, case, recipient, prior=call, read_back=True))
    calls.void_call(**voiding(recorder, fixed))
    assert outstanding(recorder, case) == {made.pk}
    assert read.result_flags(case.pk) == {result.pk: False}
    calls.record_call(**recording(accessioner, case, recipient, flag=made))
    assert not outstanding(recorder, case)
    # A signed case takes flags and calls too, and does not lose them.
    review(reviewer, ordered[0])
    trace = record(recorder, ordered[1], "Trace")
    review(reviewer, ordered[1])
    sign(signer, case)
    later = flag(reviewer, case, trace)
    assert later.latest_issue_id and outstanding(recorder, case) == {later.pk}
    calls.record_call(**recording(reviewer, case, recipient, flag=later))
    assert not outstanding(recorder, case)


def test_flags_in_words_keep_their_rules(case, ready, recorder, signer, pathologist, synthetic_pdf):
    for user in (recorder, signer, pathologist):
        with pytest.raises(PermissionDenied):
            read.call_review(user, case.pk, "raise")
    sign(signer, case)
    words = calls.raise_finding(**raising(pathologist, case))
    with pytest.raises(PermissionDenied):
        read.call_review(recorder, case.pk, "raise")
    with pytest.raises(CallEntry.DoesNotExist):
        read.call_review(recorder, case.pk, "retract", words.pk)
    calls.retract_finding(**retracting(pathologist, words))


@pytest.mark.parametrize("moved", [True, False])
def test_after_a_change_of_patient_or_site_a_flag_is_only_retracted_then_made_again(
    case, result, recorder, supervisor, patient, other_patient, clinic_site, recipient, moved
):
    made = flag(recorder, case, result)
    if moved:
        move(supervisor, case, patient, other_patient)
    else:
        correct(supervisor, case, details={"site": clinic_site.pk})
    now = Case.objects.get(pk=case.pk)
    assert outstanding(recorder, now) == {made.pk}
    assert not read.call_review(recorder, now.pk, "record").findings
    assert offered(recorder, now) == []
    calls.retract_finding(**retracting(recorder, made))
    again = flag(recorder, now, result)
    calls.record_call(**recording(recorder, now, flag=again, contact_id=recipient.pk))
    assert not outstanding(recorder, now)


# --- The list and the figure ----------------------------------------------------------------------


def test_the_list_and_the_figure_count_every_clinical_case_with_an_unanswered_flag(
    client, case, result, ordered, recorder, reviewer, signer, supervisor, pathologist, recipient,
    another_case,
):  # fmt: skip
    assign_case(actor=supervisor, case_id=another_case.pk, pathologist=signer.pk, seen=None)
    surgical = calls.raise_finding(**raising(signer, another_case))
    first = flag(recorder, case, result)
    flag(reviewer, case, record(recorder, ordered[1], "Trace"))
    assert queue_scopes(recorder) == queue_scopes(reviewer) == (Scope.CLINICAL,)
    assert queue_scopes(signer) == (Scope.MINE, Scope.CLINICAL)
    assert queue_scopes(supervisor) == (Scope.ALL,)
    assert queue_scopes(pathologist) == (Scope.MINE,)
    for user in (recorder, reviewer, signer):
        (row,) = outstanding_cases(user, Scope.CLINICAL).values("pk", "oldest_flagged_at")
        assert row == {"pk": case.pk, "oldest_flagged_at": first.recorded_at}
    assert set(outstanding_cases(supervisor, Scope.ALL).values_list("pk", flat=True)) == {
        case.pk,
        another_case.pk,
    }
    client.force_login(signer)
    item = figure(client, CLINICAL_OUTSTANDING_FINDINGS)
    assert item["count"] == 1 and item["oldest_at"] == first.recorded_at
    page = client.get(item["url"])
    assert [row["pk"] for row in page.context["page_obj"]] == [case.pk]
    for private in (VALUE, "Cell count", case.patient.number):
        assert private not in whole_page(page)
    assert figure(client, MY_OUTSTANDING_FINDINGS)["oldest_at"] == surgical.recorded_at
    calls.record_call(**recording(recorder, case, recipient, flag=first))
    assert figure(client, CLINICAL_OUTSTANDING_FINDINGS)["count"] == 1  # the second flag
    client.force_login(pathologist)
    keys = {item["key"] for item in client.get(reverse("dashboard")).context["figures"]}
    assert CLINICAL_OUTSTANDING_FINDINGS.key not in keys and MY_OUTSTANDING_FINDINGS.key in keys
    client.force_login(supervisor)
    assert figure(client, ALL_OUTSTANDING_FINDINGS)["count"] == 2
    for user in (pathologist, supervisor):
        client.force_login(user)
        assert client.get(reverse(ROUTE), {"scope": "clinical"}).status_code == 403


@pytest.mark.parametrize("route", ["clinical:work", "clinical:to-review"])
def test_the_clinical_lists_link_to_the_unanswered_flags(
    client, route, recorder, reviewer, signer, supervisor, pathologist
):
    link = reverse(ROUTE, query={"scope": "clinical"})
    for user, linked in (
        (recorder, True), (reviewer, True), (signer, True), (supervisor, False),
        (pathologist, False),
    ):  # fmt: skip
        client.force_login(user)
        assert (link in html(client.get(reverse(route)))) == linked
        assert client.get(link).status_code == (200 if linked else 403)


# --- Pages ----------------------------------------------------------------------------------------


def test_a_result_is_flagged_from_the_case_and_its_call_recorded(
    client, case, result, recorder, supervisor, histotechnologist, recipient
):
    detail = reverse("cases:detail", args=[case.pk])
    form = f"{url('finding_flag_result', case.pk)}?result={result.pk}"
    client.force_login(supervisor)
    assert form not in html(client.get(detail))
    client.force_login(recorder)
    assert form in html(client.get(detail))
    page = client.get(form)
    assert_private(page)
    assert noted(page).get().patient_at_read_id == case.patient_id
    assert VALUE not in whole_page(page)
    assert page.context["form"]["result_id"].value() == result.pk
    refused = client.post(form, {"seen": seen(page), "result_id": ""})
    assert refused.status_code == 200 and refused.context["form"].errors["result_id"]
    saved = client.post(form, {"seen": seen(page), "result_id": result.pk})
    assert saved.status_code == 302 and saved.url == url("call_log", case.pk)
    made = CallEntry.objects.get()
    log = html(client.get(saved.url))
    assert "Clinical result: Cell count (CNT), specimen A" in log and VALUE not in log
    assert "The flagged result was corrected" not in log
    assert "Flagged, no call recorded" in html(client.get(detail))
    assert form not in html(client.get(detail))
    empty = client.get(form)
    assert "No result to flag" in html(empty) and "Every test on this case" in html(empty)
    calls.record_call(**recording(recorder, case, recipient, flag=made))
    assert "Flagged, call recorded" in html(client.get(detail))
    # Staff without the log do not learn that a result was flagged.
    client.force_login(histotechnologist)
    assert "Flagged" not in html(client.get(detail))


def test_the_log_names_a_later_result_and_a_stale_form_saves_nothing(
    client, case, result, ordered, recorder, accessioner, histotechnologist, recipient
):
    client.force_login(recorder)
    form = url("finding_flag_result", case.pk)
    page = client.get(form)
    flag(recorder, case, result)
    record(recorder, ordered[0], Decimal("98.7"), "None", "", expected=1, why=WHY)
    stale = client.post(form, {"seen": seen(page), "result_id": result.pk})
    assert stale.status_code == 200 and "Nothing was saved" in html(stale)
    assert CallEntry.objects.count() == 1
    assert "The flagged result was corrected" in html(client.get(url("call_log", case.pk)))
    # The case says so too, for staff who read no results and so see no earlier ones.
    detail, waiting = reverse("cases:detail", args=[case.pk]), "Earlier result flagged, no call"
    for user in (recorder, accessioner):
        client.force_login(user)
        assert waiting in html(client.get(detail))
    client.force_login(accessioner)
    assert VALUE not in whole_page(client.get(detail))
    calls.record_call(**recording(accessioner, case, recipient, flag=CallEntry.objects.get()))
    assert waiting not in html(client.get(detail))
    client.force_login(histotechnologist)
    assert waiting not in html(client.get(detail))


def test_the_panel_offers_the_flag_until_the_order_or_case_is_closed(
    case, ready, ordered, recorder, accessioner, signer, supervisor, synthetic_pdf
):
    def to_flag(user):
        from cases.selectors import case_facts

        facts = case_facts(user, case.pk, records=True, clinical=True)
        panel = clinical_selectors.case_panel(user, facts)
        return [order.pk for part in panel["specimens"] for order in part.orders if order.to_flag]

    both = [order.pk for order in ordered]
    assert to_flag(recorder) == to_flag(signer) == both and to_flag(accessioner) == []
    cancel_with_result(accessioner, ordered[1])
    assert to_flag(recorder) == both[:1]
    sign(signer, case)
    assert to_flag(recorder) == both[:1]


# --- What the database refuses --------------------------------------------------------------------


STAFF = "Check the assignment, latest issue and staff"
RESULT = "Flag the latest result of an open order"


def refused(row, message, *changes):
    """Each change is refused by this rule, whatever writes the row."""
    for change in changes:
        with pytest.raises(IntegrityError, match=message), transaction.atomic():
            insert(row | change)


def by(user):
    return {"recorded_by_id": user.pk, "recorded_by_name": user.get_username()}


def at_the_end(entry, **changes):
    """This entry written again as the next one of its case."""
    now, last = timezone.now(), CallEntry.objects.filter(case_id=entry.case_id).latest("sequence")
    fresh = {"sequence": last.sequence + 1, "recorded_at": now}
    if "supersedes_id" not in changes:
        fresh |= {"first_sequence": last.sequence + 1, "first_recorded_at": now}
    return data(entry, **fresh, **changes)


def test_the_database_applies_the_rules_whatever_writes(
    case, result, ordered, recorder, reviewer, signer, accessioner, supervisor, pathologist,
    assistant, recipient, another_case, clinic, make_user,
):  # fmt: skip
    others = [by(user) for user in (accessioner, supervisor, pathologist, assistant)]
    trace = record(recorder, ordered[1], "Trace")
    made = flag(recorder, case, result)
    refused(at_the_end(made), RESULT, {})  # one current flag
    ended = at_the_end(
        made, kind="retracted", description="", reason=REASON, supersedes_id=made.pk,
        clinical_result_id=None,
    )  # fmt: skip
    for user in (recorder, reviewer, signer):
        valid(ended | by(user))
    refused(ended, STAFF, *others)
    refused(ended, RESULT, {"clinical_result_id": trace.pk})

    call = calls.record_call(**recording(recorder, case, recipient, flag=made))
    told = at_the_end(call)
    for user in (recorder, reviewer, signer, accessioner, supervisor, pathologist):
        valid(told | by(user))
    refused(told, STAFF, by(assistant))
    refused(told, RESULT, {"clinical_result_id": trace.pk})

    calls.retract_finding(**retracting(recorder, made))
    again = at_the_end(made)
    for user in (recorder, reviewer, signer):
        valid(again | by(user))
    refused(again, STAFF, *others, {"clinical_result_id": None})
    refused(
        again,
        RESULT,
        {"clinical_result_id": trace.pk},  # the text names another test
        {"description": f"{made.description}: {VALUE}"},
    )
    # A grant to a group counts. A portal account, an inactive one, one without a role and a
    # superuser without the grant do not.
    capability = Permission.objects.get(codename=RECORD_RESULTS_CAPABILITY)
    bench = make_user("group-grant", "histotechnologist")
    group = Group.objects.create(name="Example clinical bench")
    group.permissions.add(capability)
    bench.groups.add(group)
    assert read.can_flag_result(User.objects.get(pk=bench.pk))
    valid(again | by(bench))
    portal = allow_results(make_user("portal", "histotechnologist", client=clinic))
    inactive = allow_results(make_user("gone", "histotechnologist", is_active=False))
    no_role = allow_results(make_user("no-role"))
    superuser = make_user("site-owner", "histotechnologist", is_superuser=True)
    refused(again, STAFF, *(by(user) for user in (portal, inactive, no_role, superuser)))
    end = CapabilityEnd.objects.create(
        user=recorder, permission=capability, ends_at=case.received_at
    )
    refused(again, STAFF, {})
    refused(told | {"sequence": again["sequence"], "first_sequence": again["sequence"]}, STAFF, {})
    end.delete()
    record(recorder, ordered[0], Decimal("98.7"), "None", "", expected=1, why=WHY)
    refused(again, RESULT, {})

    # Neither the capabilities nor a result count on another kind of case.
    more = at_the_end(calls.record_call(**recording(accessioner, another_case, recipient)))
    valid(more)
    refused(more, STAFF, by(recorder), by(reviewer))
    other = {"case_id": another_case.pk, "patient_id": another_case.patient_id}
    refused(again | other | {"sequence": 2, "first_sequence": 2}, f"{STAFF}|{RESULT}", {})


def test_the_database_refuses_a_flag_on_a_cancelled_order_and_a_rejected_specimen(
    case, result, ordered, recorder, accessioner, supervisor, parts, reason
):
    flags = [flag(recorder, case, row) for row in (result, record(recorder, ordered[1], "Trace"))]
    for made in flags:
        calls.retract_finding(**retracting(recorder, made))
        valid(at_the_end(made))
    cancel_with_result(accessioner, ordered[0])
    issue = raised(accessioner, case, reason, part=parts[1], specimen_failure=True)
    decided(supervisor, issue, "reject", reviewed_material=True)
    for made in flags:
        refused(at_the_end(made), RESULT, {})


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_reversed_only_until_a_result_is_flagged(case, result, recorder):
    before, after = "0029_clinical_corrections", "0030_clinical_result_flags"
    with restore_release():
        migrate(("reports", before))
        migrate(("reports", after))
        flag(recorder, case, result)
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0030"):
            migrate(("reports", before))
        assert CallEntry.objects.get().clinical_result == result
