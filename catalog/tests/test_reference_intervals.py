"""Reference intervals: who adds and retires them, which two exclude each other, what they read as,
their pages, and what PostgreSQL itself keeps true (migration 0013)."""

import importlib
import itertools
import threading
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models.expressions import RawSQL
from django.urls import reverse

from catalog import clinical_tests, reference_intervals, services
from catalog.models import ReferenceInterval, SexValue, Unit
from catalog.reference_intervals import add_interval, age_step, overlap, retire_interval
from core.models import AuditEvent
from patients.ages import Age

from .conftest import KEEPERS, READ_ONLY

pytestmark = pytest.mark.django_db
migration = importlib.import_module("catalog.migrations.0013_reference_intervals")


def set_up(keeper):
    """Hemoglobin: a number with no decimal places, and a comment beside it."""
    section = services.create_clinical_section(actor=keeper, code="HEME", name="Hematology")
    blood = services.create_specimen_type(actor=keeper, code="WB", name="Whole blood")
    unit = services.create_unit(actor=keeper, code="G-L", name="Grams per liter", symbol="g/L")
    test = clinical_tests.create_test(
        actor=keeper, code="CBC", name="Blood count", section=section, specimen_types=[blood]
    )
    by = {"actor": keeper, "test_id": test.pk}
    clinical_tests.add_field(**by, code="SMEAR", name="Smear", kind="text")
    return clinical_tests.add_field(
        **by, code="HGB", name="Hemoglobin", kind="numeric", unit=unit, decimals=0
    )


@pytest.fixture
def hgb(keeper):
    return set_up(keeper)


def add(keeper, field, ages="", **extra):
    """An interval of 100 to 200. `ages` is "from-under", as "1m-18y", "-28d" or "18y-"."""
    values = {"low": Decimal("100"), "high": Decimal("200"), "source": "Synthetic study"}
    for name, text in zip(("age_from", "age_under"), ages.split("-"), strict=False):
        if text:
            unit = {"d": "days", "m": "months", "y": "years"}[text[-1]]
            values |= {name: int(text[:-1]), f"{name}_unit": unit}
    return add_interval(
        actor=keeper,
        field_id=field.pk,
        **{"expected_revision": field.revision, **values, **extra},
    )


def url(name, *args):
    return reverse(f"catalog:{name}", args=args)


# Adding and retiring


def test_an_interval_is_added_and_retired_with_its_history(keeper, hgb, sex_values):
    version = clinical_tests.latest_version(hgb.test)
    interval = add(keeper, hgb, "18y-", sex=sex_values["female"], source=" Synthetic study ")
    assert (interval.unit, interval.source) == (hgb.unit, "Synthetic study")
    assert str(interval) == "Female, 18 years and over: 100 to 200 g/L"
    retire_interval(actor=keeper, interval_id=interval.pk, reason="New analyzer")
    interval.refresh_from_db()
    assert not interval.is_active
    added, retired = AuditEvent.objects.filter(
        object_type="catalog.referenceinterval", object_id=str(interval.pk)
    ).order_by("occurred_at")
    assert added.after == {
        "test": "CBC",
        "field": "HGB",
        "sex": "F",
        "patients": "Female, 18 years and over",
        "limits": "100 to 200 g/L",
        "unit": "g/L (G-L)",
        "source": "Synthetic study",
        "is_active": True,
    }
    assert (added.actor, retired.actor, retired.reason) == (keeper, keeper, "New analyzer")
    assert (retired.before, retired.after) == (added.after, {**added.after, "is_active": False})
    with pytest.raises(ValidationError, match="already retired"):
        retire_interval(actor=keeper, interval_id=interval.pk, reason="Again")
    # An interval is no part of what the test is, so it writes no version.
    assert clinical_tests.latest_version(hgb.test) == version


def test_only_keepers_change_intervals(make_user, keeper, hgb):
    interval = add(keeper, hgb)
    for role in READ_ONLY:
        user = make_user(f"u-{role}", role)
        with pytest.raises(PermissionDenied):
            add(user, hgb)
        with pytest.raises(PermissionDenied):
            retire_interval(actor=user, interval_id=interval.pk, reason="No")
    for role in KEEPERS:
        user = make_user(f"k-{role}", role)
        retire_interval(actor=user, interval_id=interval.pk, reason="Replaced")
        interval = add(user, hgb)


@pytest.mark.parametrize(
    ("ages", "extra", "name"),
    [
        ("", {"low": None, "high": None}, "low"),
        ("", {"low": Decimal("201")}, "high"),
        ("", {"low": 100.0}, "low"),
        ("", {"high": Decimal("NaN")}, "high"),
        ("", {"high": Decimal("0.1234567")}, "high"),
        ("", {"source": "  "}, "source"),
        ("", {"source": "Two\nlines"}, "source"),
        ("", {"source": "\u200c"}, "source"),
        ("31d-", {}, "age_from"),
        ("0m-", {}, "age_from"),
        ("-24m", {}, "age_under"),
        ("-151y", {}, "age_under"),
        ("-0d", {}, "age_under"),
        ("1y-12m", {}, "age_under"),
        ("2y-1m", {}, "age_under"),
        ("", {"age_from": 3}, "age_from_unit"),
        ("", {"age_from_unit": "years"}, "age_from"),
        ("", {"age_from": -1, "age_from_unit": "days"}, "age_from"),
        ("", {"age_from": True, "age_from_unit": "days"}, "age_from"),
    ],
)
def test_what_an_interval_lacks_is_said_beside_the_field(keeper, hgb, ages, extra, name):
    with pytest.raises(ValidationError) as refused:
        add(keeper, hgb, ages, **extra)
    assert name in refused.value.message_dict
    assert not ReferenceInterval.objects.exists()


def test_a_sex_is_an_active_value_that_does_not_mean_unknown(keeper, hgb, sex_values):
    services.update_sex_value(
        actor=keeper,
        sex_value_id=sex_values["male"].pk,
        expected_revision=1,
        reason="Old",
        is_active=False,
    )
    for value in (sex_values["male"], sex_values["unknown"], 999_999):
        with pytest.raises(ValidationError):
            add(keeper, hgb, sex=value)


def test_a_sex_with_an_active_interval_does_not_come_to_mean_unknown(keeper, hgb, sex_values):
    male = sex_values["male"]
    interval = add(keeper, hgb, sex=male)
    mark = {"actor": keeper, "sex_value_id": male.pk, "expected_revision": 1, "reason": "Moved"}
    with pytest.raises(ValidationError) as refused:
        services.update_sex_value(**mark, means_unknown=True)
    assert "Retire them first" in refused.value.message_dict["means_unknown"][0]
    retire_interval(actor=keeper, interval_id=interval.pk, reason="Old")
    assert services.update_sex_value(**mark, means_unknown=True).means_unknown


def test_a_source_keeps_the_joiners_some_languages_are_spelled_with(keeper, hgb):
    assert add(keeper, hgb, source="می\u200cشود").source == "می\u200cشود"


def test_only_an_active_number_of_an_active_test_takes_an_interval(keeper, hgb):
    interval = add(keeper, hgb, "-1y")
    with pytest.raises(ValidationError, match="Only a number"):
        add(keeper, hgb.test.fields.get(code="SMEAR"))
    with pytest.raises(ValidationError, match="result field changed"):
        add(keeper, hgb, expected_revision=hgb.revision + 1)
    by = {"actor": keeper, "reason": "Paused", "is_active": False}
    clinical_tests.update_field(field_id=hgb.pk, expected_revision=1, **by)
    hgb.refresh_from_db()
    with pytest.raises(ValidationError, match="result field is retired"):
        add(keeper, hgb)
    clinical_tests.update_test(test_id=hgb.test_id, expected_revision=1, **by)
    with pytest.raises(ValidationError, match="clinical test is retired"):
        add(keeper, hgb)
    with pytest.raises(ValidationError, match="clinical test is retired"):
        retire_interval(actor=keeper, interval_id=interval.pk, reason="Old")


def test_a_field_keeps_its_unit_while_an_interval_is_active(keeper, hgb):
    interval = add(keeper, hgb)
    gram = services.create_unit(actor=keeper, code="G-DL", name="Grams a deciliter", symbol="g/dL")
    change = {"actor": keeper, "field_id": hgb.pk, "expected_revision": 1, "reason": "Units"}
    with pytest.raises(ValidationError) as refused:
        clinical_tests.update_field(**change, unit=gram)
    assert "Retire them before" in refused.value.message_dict["unit"][0]
    with pytest.raises(IntegrityError, match="keeps its unit"), transaction.atomic():
        type(hgb).objects.filter(pk=hgb.pk).update(unit=gram)
    retire_interval(actor=keeper, interval_id=interval.pk, reason="Units")
    clinical_tests.update_field(**change, unit=gram, decimals=1)
    hgb.refresh_from_db()
    # The retired interval keeps the unit it was written in.
    assert ReferenceInterval.objects.get().limits == "100.0 to 200.0 g/L"
    assert add(keeper, hgb).limits == "100.0 to 200.0 g/dL"


# Which two exclude each other, and what they read as


def test_ages_are_in_the_order_a_patient_reaches_them():
    ladder = [Age(d, "days") for d in range(31)]
    ladder += [Age(m, "months") for m in range(1, 24)]
    ladder += [Age(y, "years") for y in range(2, 151)]
    steps = [age_step(age.value, age.unit) for age in ladder]
    assert steps == sorted(set(steps))
    assert age_step(1, "years") == age_step(12, "months")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT array_agg(catalog_age_step(v, u) ORDER BY n) FROM unnest(%s::int[], %s::text[])"
            " WITH ORDINALITY AS t (v, u, n)",
            [[age.value for age in ladder], [age.unit for age in ladder]],
        )
        assert cursor.fetchone()[0] == steps


def test_the_service_and_the_database_refuse_the_same_pairs(keeper, hgb, sex_values):
    """Every pair of eight age ranges and three choices of sex, against the patients they fit."""
    ranges = ("", "-1m", "1m-", "0d-14d", "14d-1m", "1m-1y", "12m-18y", "18y-")
    patients = [
        (sex, step)
        for sex in (sex_values["female"].pk, sex_values["male"].pk)
        for step in (*range(31), *range(101, 124), *range(124, 1900, 12))
    ]

    def build(ages, sex):
        with transaction.atomic():
            interval = add(keeper, hgb, ages, sex=sex)
            transaction.set_rollback(True)
        interval.pk, interval._state.adding = None, True
        return interval

    def fits(interval):
        start = age_step(interval.age_from, interval.age_from_unit) or 0
        end = age_step(interval.age_under, interval.age_under_unit) or 10_000
        return {
            (sex, step)
            for sex, step in patients
            if interval.sex_id in (None, sex) and start <= step < end
        }

    sexes = (None, sex_values["female"], sex_values["male"])
    made = [build(ages, sex) for ages in ranges for sex in sexes]
    disagree = []
    for one, other in itertools.combinations_with_replacement(made, 2):
        expected = bool(fits(one) & fits(other))
        refused = False
        try:
            with transaction.atomic():
                ReferenceInterval.objects.bulk_create([one, other])
                transaction.set_rollback(True)
        except IntegrityError as error:
            assert "referenceinterval_no_overlap" in str(error)
            refused = True
        one.pk = other.pk = None
        if not (overlap(one, other) == overlap(other, one) == refused == expected):
            disagree.append((str(one), str(other), expected, refused))
    assert not disagree


def test_an_overlap_names_the_interval_in_the_way(keeper, hgb, sex_values):
    adult = add(keeper, hgb, "18y-")
    with pytest.raises(ValidationError) as refused:
        add(keeper, hgb, "17y-19y", sex=sex_values["male"])
    assert "18 years and over: 100 to 200 g/L" in refused.value.messages[0]
    retire_interval(actor=keeper, interval_id=adult.pk, reason="Split")
    add(keeper, hgb, "17y-19y", sex=sex_values["male"])
    add(keeper, hgb, "17y-19y", sex=sex_values["female"])


@pytest.mark.parametrize(
    ("ages", "extra", "text"),
    [
        ("", {}, "Every patient: 100 to 200 g/L"),
        ("-1m", {"low": None}, "Under 1 month: Up to 200 g/L"),
        ("1d-12m", {"high": None}, "1 day to under 12 months: 100 g/L or above"),
        ("18y-", {"low": Decimal("99.50")}, "18 years and over: 99.5 to 200 g/L"),
        ("", {"low": Decimal("-2")}, "Every patient: -2 to 200 g/L"),
    ],
)
def test_an_interval_reads_in_words(keeper, hgb, ages, extra, text):
    interval = add(keeper, hgb, ages, **extra)
    interval.refresh_from_db()
    assert str(interval) == text


# What the database keeps


def test_the_database_keeps_an_interval_as_it_was_added(keeper, hgb, sex_values):
    interval = add(keeper, hgb, "18y-")
    rows = ReferenceInterval.objects.filter(pk=interval.pk)
    for change in (
        {"low": Decimal("90")},
        {"sex": sex_values["male"]},
        {"source": "Other"},
        {"is_active": False, "high": Decimal("300")},
        {"is_active": True},
    ):
        with pytest.raises(DatabaseError, match="never changes"), transaction.atomic():
            rows.update(**change)
    rows.update(is_active=False)
    with pytest.raises(DatabaseError, match="never changes"), transaction.atomic():
        rows.update(is_active=True)
    with pytest.raises(DatabaseError, match="never deleted"), transaction.atomic():
        rows._raw_delete(rows.db)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"unit": None}, "in its unit"),
        ({"is_active": False}, "added active"),
        ({"low": None, "high": None}, "has_limit"),
        ({"low": 300}, "limits_in_order"),
        ({"source": " "}, "source_given"),
        # Django refuses NaN itself, so the value is written as SQL.
        ({"low": RawSQL("'NaN'::numeric", ()), "high": None}, "limits_are_numbers"),
        ({"high": RawSQL("'NaN'::numeric", ())}, "limits_are_numbers"),
        ({"age_from": 31, "age_from_unit": "days"}, "age_from"),
        ({"age_from": 3}, "age_from"),
        ({"age_under_unit": "years"}, "age_under"),
        ({"age_under": 0, "age_under_unit": "days"}, "ages_in_order"),
        (
            {"age_from": 1, "age_from_unit": "years", "age_under": 12, "age_under_unit": "months"},
            "ages_in_order",
        ),
    ],
)
def test_the_database_refuses_what_an_interval_cannot_be(hgb, change, message):
    values = {"result_field": hgb, "unit": hgb.unit, "low": 100, "high": 200, "source": "Study"}
    with pytest.raises(IntegrityError, match=message), transaction.atomic():
        ReferenceInterval.objects.create(**{**values, **change})


def test_the_database_refuses_an_interval_of_a_text_field(hgb):
    smear = hgb.test.fields.get(code="SMEAR")
    with pytest.raises(IntegrityError, match="to a number"), transaction.atomic():
        ReferenceInterval.objects.create(result_field=smear, low=1, source="Study")


def test_unapplying_is_refused_while_an_interval_exists(keeper, hgb):
    with connection.cursor() as cursor:
        cursor.execute(migration.REVERSE_GUARD)
    add(keeper, hgb)
    with pytest.raises(DatabaseError, match="stays applied"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(migration.REVERSE_GUARD)


def together(*calls):
    """Run the calls at the same time, each on its own connection, and return what each said."""
    start, results = threading.Barrier(len(calls), timeout=20), {}

    def run(position, call):
        try:
            start.wait()
            call()
            results[position] = "saved"
        except ValidationError as error:
            results[position] = " ".join(error.messages)
        except Exception as error:
            results[position] = repr(error)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return sorted(results.values(), key=lambda text: text != "saved")


@pytest.mark.django_db(transaction=True)
def test_of_two_overlapping_intervals_added_at_once_one_is_saved(keeper):
    hgb = set_up(keeper)
    first, second = together(
        lambda: add(keeper, hgb, "-18y"), lambda: add(keeper, hgb, "1m-", low=Decimal("90"))
    )
    assert first == "saved" and "already covers some of these patients" in second
    assert ReferenceInterval.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_an_interval_and_a_new_unit_saved_at_once_never_disagree(keeper):
    hgb = set_up(keeper)
    other = services.create_unit(actor=keeper, code="G-DL", name="Grams a deciliter", symbol="g/dL")
    first, second = together(
        lambda: add(keeper, hgb),
        lambda: clinical_tests.update_field(
            actor=keeper, field_id=hgb.pk, expected_revision=1, reason="Units", unit=other
        ),
    )
    assert first == "saved"
    assert "result field changed" in second or "active reference intervals" in second
    hgb.refresh_from_db()
    assert all(row.unit_id == hgb.unit_id for row in ReferenceInterval.objects.all())
    assert Unit.objects.count() == 2


# The pages


def test_a_supervisor_adds_and_retires_an_interval(client, keeper, hgb, sex_values):
    client.force_login(keeper)
    detail = url("clinical-test-detail", hgb.test_id)
    new = url("reference-interval-create", hgb.test_id, hgb.pk)
    shown = client.get(detail).content.decode()
    assert "No reference intervals yet" in shown and shown.count(f'href="{new}"') == 1
    form = client.get(new)
    assert "in g/L" in form.content.decode()
    assert list(form.context["form"].fields["sex"].queryset) == [
        sex_values["female"],
        sex_values["male"],
    ]
    data = {
        "expected_revision": 1,
        "sex": sex_values["female"].pk,
        "age_from": 18,
        "age_from_unit": "years",
        "low": "115",
        "high": "155.5",
        "source": "Synthetic study",
    }
    response = client.post(new, data, follow=True)
    assert response.redirect_chain == [(detail, 302)]
    shown = response.content.decode()
    text = "Female, 18 years and over: 115 to 155.5 g/L. Source: Synthetic study"
    for part in ("Reference interval added to Hemoglobin.", "115 to 155.5 g/L", text):
        assert part in shown
    interval = ReferenceInterval.objects.get()
    retire = url("reference-interval-retire", hgb.test_id, interval.pk)
    assert f'href="{retire}"' in shown
    assert "Female, 18 years and over" in client.get(retire).content.decode()
    page = client.post(retire, {"reason": ""})
    assert page.context["form"].errors == {"reason": ["This field is required."]}
    shown = client.post(retire, {"reason": "New analyzer"}, follow=True).content.decode()
    for part in ("Reference interval for HGB retired", "New analyzer"):
        assert part in shown
    assert f'href="{retire}"' not in shown
    response = client.get(retire, follow=True)
    assert response.redirect_chain == [(detail, 302)]
    assert "already retired" in response.content.decode()


def test_a_refused_interval_keeps_what_was_typed(client, keeper, hgb):
    client.force_login(keeper)
    new = url("reference-interval-create", hgb.test_id, hgb.pk)
    data = {"expected_revision": 1, "age_from": 40, "age_from_unit": "days", "source": "Study"}
    form = client.post(new, data).context["form"]
    assert form.errors == {
        "age_from": ["Give days from 0 to 30, then use months."],
        "low": ["Give a lower limit, an upper limit or both."],
    }
    assert form["age_from"].value() == "40"
    # The unit the limits were typed beside is not the field's any more.
    gram = services.create_unit(actor=keeper, code="G-DL", name="Grams a deciliter", symbol="g/dL")
    clinical_tests.update_field(
        actor=keeper, field_id=hgb.pk, expected_revision=1, reason="Units", unit=gram
    )
    page = client.post(new, {"expected_revision": 1, "low": "100", "source": "Study"})
    assert "This result field changed." in page.content.decode()
    hgb.refresh_from_db()
    add(keeper, hgb)
    page = client.post(new, {"expected_revision": 2, "low": "90", "source": "Study"})
    assert "Every patient: 100 to 200 g/dL" in page.content.decode()
    assert ReferenceInterval.objects.count() == 1


def test_a_zero_is_saved_as_zero_however_it_is_typed(client, keeper, hgb):
    client.force_login(keeper)
    new = url("reference-interval-create", hgb.test_id, hgb.pk)
    for low in ("0e9999999999", "-0", "0.0"):
        data = {"expected_revision": 1, "low": low, "high": "5", "source": "Study"}
        assert client.post(new, data).status_code == 302
        interval = ReferenceInterval.objects.get(is_active=True)
        assert interval.limits == "0 to 5 g/L"
        event = AuditEvent.objects.get(
            action="referenceinterval.created", object_id=str(interval.pk)
        )
        assert event.after["limits"] == "0 to 5 g/L"
        retire_interval(actor=keeper, interval_id=interval.pk, reason="Again")


def test_an_unreadable_limit_is_the_only_one_corrected(client, keeper, hgb):
    client.force_login(keeper)
    new = url("reference-interval-create", hgb.test_id, hgb.pk)
    form = client.post(new, {"expected_revision": 1, "high": "abc", "source": "S"}).context["form"]
    assert form.errors == {"high": ["Enter a number."]}


def test_history_reads_as_it_was_recorded(client, keeper, hgb, sex_values):
    interval = add(keeper, hgb, sex=sex_values["female"])
    retire_interval(actor=keeper, interval_id=interval.pk, reason="Old")
    by = {"actor": keeper, "expected_revision": 1, "reason": "Later"}
    services.update_sex_value(sex_value_id=sex_values["female"].pk, name="Renamed", **by)
    clinical_tests.update_field(field_id=hgb.pk, decimals=2, **by)
    client.force_login(keeper)
    page = client.get(url("clinical-test-detail", hgb.test_id))
    details = [entry["detail"] for entry in page.context["history"]]
    assert details.count("Female: 100 to 200 g/L. Source: Synthetic study") == 2


def test_who_reaches_the_interval_forms(client, make_user, portal_user, keeper, hgb):
    interval = add(keeper, hgb)
    test = hgb.test_id
    pages = (
        url("reference-interval-create", test, hgb.pk),
        url("reference-interval-retire", test, interval.pk),
    )
    assert {client.get(page).status_code for page in pages} == {302}
    client.force_login(portal_user)
    assert not {client.get(page).status_code for page in pages} & {200}
    for role in READ_ONLY:
        client.force_login(make_user(f"u-{role}", role))
        assert {client.get(page).status_code for page in pages} == {403}
        assert {client.post(page).status_code for page in pages} == {403}
        shown = client.get(url("clinical-test-detail", test)).content.decode()
        assert "100 to 200 g/L" in shown
        assert not any(f'href="{page}"' in shown for page in pages)
    client.force_login(keeper)
    smear = hgb.test.fields.get(code="SMEAR")
    other = clinical_tests.create_test(
        actor=keeper,
        code="OTHER",
        name="Other",
        section=hgb.test.section,
        specimen_types=hgb.test.specimen_types.all(),
    )
    for page in (
        url("reference-interval-create", test, smear.pk),
        url("reference-interval-create", other.pk, hgb.pk),
        url("reference-interval-retire", other.pk, interval.pk),
    ):
        assert client.get(page).status_code == 404
    clinical_tests.update_test(
        actor=keeper, test_id=test, expected_revision=1, reason="Old", is_active=False
    )
    for page in pages:
        assert "Restore it before changing its reference intervals." in (
            client.get(page, follow=True).content.decode()
        )


def test_the_page_reads_many_intervals_together(
    client, reader, keeper, hgb, sex_values, django_assert_max_num_queries
):
    for year in range(2, 22):
        add(keeper, hgb, f"{year}y-{year + 1}y", sex=sex_values["male"])
    client.force_login(reader)
    client.get(url("clinical-test-list"))
    with django_assert_max_num_queries(28):
        client.get(url("clinical-test-detail", hgb.test_id))


def test_the_page_lists_active_intervals_first_by_sex_and_age(keeper, hgb, sex_values):
    old = add(keeper, hgb)
    retire_interval(actor=keeper, interval_id=old.pk, reason="Split")
    male = add(keeper, hgb, "18y-", sex=sex_values["male"])
    female = add(keeper, hgb, "18y-", sex=sex_values["female"])
    child = add(keeper, hgb, "1m-18y")
    infant = add(keeper, hgb, "-1m")
    assert reference_intervals.of_test(hgb.test) == [infant, child, female, male, old]
    assert SexValue.objects.count() == 3
