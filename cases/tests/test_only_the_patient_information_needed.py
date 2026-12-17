"""Only the patient information the task needs (review CC-05, CC-07, CC-08, CC-09, CC-10): the
services select and return the facts of the operation and nothing else; a diagnostic report built
from a service's locals shows no label; an access record is written for the protected value
actually served, once; the move finder keeps no exact identifier on the page; the move comparison
shows ages at the collection, as the move stores them. The independent review's reproductions are
adopted. Synthetic data only."""

# The page tests' fixtures `case` and `other` are imported by name.
# ruff: noqa: F811

from datetime import date, datetime, time, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import override_settings
from django.test.html import Element, parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.views.debug import SafeExceptionReporterFilter, get_exception_reporter_class

from cases import corrections
from cases.days import laboratory_zone
from cases.models import Case, Part
from cases.services import accession_case
from cases.tests import issued
from cases.tests.test_correction_services import correct, correct_part, move
from cases.tests.test_corrections import REASON, details_of
from core.models import AccessKind, AccessRecord
from patients.ages import age_text
from patients.services import add_identifier

from .test_correction_pages import case, other  # noqa: F401

pytestmark = pytest.mark.django_db

LABEL = "Synthetic container label 47"
COLLECTION = date(2025, 2, 4)


def at(day, hour):
    return datetime.combine(day, time(hour), tzinfo=laboratory_zone())


@pytest.fixture
def review_case(accession_args, accessioner):
    args = accession_args(
        collected_on=COLLECTION, received_at=at(COLLECTION + timedelta(days=1), 15)
    )
    args["parts"][0].update(removed_at=at(COLLECTION, 12), container_label=LABEL)
    return Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)


# --- CC-05: the comparison's ages are those on the collection date ----------------------------


def test_move_comparison_uses_collection_year(
    client, accessioner, accession_args, supervisor, patient, other
):
    collection = date(2012, 7, 20)
    case = Case.objects.get(
        pk=accession_case(actor=accessioner, **accession_args(collected_on=collection)).pk
    )
    client.force_login(supervisor)
    page = client.post(
        reverse("cases:move", args=[case.pk]),
        {
            "step": "choose",
            "patient_lookup": other.number,
            "patient": f"{other.pk}.{other.revision}",
        },
    )
    assert page.status_code == 200
    expected = tuple(age_text(person.birth_date, collection) for person in (patient, other))
    observed = tuple(page.context[side].age_text for side in ("current", "chosen"))
    assert observed == expected


# --- CC-07: only the columns the change needs, and nothing marked handed back -----------------


def test_ordinary_count_correction_only_fetches_required_columns(accessioner, case):
    part = case.parts.get()
    # The evidence a keeper's page carries (a keeper without the permission: no label).
    shown = issued.part_evidence(accessioner, case.pk, part.pk, label=None)
    with CaptureQueriesContext(connection) as captured:  # the service's own reads only
        corrections.correct_part(
            actor=accessioner,
            case_id=case.pk,
            part_id=part.pk,
            shown=shown,
            reason="Counted again.",
            containers=2,
        )
    projections = [
        q["sql"].split(" FROM ", 1)[0]
        for q in captured.captured_queries
        if q["sql"].startswith("SELECT ")
    ]
    unnecessary = {
        column
        for column in (
            '"cases_part"."container_label"',
            '"cases_case"."age_value"',
            '"cases_case"."age_unit"',
        )
        if any(column in columns for columns in projections)
    }
    assert not unnecessary, [
        q["sql"][:400] for q in captured.captured_queries if "container_label" in q["sql"]
    ]


@pytest.mark.parametrize("action", ("correct", "move", "part"))
def test_service_result_to_routine_writer_contains_only_unmarked_facts(
    action, case, patient, other, accessioner, viewer_accessioner, make_user
):
    if action == "correct":
        result = correct(
            accessioner, case, details={"collected_on": case.collected_on - timedelta(days=2)}
        )
    elif action == "part":
        result = correct_part(viewer_accessioner, case, case.parts.get(), container_label="New 9")
    else:
        operator = make_user("review-supervisor-without-grant", "supervisor")
        result = move(operator, case, patient, other)
    attached = set(vars(result))
    for marked in ("previous_age_value", "previous_age_unit", "previous_container_label"):
        assert marked not in attached, (action, marked)


# --- CC-08: a report built without a request shows no label ----------------------------------


@pytest.mark.parametrize("encoding", ("text", "html"))
@override_settings(DEBUG=False)
def test_standalone_part_validation_report_withholds_label(
    case, viewer_accessioner, monkeypatch, encoding
):
    marker = "INVENTED-REPLACEMENT-LABEL-REDUCTION"
    part = case.parts.get()
    monkeypatch.setattr(SafeExceptionReporterFilter, "get_safe_settings", lambda self: {})
    shown = issued.part_evidence(viewer_accessioner, case.pk, part.pk)
    try:
        corrections.correct_part(  # the report starts at the service's own frame
            actor=viewer_accessioner,
            case_id=case.pk,
            part_id=part.pk,
            shown=shown,
            reason="Label rechecked.",
            container_label=marker,
            removed_at=case.received_at + timedelta(minutes=1),
        )
    except ValidationError as error:
        reporter = get_exception_reporter_class(None)(
            None, type(error), error, error.__traceback__.tb_next
        )
        report = (
            reporter.get_traceback_html() if encoding == "html" else reporter.get_traceback_text()
        )
        assert marker not in report
    else:
        pytest.fail("A part removed after receipt should be refused.")


# --- CC-09: one access record for the stored label actually served ----------------------------


def test_redisplaying_the_typed_label_does_not_record_a_second_read_of_the_stored_label(
    client, review_case, viewer_accessioner
):
    part = review_case.parts.get()
    url = reverse("cases:correct-part", args=[review_case.pk, part.pk])
    client.force_login(viewer_accessioner)
    page = client.get(url)
    assert page.status_code == 200 and LABEL.encode() in page.content
    reads = AccessRecord.objects.filter(
        account=viewer_accessioner,
        kind=AccessKind.REVEALED,
        object_type="cases.part",
        object_id=str(part.pk),
    )
    assert reads.count() == 1
    form = page.context["form"]
    data = {f.name: f.value() if f.value() is not None else "" for f in form.hidden_fields()}
    data.update(
        reason="",
        site_text=part.site_text,
        laterality=part.laterality,
        procedure=part.procedure_id,
        fixative=part.fixative_id,
        containers=part.containers,
        pieces="",
        removed_at="2025-02-04T12:00",
        fixed_at="",
        container_label="Synthetic replacement label 93",
    )
    retry = client.post(url, data)
    assert retry.status_code == 200 and retry.context["form"].errors["reason"]
    assert data["container_label"].encode() in retry.content and LABEL.encode() not in retry.content
    assert reads.count() == 1


# --- CC-10: the move finder keeps no exact identifier on the page ------------------------------


def uncleared_lookup(node, identifier, cleared=False):
    if not isinstance(node, Element):
        return False
    attrs = dict(node.attributes)
    cleared = cleared or "data-vr-forget-content" in attrs
    if (
        node.name == "input"
        and attrs.get("value") == identifier
        and attrs.get("name") == "patient_lookup"
    ):
        return not cleared
    return any(uncleared_lookup(child, identifier, cleared) for child in node.children)


def test_exact_identifier_on_the_move_finder_is_scrubbed_or_cleared_when_leaving(
    client, case, other, mrn, supervisor
):
    identifier = "SYNTH-REVIEW-FINDER-17"
    add_identifier(
        actor=supervisor, patient_id=other.pk, scheme=mrn.pk, issuer="", value=identifier
    )
    client.force_login(supervisor)
    found = client.post(
        reverse("cases:move", args=[case.pk]), {"find": "1", "patient_lookup": identifier}
    )
    assert found.status_code == 200 and other.number.encode() in found.content
    assert "no-store" in found["Cache-Control"]
    html = found.content.decode()
    if identifier in html:
        assert not uncleared_lookup(parse_html(html), identifier)


# --- CC-07: no correction selects the exact age unless it changes the collection day ----------

AGE = ('"cases_case"."age_value"', '"cases_case"."age_unit"')
LABEL_COLUMN = '"cases_part"."container_label"'


def selected(captured):
    """The select lists of the SELECT statements captured (what each statement fetched)."""
    return [
        q["sql"].split(" FROM ", 1)[0]
        for q in captured.captured_queries
        if q["sql"].lstrip().upper().startswith("SELECT")
    ]


def fetched(captured, columns):
    return {column for column in columns if any(column in s for s in selected(captured))}


@pytest.mark.parametrize("name", ["reference", "priority"])
def test_non_age_correction_reads_no_exact_age(name, case, accessioner, stat):
    """The review's reproduction (CC-07), adopted; the evidence is issued before the capture."""
    changed = (
        {"submitter_reference": "REVIEW-CHANGE"} if name == "reference" else {"priority": stat.pk}
    )
    values = details_of(case, **changed)
    shown = issued.case_evidence(accessioner, case.pk)
    with CaptureQueriesContext(connection) as queries:
        corrections.correct_case(
            actor=accessioner,
            case_id=case.pk,
            shown=shown,
            reason="Synthetic intake correction.",
            **values,
        )
    selected_lists = [
        q["sql"].split(" FROM ", 1)[0] for q in queries if q["sql"].startswith("SELECT")
    ]
    columns = [
        c
        for c in ("age_unit", "age_value")
        if any(f'"cases_case"."{c}"' in s for s in selected_lists)
    ]
    assert not columns, "An unrelated edit selected marked columns: " + ", ".join(columns)


CASE_CHANGES = {
    "site": lambda case, f: f["clinic_site"].pk,
    "ordering_clinician": lambda case, f: f["clinician"].pk,
    "submitter_reference": lambda case, f: "SYN-REV-19",
    "priority": lambda case, f: f["stat"].pk,
    "collected_on": lambda case, f: case.collected_on - timedelta(days=1),
    "collected_time": lambda case, f: time(0, 0),
    "received_at": lambda case, f: case.received_at + timedelta(minutes=1),
    "received_by": lambda case, f: f["supervisor"].pk,
    "received_via": lambda case, f: "mail",
    "clinical_history": lambda case, f: "Reviewed synthetic requisition.",
    "clinical_diagnosis": lambda case, f: "Synthetic narrative.",
    "requisition_codes": lambda case, f: "SYN-1",
}


@pytest.mark.parametrize("field", list(CASE_CHANGES))
def test_a_case_correction_selects_the_exact_age_only_for_a_new_collection_day(
    field, case, accessioner, supervisor, clinic_site, clinician, stat
):
    fixtures = {
        "clinic_site": clinic_site,
        "clinician": clinician,
        "stat": stat,
        "supervisor": supervisor,
    }
    case = Case.objects.get(pk=case.pk)
    values = details_of(case, **{field: CASE_CHANGES[field](case, fixtures)})
    shown = issued.case_evidence(accessioner, case.pk)
    with CaptureQueriesContext(connection) as captured:
        record = corrections.correct_case(
            actor=accessioner, case_id=case.pk, shown=shown, reason=REASON, **values
        )
    assert field in record.fields
    assert bool(fetched(captured, AGE)) == (field == "collected_on"), fetched(captured, AGE)
    assert not fetched(captured, [LABEL_COLUMN])


PART_CHANGES = {
    "site_text": lambda part, f: "Synthetic second site",
    "laterality": lambda part, f: "right",
    "procedure": lambda part, f: f["excision"].pk,
    "fixative": lambda part, f: f["second_fixative"].pk,
    "containers": lambda part, f: part.containers + 1,
    "pieces": lambda part, f: 2,
    "removed_at": lambda part, f: part.case.received_at - timedelta(minutes=10),
    "fixed_at": lambda part, f: part.case.received_at - timedelta(minutes=5),
    "container_label": lambda part, f: "Invented second label",
}


@pytest.mark.parametrize("field", list(PART_CHANGES))
def test_a_part_correction_selects_no_exact_age_and_the_label_only_to_change_it(
    field, case, accessioner, viewer_accessioner, excision, formalin
):
    fixtures = {
        "excision": excision,
        "second_fixative": type(formalin).objects.create(code="SYN-B", name="Synthetic B"),
    }
    part = Part.objects.select_related("case").get(case=case)
    holder = field == "container_label"
    actor = viewer_accessioner if holder else accessioner
    shown = issued.part_evidence(actor, case.pk, part.pk, **({} if holder else {"label": None}))
    with CaptureQueriesContext(connection) as captured:
        record = corrections.correct_part(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            shown=shown,
            reason=REASON,
            **{field: PART_CHANGES[field](part, fixtures)},
        )
    assert field in record.fields
    assert not fetched(captured, AGE)
    assert bool(fetched(captured, [LABEL_COLUMN])) == holder


def test_a_cancellation_selects_no_exact_age(case, accessioner):
    shown = issued.case_evidence(accessioner, case.pk, form="cancel")
    with CaptureQueriesContext(connection) as captured:
        corrections.cancel_case(actor=accessioner, case_id=case.pk, shown=shown, reason=REASON)
    assert not fetched(captured, (*AGE, LABEL_COLUMN))
