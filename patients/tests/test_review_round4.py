"""Review round 4 of Patients and their identifiers (fix-verification.md, "Round 3 at 5b080bc"):
R05, V11, R01, V9, V12 and V13, each with the reviewer's proof (adapted to this suite's fixtures)
and the cases next to it. Synthetic data only."""

import inspect
from datetime import timedelta
from types import TracebackType

import pytest
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import connection
from django.test import override_settings
from django.urls import resolve, reverse
from django.views.debug import get_exception_reporter_class

from clients.clinicians import update_scheme
from core.models import AccessRecord, RevealConfirmationRule
from patients import ages, selectors, services, views
from patients.forms import WITHHELD, messages_only
from patients.models import Patient

from .conftest import PASSWORD  # make_user's
from .support import IDENTIFIER, record_patient
from .test_database import Worker
from .test_views import CONFIRM, sign_in

pytestmark = pytest.mark.django_db

INFANT_AGE = "8 days"
RANGE = "Under 2 years"
# The words of the errors below, kept apart from the lines that raise them (a report shows the
# source lines around where the code failed, which are code, not data).
CONDITION = "Example diagnostic condition"
ORIGIN = "Example originating condition"


@pytest.fixture
def infant(keeper, female, mrn):
    born = ages.lab_today() - timedelta(days=8)
    return record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)], birth_date=born)


# --- R05: a protected report's data holds values, never live execution objects ------------------


def example_error():
    raise ValueError(CONDITION)


def chained_example_error():
    try:
        raise LookupError(ORIGIN)
    except LookupError as earlier:
        raise ValueError(CONDITION) from earlier


def implicitly_chained_error():
    try:
        raise LookupError(ORIGIN)
    except LookupError:
        raise ValueError(CONDITION)  # noqa: B904 - the implicit chain


def report_data(path, error):
    from django.test import RequestFactory

    request = RequestFactory().get(path)
    request.resolver_match = resolve(path)
    request.request_id = "synthetic-round-four"
    try:
        error()
    except ValueError as exc:
        reporter = get_exception_reporter_class(request)(request, type(exc), exc, exc.__traceback__)
        return reporter, reporter.get_traceback_data()


@override_settings(DEBUG=False)
@pytest.mark.parametrize("error", [example_error, chained_example_error, implicitly_chained_error])
def test_a_protected_report_holds_values_and_still_locates_the_error(error):
    reporter, data = report_data(reverse("patients:find"), error)
    live = [
        key
        for frame in data["frames"]
        for key, value in frame.items()
        if isinstance(value, (TracebackType, BaseException))
    ]
    assert not live, live
    assert data["exception_type"] == "ValueError"
    assert data["exception_value"] != CONDITION
    assert data["request_meta"]["REQUEST_ID"] == "synthetic-round-four"
    assert any(frame["function"] == error.__name__ and frame["lineno"] for frame in data["frames"])
    text, page = reporter.get_traceback_text(), reporter.get_traceback_html()
    for rendered in (text, page):
        assert CONDITION not in rendered and ORIGIN not in rendered
        assert error.__name__ in rendered  # where it failed is still said
    if error is not example_error:
        assert "LookupError" in text  # the cause's class, never its words


@override_settings(DEBUG=False)
def test_a_report_of_another_page_keeps_its_ordinary_detail():
    _reporter, data = report_data(reverse("account_login"), chained_example_error)
    assert data["exception_value"] == CONDITION
    assert any(isinstance(frame.get("tb"), TracebackType) for frame in data["frames"])


# --- V11: a clinical age is shown only with the date of birth's reveal --------------------------


@pytest.mark.parametrize("route", ["list", "find", "detail", "status", "identifier-add"])
def test_a_holder_sees_the_range_on_every_ordinary_page(client, keeper, infant, route):
    client.force_login(keeper)
    url = reverse(f"patients:{route}", args=[] if route in {"list", "find"} else [infant.pk])
    if route == "find":
        response = client.post(url, {"search": "identifier", "find-text": infant.number})
    else:
        response = client.get(url)
    assert response.status_code == 200
    assert INFANT_AGE.encode() not in response.content
    if route != "identifier-add":  # the add page names the patient by number only
        assert RANGE.encode() in response.content


def test_the_date_of_birth_reveal_shows_the_clinical_age_and_records_it(client, keeper, infant):
    client.force_login(keeper)
    response = client.post(reverse("patients:reveal", args=[infant.pk, "birth-date"]))
    assert response.status_code == 200 and f"Age today: {INFANT_AGE}".encode() in response.content
    assert "no-store" in response["Cache-Control"]
    record = AccessRecord.objects.get(request_ref=response.headers["X-Request-ID"])
    assert (record.account, record.kind, record.object_type, record.object_id) == (
        keeper,
        "revealed",
        "patients.patient",
        str(infant.pk),
    )


def test_no_other_reveal_shows_the_clinical_age(client, keeper, infant):
    client.force_login(keeper)
    for detail in ("name", "phone", "address"):
        response = client.post(reverse("patients:reveal", args=[infant.pk, detail]))
        assert response.status_code == 200 and b"Age today" not in response.content


def test_a_reader_without_the_permission_never_gets_the_clinical_age(
    client, billing, keeper_without_grant, infant
):
    for reader in (billing, keeper_without_grant):
        client.force_login(reader)
        response = client.post(reverse("patients:reveal", args=[infant.pk, "birth-date"]))
        assert response.status_code == 403 and INFANT_AGE.encode() not in response.content
    assert not AccessRecord.objects.filter(kind="revealed").exists()


@pytest.mark.confirmation
def test_with_the_rule_on_the_clinical_age_waits_for_the_confirmation(client, make_user, female):
    holder = make_user("confirming-age", "client_services", grant=True)
    patient = record_patient(holder, female, birth_date=ages.lab_today() - timedelta(days=8))
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    sign_in(client, holder)
    listing = client.get(reverse("patients:list"))
    assert listing.status_code == 200 and INFANT_AGE.encode() not in listing.content
    address = reverse("patients:reveal", args=[patient.pk, "birth-date"])
    asked = client.post(address)
    assert asked.status_code == 302 and asked["Location"].startswith(CONFIRM)
    assert not AccessRecord.objects.filter(kind="revealed").exists()
    back = reverse("patients:detail", args=[patient.pk])
    assert client.post(CONFIRM, {"next": back, "confirm_password": PASSWORD}).status_code == 302
    shown = client.post(address)
    assert shown.status_code == 200 and f"Age today: {INFANT_AGE}".encode() in shown.content
    assert AccessRecord.objects.filter(kind="revealed", object_id=str(patient.pk)).count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_clinical_age_is_read_in_the_reveals_own_transaction(
    client, keeper, female, monkeypatch
):
    patient = record_patient(keeper, female, birth_date=ages.lab_today() - timedelta(days=8))
    original = views.age_on
    seen = []

    def observe(*args, **kwargs):
        seen.append(connection.in_atomic_block)
        return original(*args, **kwargs)

    monkeypatch.setattr(views, "age_on", observe)
    client.force_login(keeper)
    response = client.post(reverse("patients:reveal", args=[patient.pk, "birth-date"]))
    assert response.status_code == 200 and seen == [True]
    listing = client.get(reverse("patients:list"))
    assert listing.status_code == 200 and seen == [True]  # the list works no clinical age out


# --- R01: no public projection chooses its precision -------------------------------------------


def test_the_public_projections_take_no_precision_and_give_the_range(keeper, infant):
    for project in (selectors.facts_rows, selectors.facts):
        assert "precise" not in inspect.signature(project).parameters, project.__name__
    (row,) = selectors.facts_rows(Patient.objects.filter(pk=infant.pk))
    assert row.age == RANGE
    assert selectors.facts(Patient.objects.get(pk=infant.pk)).age == RANGE
    for found in (
        selectors.patient_by_number(keeper, infant.number),
        selectors.offered_patient(keeper, infant.pk),
        selectors.find_patients(keeper, IDENTIFIER).by_identifier[0],
    ):
        assert found.age == RANGE  # a holder too


# --- V9: an unavailable action offers no save and points at nothing missing --------------------


def test_a_spelling_already_replaced_is_not_offered_for_reactivation(client, keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])
    original = patient.identifiers.get()
    services.correct_identifier(
        actor=keeper,
        identifier_id=original.pk,
        expected_revision=1,
        issuer="Example source",
        value=IDENTIFIER.lower(),
        reason="Example transcription",
    )
    client.force_login(keeper)
    page = client.get(reverse("patients:identifier-status", args=[original.pk]))
    assert page.status_code == 200 and b'name="reason"' not in page.content
    assert page.context["unavailable"] == services.ALREADY_HELD


def test_another_issuer_of_the_same_value_is_still_offered_for_reactivation(
    client, keeper, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])
    original = patient.identifiers.get()
    services.add_identifier(
        actor=keeper, patient_id=patient.pk, scheme=mrn, issuer="Other source", value=IDENTIFIER
    )
    services.set_identifier_status(
        actor=keeper, identifier_id=original.pk, expected_revision=1, is_active=False, reason="X"
    )
    client.force_login(keeper)
    page = client.get(reverse("patients:identifier-status", args=[original.pk]))
    assert page.context["unavailable"] == "" and b'name="reason"' in page.content


def test_no_identifier_is_offered_while_no_scheme_is(client, keeper, supervisor, female, mrn):
    patient = record_patient(keeper, female)
    client.force_login(keeper)
    url = reverse("patients:identifier-add", args=[patient.pk])
    assert b'name="value"' in client.get(url).content
    update_scheme(
        actor=supervisor,
        scheme_id=mrn.pk,
        expected_revision=mrn.revision,
        reason="Example retirement",
        is_active=False,
    )
    assert not selectors.offered_schemes().exists()
    page = client.get(url)
    assert page.status_code == 200 and b'name="value"' not in page.content
    assert page.context["unavailable"] == views.NO_SCHEME


@pytest.mark.parametrize("route", ["identifier-add", "identifier-status", "identifier-correct"])
def test_a_refused_post_on_an_unavailable_page_points_at_no_missing_field(
    client, keeper, female, mrn, route
):
    patient = record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])
    identifier = patient.identifiers.get()
    client.force_login(keeper)
    url = reverse(
        f"patients:{route}", args=[patient.pk if route == "identifier-add" else identifier.pk]
    )
    services.set_patient_status(
        actor=keeper, patient_id=patient.pk, expected_revision=1, is_active=False, reason="X"
    )
    if route == "identifier-status":
        services.set_identifier_status(
            actor=keeper,
            identifier_id=identifier.pk,
            expected_revision=1,
            is_active=False,
            reason="X",
        )
    response = client.post(url, {})
    assert response.status_code == 200 and b"Cannot be" in response.content
    assert b"Check the highlighted field" not in response.content
    assert b'name="value"' not in response.content and b'name="reason"' not in response.content


def test_a_stale_save_on_an_unavailable_page_still_says_why_it_was_refused(
    client, keeper, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])
    old = patient.identifiers.get()
    client.force_login(keeper)
    url = reverse("patients:identifier-correct", args=[old.pk])
    services.correct_identifier(
        actor=keeper,
        identifier_id=old.pk,
        expected_revision=1,
        value="DEMO-OTHER-1",
        issuer="Example source",
        reason="First",
    )
    response = client.post(
        url,
        {
            "value": "DEMO-OTHER-2",
            "issuer": "Example source",
            "reason": "Second",
            "expected_revision": 1,
        },
    )
    assert services.IDENTIFIER_CHANGED.encode() in response.content
    assert b"Check the highlighted field" not in response.content


# --- V12: the list's filter and its rows are one reading ---------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["deactivate", "reactivate"])
def test_a_filtered_list_shows_rows_as_its_filter_found_them(
    client, keeper, female, billing, monkeypatch, change
):
    patient = record_patient(keeper, female)
    if change == "reactivate":
        services.set_patient_status(
            actor=keeper, patient_id=patient.pk, expected_revision=1, is_active=False, reason="X"
        )
    revision = Patient.objects.get(pk=patient.pk).revision
    project = views.facts_rows
    edits = []

    def after_membership_is_read(rows, *args, **kwargs):
        if not edits:
            edits.append(
                Worker(
                    lambda: services.set_patient_status(
                        actor=keeper,
                        patient_id=patient.pk,
                        expected_revision=revision,
                        is_active=change == "reactivate",
                        reason="Example change during paging",
                    )
                )
                .start()
                .join()
            )
        return project(rows, *args, **kwargs)

    monkeypatch.setattr(views, "facts_rows", after_membership_is_read)
    client.force_login(billing)
    wanted = "yes" if change == "deactivate" else "no"
    response = client.get(reverse("patients:list"), {"active": wanted})
    assert response.status_code == 200 and len(edits) == 1
    assert not isinstance(edits[0], Exception), edits[0]
    rows = list(response.context["page_obj"])
    assert len(rows) == 1 and rows[0].is_active == (wanted == "yes")
    assert response.context["page_obj"].paginator.count == 1


# --- V13: a cleaned error message never carries a text parameter -------------------------------


def test_an_interpolated_text_parameter_is_withheld_from_the_message():
    typed = "ExampleSubmittedValue"
    cleaned = messages_only(
        ValidationError(
            "That value is not offered: %(value)s", code="invalid_choice", params={"value": typed}
        )
    ).error_list[0]
    assert (cleaned.code, cleaned.params) == ("invalid_choice", None)
    assert typed not in cleaned.message and WITHHELD in cleaned.message


def test_a_numeric_parameter_still_explains_the_rule():
    try:
        MaxLengthValidator(5)("Example-too-long")
    except ValidationError as error:
        cleaned = messages_only(error).error_list[0]
    assert cleaned.message == "Ensure this value has at most 5 characters (it has 16)."
    assert "Example-too-long" not in cleaned.message


@pytest.mark.parametrize(
    "params",
    [("ExampleTyped",), {"value": "ExampleTyped", "limit": 3}, "ExampleTyped"],
    ids=["positional", "mixed", "single"],
)
def test_every_parameter_shape_is_withheld(params):
    message = "Refused %s" if not isinstance(params, dict) else "Refused %(value)s over %(limit)d"
    cleaned = messages_only(ValidationError(message, params=params)).error_list[0]
    assert "ExampleTyped" not in cleaned.message and cleaned.params is None


def test_a_message_its_parameters_cannot_fill_keeps_its_placeholders():
    cleaned = messages_only(
        ValidationError("Refused %(value)d", params={"value": "ExampleTyped"})
    ).error_list[0]
    assert "ExampleTyped" not in cleaned.message


# --- V13, round 4 verification: a number typed is input too ------------------------------------


def cleaned_error(field, entry):
    """What messages_only makes of the error `field` raises for `entry`."""
    try:
        field.clean(entry)
    except ValidationError as error:
        return messages_only(error).error_list[0]
    raise AssertionError("the entry was accepted")


def test_numeric_validation_keeps_the_rule_limit_and_withholds_the_rejected_input():
    """The reviewer's proof: an ordinary numeric field and validator whose message names both."""
    from django import forms as django_forms
    from django.core.validators import MaxValueValidator

    validator = MaxValueValidator(
        ages.OLDEST_YEARS,
        message="The limit is %(limit_value)d. The entry %(value)s is outside it.",
    )
    entry = str(ages.OLDEST_YEARS + 17)
    cleaned = cleaned_error(django_forms.IntegerField(validators=[validator]), entry)
    assert cleaned.code == "max_value" and cleaned.params is None
    assert f"The limit is {ages.OLDEST_YEARS}." in cleaned.message
    assert entry not in cleaned.message


def test_the_shipped_age_field_keeps_its_limit_and_withholds_the_entry():
    from patients.forms import PatientDetailsForm

    entry = str(ages.OLDEST_YEARS + 17)
    cleaned = cleaned_error(PatientDetailsForm.base_fields["age_years"], entry)
    assert cleaned.code == "max_value" and str(ages.OLDEST_YEARS) in cleaned.message
    assert entry not in cleaned.message


@pytest.mark.parametrize(
    ("validator", "entry", "kept"),
    [
        ("min", "-3", "0"),
        ("show", "1234", "100"),
        ("step", "7", "5"),
    ],
)
def test_a_value_validators_show_value_is_the_input_and_is_withheld(validator, entry, kept):
    from django import forms as django_forms
    from django.core.validators import MaxValueValidator, MinValueValidator, StepValueValidator

    chosen = {
        "min": MinValueValidator(0, message="At least %(limit_value)s, not %(show_value)s."),
        "show": MaxValueValidator(100, message="At most %(limit_value)s, not %(show_value)s."),
        "step": StepValueValidator(5, message="A multiple of %(limit_value)s, not %(value)s."),
    }[validator]
    cleaned = cleaned_error(django_forms.IntegerField(validators=[chosen]), entry)
    assert kept in cleaned.message and entry.lstrip("-") not in cleaned.message.replace(kept, "")


def test_a_decimal_rule_keeps_its_digits_and_withholds_the_entry():
    from django import forms as django_forms

    cleaned = cleaned_error(django_forms.DecimalField(max_digits=4, decimal_places=1), "98765.4")
    assert "4" in cleaned.message and "98765" not in cleaned.message


def test_a_parameter_this_does_not_know_is_withheld_even_as_a_number():
    cleaned = messages_only(
        ValidationError(
            "Entry %(entry)s over %(limit_value)s", params={"entry": 4242, "limit_value": 10}
        )
    ).error_list[0]
    assert "4242" not in cleaned.message and "10" in cleaned.message


def test_positional_numbers_are_withheld():
    cleaned = messages_only(ValidationError("Entry %s over %s", params=(4242, 10))).error_list[0]
    assert "4242" not in cleaned.message
