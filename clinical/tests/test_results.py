"""Recording a clinical test's result and correcting it: who may, what is refused, what is kept, and
what the database refuses whatever writes it. Synthetic data only."""

from datetime import timedelta
from decimal import Decimal
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from accounts.roles import CAPABILITIES, RECORD_RESULTS_CAPABILITY
from cases.services import accession_case
from cases.tests import issued
from catalog.clinical_models import ResultField
from catalog.clinical_tests import update_field
from clinical import results, services
from clinical.models import ClinicalResult, ClinicalResultValue
from clinical.results import Limit
from clinical.selectors import waiting_orders
from clinical.tests.conftest import allow_results
from clinical.tests.test_orders import WHY, cancel, database_refuses, place, refused
from core.models import AuditEvent
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db
SECRET = "Invented comment about the cells"
NO_RESULT = "Invented: the specimen was clotted."


def answers(order, *values):
    """The values in the order of the test's fields, by field id."""
    return {line["id"]: value for line, value in zip(order.ordered["fields"], values, strict=True)}


def record(actor, order, *values, expected=0, why="", **more):
    return results.record_result(
        actor=actor,
        case_id=order.part.case_id,
        order_id=order.pk,
        expected=expected,
        values=answers(order, *values),
        reason=why,
        **more,
    )


def without(order, *codes, why=NO_RESULT):
    """What record_result takes for the fields that have no result."""
    ids = [line["id"] for line in order.ordered["fields"] if line["code"] in codes]
    return {"not_given": ids, "not_given_reason": why}


def said(result):
    return [(row.number, row.text) for row in result.values.order_by("pk")]


@pytest.fixture
def order(accessioner, specimen, count):
    return place(accessioner, specimen, count)[0]


# --- Recording ----------------------------------------------------------------------------------


def test_a_result_is_recorded_whole_and_leaves_the_list(recorder, order):
    assert [row.pk for row in waiting_orders(recorder)] == [order.pk]
    result = record(recorder, order, Decimal("141.5"), "None", f" {SECRET} ")
    assert (result.sequence, result.recorded_by, result.reason) == (1, recorder, "")
    assert said(result) == [(Decimal("141.5"), ""), (None, "None"), (None, SECRET)]
    event = AuditEvent.objects.get(object_id=str(result.pk), action="clinical_result.recorded")
    assert event.actor == recorder
    assert event.after == {
        "case": order.part.case_id,
        "specimen": "A",
        "test": "CNT",
        "test_version": order.test_version.sequence,
        "order": order.pk,
        "result": 1,
    }
    assert not waiting_orders(recorder).exists()


def test_only_the_people_the_laboratory_names_record_results(
    make_user, accessioner, supervisor, clinic, order
):
    values = (Decimal(1), "None", "")
    admin = make_user("every-role", "admin")
    portal = allow_results(make_user("portal-person", client=clinic))
    for person in (accessioner, supervisor, admin, portal):
        with pytest.raises(PermissionDenied):
            record(person, order, *values)
    billing = allow_results(make_user("named", "billing"))
    billing.user_permissions.clear()  # taken away after the page was opened
    with pytest.raises(PermissionDenied):
        record(type(billing).objects.get(pk=billing.pk), order, *values)
    assert record(allow_results(billing), order, *values)
    assert RECORD_RESULTS_CAPABILITY in CAPABILITIES


@pytest.mark.parametrize(
    ("values", "messages"),
    [
        ((None, "", None), {"HGB": "Enter a number.", "CLOT": "Choose from the list."}),
        ((Decimal("1.25"), "None", ""), {"HGB": "at most 1 decimal place."}),
        ((Decimal("NaN"), "None", ""), {"HGB": "at most 1 decimal place."}),
        ((1.5, "None", ""), {"HGB": "at most 1 decimal place."}),
        ((Decimal(10) ** 12, "None", ""), {"HGB": "at most 12 digits"}),
        ((Decimal(1), "none", "x" * 1001), {"CLOT": "Choose from", "NOTE": "1,000 characters"}),
    ],
)
def test_every_refused_field_is_named_and_nothing_is_saved(recorder, order, values, messages):
    with pytest.raises(ValidationError) as caught, transaction.atomic():
        record(recorder, order, *values)
    lines = {line["code"]: results.field_name(line) for line in order.ordered["fields"]}
    found = caught.value.message_dict
    assert set(found) == {lines[code] for code in messages}
    for code, message in messages.items():
        assert message in found[lines[code]][0]
    assert not ClinicalResult.objects.exists()


def test_a_number_keeps_its_exact_value(recorder, order):
    exact = Decimal("999999999999.9")
    assert said(record(recorder, order, exact, "None", ""))[0] == (exact, "")
    zero = record(recorder, order, Decimal("-0.0"), "None", "", expected=1, why=WHY)
    assert str(said(zero)[0][0]) == "0.000000"


@pytest.mark.parametrize("sign", ["<", ">"])
def test_a_result_can_be_below_or_above_a_limit(recorder, order, sign):
    first = record(recorder, order, Decimal(5), "None", "")
    # The number alone is another result than the limit.
    second = record(recorder, order, Limit(sign, Decimal(5)), "None", "", expected=1, why=WHY)
    # Whatever reads only the number finds none, rather than the limit as if it were the result.
    assert (said(first)[0], said(second)[0]) == ((Decimal(5), ""), (None, ""))
    row = second.values.order_by("pk")[0]
    assert (row.comparator, row.bound, row.not_given) == (sign, Decimal(5), "")
    event = AuditEvent.objects.get(action="clinical_result.corrected")
    assert event.after["changed"] == ["HGB"]
    same = (Limit(sign, Decimal("5.0")), "None", "")
    refused(results.NO_CHANGE, record, recorder, order, *same, expected=2, why=WHY)


@pytest.mark.parametrize(
    "limit", [Limit("<", Decimal("1.25")), Limit("=", Decimal(1)), Limit("", Decimal(1))]
)
def test_a_limit_is_a_number_the_field_takes(recorder, order, limit):
    refused("at most 1 decimal place", record, recorder, order, limit, "None", "")
    refused("Enter a number.", record, recorder, order, Limit("<", None), "None", "")


def test_a_result_that_cannot_be_given_says_why(recorder, order):
    result = record(recorder, order, None, "", SECRET, **without(order, "HGB", "CLOT"))
    rows = result.values.order_by("pk")
    assert [(row.number, row.text, row.not_given) for row in rows] == [
        (None, "", NO_RESULT),
        (None, "", NO_RESULT),
        (None, SECRET, ""),
    ]
    assert not waiting_orders(recorder).exists()
    # Given later, it is corrected like any other, and the reason stays with the earlier result.
    record(recorder, order, Decimal(141), "None", SECRET, expected=1, why=WHY)
    assert result.values.filter(not_given=NO_RESULT).count() == 2
    event = AuditEvent.objects.get(action="clinical_result.corrected")
    assert event.after["changed"] == ["HGB", "CLOT"]
    for event in AuditEvent.objects.filter(action__startswith="clinical_result."):
        assert NO_RESULT not in str((event.before, event.after))


def test_a_whole_test_can_be_without_a_result(recorder, accessioner, specimen, glucose, order):
    (text,) = place(accessioner, specimen, glucose)
    assert record(recorder, text, None, **without(text, "R"))
    every = without(order, "HGB", "CLOT", "NOTE")
    result = record(recorder, order, None, None, None, **every)
    assert result.values.filter(not_given=NO_RESULT).count() == 3


def test_a_missing_result_and_its_reason_go_together(recorder, order):
    whole = (Decimal(1), "None", "")
    part = (None, "None", "")
    for message, values, more in (
        (results.REASON_MISSING, part, without(order, "HGB", why=" ")),
        (results.REASON_ALONE, whole, without(order)),
        ("Keep the reason to 1,000", part, without(order, "HGB", why="x" * 1001)),
        (results.VALUE_NOT_GIVEN, whole, without(order, "HGB")),
        (results.NOT_FIELDS, whole, {"not_given": [10**9], "not_given_reason": NO_RESULT}),
        ("Choose from the list.", (None, "", ""), without(order, "HGB")),
    ):
        refused(message, record, recorder, order, *values, **more)
    assert not ClinicalResult.objects.exists()


def test_a_text_test_needs_some_text(recorder, accessioner, specimen, glucose):
    (order,) = place(accessioner, specimen, glucose)
    refused("Enter a result.", record, recorder, order, "  ")
    assert said(record(recorder, order, "Clear")) == [(None, "Clear")]


def test_a_result_answers_the_test_as_it_was_ordered(recorder, supervisor, order, count):
    hemoglobin = ResultField.objects.get(test=count, code="HGB")
    update_field(
        actor=supervisor,
        field_id=hemoglobin.pk,
        expected_revision=hemoglobin.revision,
        reason=WHY,
        decimals=0,
        is_active=False,
    )
    assert record(recorder, order, Decimal("141.5"), "None", "").values.count() == 3
    refused(
        results.NOT_FIELDS,
        results.record_result,
        actor=recorder,
        case_id=order.part.case_id,
        order_id=order.pk,
        expected=0 + 1,
        values={**answers(order, Decimal(1), "None", ""), 10**9: "x"},
        reason=WHY,
    )


def test_what_takes_no_result(
    recorder, accessioner, supervisor, case, specimen, order, glucose, reason, clinical_args
):
    values = (Decimal(1), "None", "")
    other = accession_case(actor=accessioner, **clinical_args())
    refused(
        services.ORDER_MISSING,
        results.record_result,
        actor=recorder,
        case_id=other.pk,
        order_id=order.pk,
        expected=0,
        values=answers(order, *values),
    )
    (gone,) = place(accessioner, specimen, glucose)
    cancel(accessioner, gone)
    refused(results.CANCELLED, record, recorder, gone, "Clear")
    refused("Only a correction takes a reason.", record, recorder, order, *values, why=WHY)

    # A hold on the specimen stops the first result, not a correction; a rejection stops both.
    issue = raised(accessioner, case, reason, specimen)
    refused(results.HELD, record, recorder, order, *values)
    assert [row.held for row in waiting_orders(recorder)] == [True]
    decided(accessioner, issue)
    record(recorder, order, *values)
    issue = raised(accessioner, case, reason, specimen)
    record(recorder, order, Decimal(2), "None", "", expected=1, why=WHY)
    (waiting,) = place(accessioner, specimen, glucose)
    decided(accessioner, issue, "reject", reviewed_material=True)
    refused("A rejected part takes no new work.", record, recorder, waiting, "Clear")
    assert not waiting_orders(recorder).exists()

    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    refused("This case is closed", record, recorder, order, *values, expected=2, why=WHY)


def test_a_hold_on_the_whole_case_stops_its_results(recorder, accessioner, case, order, reason):
    raised(accessioner, case, reason)
    refused(results.HELD, record, recorder, order, Decimal(1), "None", "")
    assert [row.held for row in waiting_orders(recorder)] == [True]


# --- Correcting ---------------------------------------------------------------------------------


def test_a_correction_keeps_what_it_replaced(recorder, order):
    first = record(recorder, order, Decimal(14), "None", SECRET)
    again = (Decimal("141.0"), "None", SECRET)
    refused("A reason is required.", record, recorder, order, *again, expected=1, why=" ")
    refused(results.CHANGED, record, recorder, order, *again)  # typed before the first was seen
    refused(results.CHANGED, record, recorder, order, *again, expected=2, why=WHY)
    refused(results.NO_CHANGE, record, recorder, order, *said_values(first), expected=1, why=WHY)
    second = record(recorder, order, *again, expected=1, why=WHY)
    assert (second.sequence, second.reason) == (2, WHY)
    assert said(first)[0] == (Decimal(14), "") and said(second)[0] == (Decimal(141), "")
    event = AuditEvent.objects.get(object_id=str(second.pk), action="clinical_result.corrected")
    assert (event.before, event.after["changed"], event.reason) == ({"result": 1}, ["HGB"], WHY)
    # What a result says stays with the result.
    for event in AuditEvent.objects.filter(action__startswith="clinical_result."):
        assert SECRET not in str((event.before, event.after))


def said_values(result):
    return [row.text if row.number is None else row.number for row in result.values.order_by("pk")]


def test_an_order_is_not_cancelled_over_a_result_nobody_saw(recorder, accessioner, order):
    result = record(recorder, order, Decimal(1), "None", "")
    refused(services.RESULT_RECORDED, cancel, accessioner, order)
    services.cancel_order(
        actor=accessioner, case_id=order.part.case_id, order_id=order.pk, reason=WHY, result=1
    )
    assert AuditEvent.objects.get(action="clinical_order.cancelled").before["result"] == 1
    assert ClinicalResult.objects.get().pk == result.pk
    refused(results.CANCELLED, record, recorder, order, Decimal(2), "None", "", expected=1, why=WHY)


# --- What the database refuses ------------------------------------------------------------------


def immediate():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_the_database_keeps_a_result_as_recorded(recorder, order):
    result = record(recorder, order, Decimal(1), "None", "")
    kept = "never changes"
    for rows, change in (
        (ClinicalResult.objects.filter(pk=result.pk), {"recorded_at": timezone.now()}),
        (ClinicalResultValue.objects.filter(result=result), {"text": "Another"}),
    ):
        database_refuses(kept, lambda rows=rows, change=change: rows.update(**change))
        database_refuses(kept, lambda rows=rows: rows._raw_delete("default"))


def test_the_database_takes_only_a_whole_result_of_the_test(
    recorder, accessioner, supervisor, case, specimen, order, glucose
):
    hemoglobin, clots, note = ResultField.objects.filter(test=order.test).order_by("pk")
    whole = {hemoglobin: {"number": Decimal("1.5")}, clots: {"text": "None"}, note: {}}

    def add(values, order=order, **changes):
        result = ClinicalResult.objects.create(
            **{"order": order, "sequence": 1, "recorded_by": recorder, **changes}
        )
        for field, said in values.items():
            ClinicalResultValue.objects.create(result=result, field=field, **said)
        immediate()

    database_refuses("a value for every field", lambda: add({}))
    database_refuses(
        "a value for every field", lambda: add({k: v for k, v in whole.items() if k != note})
    )
    for field, said in (
        (hemoglobin, {"number": Decimal("1.55")}),
        (hemoglobin, {"text": "high"}),
        (hemoglobin, {}),
        (clots, {"text": "Some"}),
        (clots, {}),
        (note, {"number": Decimal(1)}),
        (ResultField.objects.get(test=glucose), {"text": "Clear"}),
        (ResultField.objects.get(test=glucose), {"not_given": NO_RESULT}),
        (hemoglobin, {"bound": Decimal("1.55"), "comparator": "<"}),
        (hemoglobin, {"comparator": "<"}),
        (clots, {"bound": Decimal(1), "comparator": "<"}),
        (note, {"bound": Decimal(1), "comparator": "<"}),
    ):
        database_refuses("of its kind", lambda f=field, s=said: add({f: s}))
    for rule, field, said in (
        ("comparator", hemoglobin, {"bound": Decimal(1), "comparator": "="}),
        ("comparator", hemoglobin, {"bound": Decimal(1)}),
        ("comparator", hemoglobin, {"number": Decimal(1), "comparator": "<"}),
        ("comparator", hemoglobin, {"number": Decimal(1), "bound": Decimal(1), "comparator": "<"}),
        ("comparator", note, {"text": "Clear", "comparator": "<"}),
        ("not_given", hemoglobin, {"number": Decimal(1), "not_given": NO_RESULT}),
        ("not_given", hemoglobin, {"bound": Decimal(1), "comparator": "<", "not_given": "Clot"}),
        ("not_given", clots, {"text": "None", "not_given": NO_RESULT}),
        ("not_given", note, {"not_given": " "}),
    ):
        database_refuses(f"clinical_value_{rule}", lambda f=field, s=said: add({f: s}))
    database_refuses("the next of its order", lambda: add(whole, sequence=2, reason=WHY))
    early = order.ordered_at - timedelta(seconds=1)
    database_refuses("the next of its order", lambda: add(whole, recorded_at=early))
    database_refuses("correction_reason", lambda: add(whole, reason=WHY))
    (gone,) = place(accessioner, specimen, glucose)
    cancel(accessioner, gone)
    database_refuses("take no result", lambda: add({}, order=gone))
    add(whole)
    database_refuses("clinical_value_once", lambda: add_value(note, "Late"))
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    database_refuses("take no result", lambda: add(whole, sequence=2, reason=WHY))


def add_value(field, text):
    ClinicalResultValue.objects.create(result=ClinicalResult.objects.get(), field=field, text=text)


def test_the_rules_are_reversed_only_while_no_result_exists(recorder, order):
    rules = import_module("clinical.migrations.0004_result_rules")
    immediate()
    with connection.cursor() as cursor:
        cursor.execute(rules.REVERSE)
        cursor.execute(rules.CREATE)
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    record(recorder, order, Decimal(1), "None", "")
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        immediate()
        with connection.cursor() as cursor:
            cursor.execute(rules.REVERSE)


def test_limits_and_reasons_are_unapplied_only_while_none_is_recorded(recorder, order):
    rules = import_module("clinical.migrations.0008_limit_and_reason_rules")
    record(recorder, order, Decimal(1), "None", "")
    immediate()
    with connection.cursor() as cursor:
        cursor.execute(rules.REVERSE)
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")

    def missing():
        result = ClinicalResult.objects.create(
            order=order, sequence=2, recorded_by=recorder, reason=WHY
        )
        field = ResultField.objects.get(test=order.test, code="HGB")
        ClinicalResultValue.objects.create(result=result, field=field, not_given=NO_RESULT)

    database_refuses("of its kind", missing)  # the earlier rule stands again
    with connection.cursor() as cursor:
        cursor.execute(rules.CREATE)
    record(recorder, order, Limit("<", Decimal(1)), "None", "", expected=1, why=WHY)
    immediate()
    columns = import_module("clinical.migrations.0007_limits_and_reasons")
    guard = columns.Migration.operations[-1].reverse_sql  # runs before the columns are dropped
    for undo in (rules.REVERSE, guard):
        with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(undo)


def test_the_earlier_release_still_records_a_result(recorder, order):
    """It names none of the later columns while it serves beside this one."""
    result = ClinicalResult.objects.create(order=order, sequence=1, recorded_by=recorder)
    with connection.cursor() as cursor:
        for line, number, text in zip(
            order.ordered["fields"], (Decimal("1.5"), None, None), ("", "None", ""), strict=True
        ):
            cursor.execute(
                "INSERT INTO clinical_clinicalresultvalue (result_id, field_id, number, text)"
                " VALUES (%s, %s, %s, %s)",
                [result.pk, line["id"], number, text],
            )
    immediate()
    assert said(result) == [(Decimal("1.5"), ""), (None, "None"), (None, "")]
    assert not result.values.exclude(comparator="", not_given="", bound=None).exists()
