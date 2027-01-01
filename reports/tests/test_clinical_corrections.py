"""A wrong result of a signed clinical case: who corrects and reviews it, the amendment that prints
it with what it replaces, and what the database refuses whatever writes it. Synthetic data only."""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from functools import partial
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.selectors import case_facts
from cases.status import status_of
from clinical.models import ClinicalOrder, ClinicalResult, ClinicalResultReview
from clinical.selectors import case_panel, results_to_review, waiting_orders
from clinical.tests.test_orders import place
from clinical.tests.test_results import record
from clinical.tests.test_returns import confirm, send_back
from core.models import AuditEvent
from reports import amendments, clinical_fields, data_copy, render, selectors
from reports.models import AmendmentRevision, ReportVersion
from reports.stage import SIGNED_OUT
from reports.tests import test_amendment_staff as page
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, review
from reports.tests.conftest import poppler_program, sign, signed_in
from reports.tests.test_amendment_database import raw_document, raw_issue
from reports.tests.test_amendment_release import opening
from reports.tests.test_amendment_release import review as preview
from reports.tests.test_clinical_release import SPECIMENS
from reports.tests.test_cytology_database import changed
from reports.tests.test_database import at_commit, insert_file
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    submit,
    wait_for_block,
)
from reports.tests.test_review_round1_storage import migrate, restore_release

pytestmark = pytest.mark.django_db

PROTEIN = "clinical:B:PROT"
AMEND = "The signed report still gives the earlier result."
# The page help names the status too, so look for it as the page shows it.
UNREPORTED = "Not in the signed report</span>"
COUNT = "clinical:A:CNT"
TEST = ("clinical", "specimens", 1, "tests", 0)


def line(value, name="Result", unit="", not_given=""):
    return {"name": name, "value": value, "unit": unit, "not_given": not_given}


@pytest.fixture
def signed(signer, synthetic_pdf, case, ready):
    return ReportVersion.objects.get(pk=sign(signer, case).pk)


@pytest.fixture
def correct(recorder, reviewer, ordered):
    """Correct the protein result of specimen B, and review it unless told not to."""

    def make(value, *, reviewed=True, order=ordered[1]):
        latest = order.results.count()
        made = record(recorder, order, value, expected=latest, why=WHY)
        if reviewed:
            review(reviewer, order, result=latest + 1)
        return made

    return make


def protein_of(body):
    return body["clinical"]["specimens"][1]["tests"][0]


# --- The whole way --------------------------------------------------------------------------------


def test_a_corrected_result_is_reviewed_and_amended_with_what_it_replaces(
    signer, viewer_signer, case, signed, correct, ordered, recorder, reviewer
):
    original = selectors.version_content(viewer_signer, signed.number)
    made = correct("Negative")
    assert status_of(signer, case) == SIGNED_OUT
    second = amendment(signer, case, signed, reason=WHY, values=[(PROTEIN, str(made.pk))])
    body = selectors.version_content(viewer_signer, second.number)
    assert body["amendment"]["changes"] == ["Result of Protein (specimen B)"]
    assert body["clinical"]["format"] == "pl.clinical-results/1"
    assert protein_of(body) == {
        "code": "PROT",
        "name": "Protein",
        "fields": [line("Negative")],
        "corrections": [{"replaced": [line("Trace")], "corrected_in": second.number}],
    }
    assert body["clinical"]["specimens"][0] == SPECIMENS[0]
    # The first report is still what was signed, and the case is still signed out.
    assert selectors.version_content(viewer_signer, signed.number) == original
    assert status_of(signer, case) == SIGNED_OUT
    # Neither the report nor the history names who recorded or reviewed it, or gives the value.
    assert recorder.username not in str(body) and reviewer.username not in str(body)
    events = str(list(AuditEvent.objects.values_list("before", "after")))
    assert "Negative" not in events and "Trace" not in events
    assert clinical_fields.unreported(case.pk) == set()


def test_a_later_correction_keeps_every_earlier_one(
    signer, viewer_signer, case, signed, correct, ordered, recorder, reviewer
):
    second = amendment(
        signer, case, signed, reason=WHY, values=[(PROTEIN, str(correct("Negative").pk))]
    )
    record(recorder, ordered[0], Decimal("114.5"), "None", "", expected=1, why=WHY)
    review(reviewer, ordered[0], result=2)
    count = ClinicalResult.objects.get(order=ordered[0], sequence=2)
    third = amendment(signer, case, second, reason=WHY, values=[(COUNT, str(count.pk))])
    body = selectors.version_content(viewer_signer, third.number)
    kept = {"replaced": [line("Trace")], "corrected_in": second.number}
    assert protein_of(body)["corrections"] == [kept]
    cells = body["clinical"]["specimens"][0]["tests"][0]
    assert [row["value"] for row in cells["fields"]] == ["114.5", "None", ""]
    assert cells["corrections"] == [
        {"replaced": SPECIMENS[0]["tests"][0]["fields"], "corrected_in": third.number}
    ]
    # The same test again: what the first correction replaced stays in the report.
    again = amendment(signer, case, third, reason=WHY, values=[(PROTEIN, str(correct("1+").pk))])
    body = selectors.version_content(viewer_signer, again.number)
    assert protein_of(body)["fields"] == [line("1+")]
    assert protein_of(body)["corrections"] == [
        kept,
        {"replaced": [line("Negative")], "corrected_in": again.number},
    ]


def test_versions_after_a_correction_carry_it(signer, viewer_signer, case, signed, correct):
    added = addendum(signer, case, signed, text="Synthetic note.")
    second = amendment(
        signer, case, signed, reason=WHY, values=[(PROTEIN, str(correct("Negative").pk))]
    )
    given = protein_of(selectors.version_content(viewer_signer, second.number))
    after = addendum(signer, case, second, text="Another note.")
    # An older addendum is amended from the latest corrected report.
    other = amendment(signer, case, added, values=[("site:B", "Another site")])
    for made in (after, other):
        body = selectors.version_content(viewer_signer, made.number)
        assert protein_of(body) == given, made.number


def test_a_correction_that_says_the_same_changes_no_report(signer, case, signed, correct):
    correct("Negative")
    latest = correct("Trace")
    assert clinical_fields.unreported(case.pk) == set()
    with pytest.raises(ValidationError):
        saved(signer, case, signed, values=[(PROTEIN, str(latest.pk))])


# --- What is refused ------------------------------------------------------------------------------


def test_only_the_latest_reviewed_result_is_chosen(
    signer, case, signed, correct, reviewer, ordered
):
    first = ClinicalResult.objects.get(order=ordered[1], sequence=1)
    waiting = correct("Negative", reviewed=False)
    other = ClinicalResult.objects.get(order=ordered[0])
    for value in (waiting.pk, first.pk, other.pk, 10**6, "Negative", f"0{waiting.pk}", ""):
        with pytest.raises(ValidationError):
            saved(signer, case, signed, values=[(PROTEIN, str(value))])
    review(reviewer, ordered[1], result=2)
    assert saved(signer, case, signed, values=[(PROTEIN, str(waiting.pk))])
    for key in ("clinical:A:PROT", "clinical:C:PROT", "clinical:B", COUNT):
        with pytest.raises(ValidationError):
            amendments.save_amendment(
                **opening(signer, case, signed),
                expected_revision=2,
                source_id=signed.pk,
                values=[(key, str(waiting.pk))],
            )


def test_a_result_corrected_again_stops_the_reviewed_draft(signer, case, signed, correct):
    values = [(PROTEIN, str(correct("Negative").pk))]
    saved(signer, case, signed, values=values)
    with signed_in(signer):
        seen = preview(signer, case, signed).seen
    correct("1+", reviewed=False)
    with pytest.raises(ValidationError):
        amendment(signer, case, signed, seen=seen)
    with signed_in(signer):
        (field,) = [
            row
            for row in amendments.amendment_editor(signer, case.pk, signed.pk).fields
            if row.result
        ]
    assert field.choices == () and field.unavailable(dict(values))
    assert ReportVersion.objects.count() == 1


def test_a_correction_the_review_did_not_show_needs_another_look(
    signer, reviewer, case, signed, correct, ordered
):
    """The amendment changes only a site: it is not signed over a result nobody saw."""
    saved(signer, case, signed)
    with signed_in(signer):
        seen = preview(signer, case, signed).seen
    correct("Negative", reviewed=False)
    with pytest.raises(ValidationError):
        amendment(signer, case, signed, seen=seen)
    with signed_in(signer):
        seen = preview(signer, case, signed).seen
    review(reviewer, ordered[1], result=2)
    with pytest.raises(ValidationError):
        amendment(signer, case, signed, seen=seen)
    with signed_in(signer):
        seen = preview(signer, case, signed).seen
    assert amendment(signer, case, signed, seen=seen).sequence == 2


def test_the_people_who_may_correct_and_review_stay_the_same(
    accessioner, recorder, reviewer, signer, signed, ordered, parts, protein
):
    with pytest.raises(PermissionDenied):
        record(accessioner, ordered[1], "Negative", expected=1, why=WHY)
    with pytest.raises(ValidationError):  # a correction needs a reason
        record(recorder, ordered[1], "Negative", expected=1)
    with pytest.raises(ValidationError):  # and names the result it was typed over
        record(recorder, ordered[1], "Negative", expected=0, why=WHY)
    record(recorder, ordered[1], "Negative", expected=1, why=WHY)
    for person in (recorder, signer):
        with pytest.raises((PermissionDenied, ValidationError)):
            review(person, ordered[1], result=2)
    review(reviewer, ordered[1], result=2)
    # A signed case still takes no new test.
    with pytest.raises(ValidationError):
        place(accessioner, parts[0], protein)


# --- What the database refuses --------------------------------------------------------------------


def test_the_database_builds_the_corrected_test_itself(
    signer, viewer_signer, case, signed, correct
):
    head = saved(signer, case, signed, reason=WHY, values=[(PROTEIN, str(correct("Negative").pk))])
    valid = raw_document(head, signer, head.saved_at)
    without = {key: value for key, value in protein_of(valid).items() if key != "corrections"}
    made = (*TEST, "corrections", 0)
    for path, value in (
        (TEST, without),
        ((*TEST, "fields", 0, "value"), "Trace"),
        ((*made, "replaced", 0, "value"), "Negative"),
        ((*made, "replaced"), []),
        ((*made, "corrected_in"), signed.number),
        ((*made, "corrected_in"), ""),
        ((*TEST, "corrections"), []),
        ((*TEST, "corrections"), protein_of(valid)["corrections"] * 2),
        ((*TEST, "name"), "Another test"),
        (("clinical", "specimens", 0, "tests", 0, "fields", 0, "value"), "14.15"),
        (("amendment", "changes"), ["Site (B)"]),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(head, signer, document=changed(valid, path, value))
    assert ReportVersion.objects.count() == 1
    key = raw_issue(head, signer, document=valid)
    insert_file(key)
    at_commit()
    number = ReportVersion.objects.get(pk=key).number
    assert protein_of(selectors.version_content(viewer_signer, number))["fields"] == [
        line("Negative")
    ]


def test_the_database_refuses_a_choice_it_cannot_rebuild(
    signer, reviewer, case, signed, correct, ordered
):
    waiting = correct("Negative", reviewed=False)
    head = saved(signer, case, signed)
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=3, changes=["Result of Protein (specimen B)"])
    first = ClinicalResult.objects.get(order=ordered[1], sequence=1)
    other = ClinicalResult.objects.get(order=ordered[0])

    def write(value, key=PROTEIN, **changes):
        with transaction.atomic():
            AmendmentRevision.objects.create(**{**row, "amendment_values": {key: value}, **changes})

    for value in (waiting.pk, first.pk, other.pk, "Negative", "", None):
        with pytest.raises(DatabaseError):
            write(value if value is None else str(value))
    review(reviewer, ordered[1], result=2)
    # The draft was saved before the review of the result it chooses.
    with pytest.raises(DatabaseError, match="after its review"):
        write(str(waiting.pk))
    reviewed = ClinicalResultReview.objects.get(result=waiting).reviewed_at
    with pytest.raises(DatabaseError):
        write(str(waiting.pk), key="clinical:A:PROT", saved_at=reviewed)
    with pytest.raises(DatabaseError):
        write(str(waiting.pk), saved_at=reviewed, changes=["Site (B)"])
    write(str(waiting.pk), saved_at=reviewed)


def test_a_raw_first_result_of_a_signed_case_is_still_refused(recorder, signed, ordered):
    with pytest.raises(DatabaseError), transaction.atomic():
        ClinicalResult.objects.create(
            order=ordered[1],
            sequence=1,
            recorded_at=signed.signed_at,
            recorded_by=recorder,
        )
    assert ClinicalResult.objects.filter(order=ordered[1]).count() == 1


# --- What the report gives ------------------------------------------------------------------------


def test_the_printed_report_and_its_data_copy_give_both_results(
    renderer, signer, viewer_signer, case, ready, recorder, reviewer, ordered
):
    first = ReportVersion.objects.get(pk=sign(signer, case).pk)
    record(recorder, ordered[0], Decimal("114.5"), "None", "", expected=1, why=WHY)
    review(reviewer, ordered[0], result=2)
    result = ClinicalResult.objects.get(order=ordered[0], sequence=2)
    made = amendment(signer, case, first, reason=WHY, values=[(COUNT, str(result.pk))])
    _facts, pdf = selectors.version_pdf(viewer_signer, made.number)
    text = " ".join(
        subprocess.check_output([poppler_program("pdftotext"), "-layout", "-", "-"], input=pdf)
        .decode()
        .split()
    )
    assert "Hemoglobin: 114.5 g/L" in text
    assert f"Corrected in {made.number}. Earlier values: Hemoglobin, replaced: 141.5 g/L" in text
    # A line that did not change is not repeated.
    assert text.count("Clots:") == 1
    _facts, copy = selectors.version_data(viewer_signer, made.number)
    (section,) = [
        row
        for row in data_copy.json.loads(copy)["sections"]
        if row["section"] == "clinical_results"
    ]
    test = section["specimens"][0]["tests"][0]
    assert [row["value"] for row in test["results"]] == ["114.5", "None", None]
    (correction,) = test["corrections"]
    assert correction["version"] == made.number
    assert [(row["name"], row["value"]) for row in correction["replaced_results"]] == [
        ("Hemoglobin", "141.5")
    ]
    assert section["specimens"][1]["tests"][0]["corrections"] == []


def test_every_replaced_value_says_so_on_any_page(renderer, viewer_signer, case, ready):
    """A long correction runs over a page: a value on the next one must not pass for current."""
    content = selectors.preview_content(viewer_signer, case.pk, reveal=True).content
    test = content["clinical"]["specimens"][0]["tests"][0]
    names = [f"Field {number:02}" for number in range(40)]
    test["fields"] = [line(f"now-{name[-2:]}", name) for name in names]
    test["corrections"] = [
        {"corrected_in": "X-R2", "replaced": [line(f"first-{name[-2:]}", name) for name in names]},
        {"replaced": [line(f"then-{name[-2:]}", name) for name in names]},
    ]
    printed = subprocess.check_output(
        [poppler_program("pdftotext"), "-layout", "-", "-"], input=render.render_pdf(content)
    ).decode()
    old = [row for row in printed.splitlines() if "first-" in row or "then-" in row]
    assert len(old) == 80 and all(", replaced:" in row for row in old)
    assert printed.index("Corrected in this version") < printed.index("Corrected in X-R2")
    assert not any(", replaced" in row for row in printed.splitlines() if "now-" in row)


# --- The pages ------------------------------------------------------------------------------------


def test_the_lists_and_the_case_page_follow_a_correction(
    client, recorder, reviewer, signer, case, signed, correct, ordered
):
    url = reverse("cases:detail", args=[case.pk])
    form = reverse("clinical:result", args=[case.pk, ordered[1].pk])
    client.force_login(recorder)
    before = client.get(url).content.decode()
    assert form in before and UNREPORTED not in before
    assert "The report of this case is signed" in client.get(form).content.decode()
    waiting = correct("Negative", reviewed=False)
    text = client.get(url).content.decode()
    assert text.count(UNREPORTED) == 1
    assert not waiting_orders(recorder).exists()
    client.force_login(reviewer)
    listed = client.get(reverse("clinical:to-review")).content.decode()
    assert case.number in listed and "Correction · Report signed" in listed
    (row,) = results_to_review(reviewer)
    assert row.pk == waiting.pk and row.signed
    form = reverse("clinical:review", args=[case.pk, ordered[1].pk])
    assert "The report of this case is signed" in client.get(form).content.decode()
    answer = client.post(form, {"result": 2}, follow=True)
    assert AMEND in answer.content.decode()
    assert not results_to_review(reviewer).exists()
    assert UNREPORTED in client.get(url).content.decode()
    amendment(signer, case, signed, reason=WHY, values=[(PROTEIN, str(waiting.pk))])
    assert UNREPORTED not in client.get(url).content.decode()


def test_a_correction_of_a_signed_result_is_returned_and_answered(
    client, recorder, reviewer, signer, viewer_signer, case, signed, correct, ordered
):
    order = ordered[1]
    original = selectors.version_content(viewer_signer, signed.number)
    # What was signed is reviewed: it is corrected, not returned.
    with pytest.raises(ValidationError, match="reviewed already"), transaction.atomic():
        send_back(reviewer, order)
    correct("Negative", reviewed=False)
    client.force_login(reviewer)
    form = reverse("clinical:return", args=[case.pk, order.pk])
    assert "The report of this case is signed" in client.get(form).content.decode()
    send_back(reviewer, order, 2)
    assert not results_to_review(reviewer).exists()
    (waiting,) = waiting_orders(recorder)
    assert waiting.pk == order.pk and waiting.signed and waiting.returned_at
    client.force_login(recorder)
    listed = client.get(reverse("clinical:work")).content.decode()
    assert case.number in listed and "Report signed" in listed and "Answer return" in listed
    confirm(recorder, order, 2)
    assert not waiting_orders(recorder).exists()
    send_back(reviewer, order, 2, steps=2)
    record(recorder, order, "1+", expected=2, why=WHY, steps=3)
    assert clinical_fields.unreported(case.pk) == {order.pk}
    review(reviewer, order, result=3)
    assert clinical_fields.unreported(case.pk) == {order.pk}
    assert status_of(signer, case) == SIGNED_OUT
    assert selectors.version_content(viewer_signer, signed.number) == original


def test_an_open_case_says_nothing_about_a_signed_report(client, recorder, case, ready, ordered):
    client.force_login(recorder)
    text = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert UNREPORTED not in text
    text = client.get(reverse("clinical:result", args=[case.pk, ordered[1].pk])).content.decode()
    assert "The report of this case is signed" not in text


def test_the_amendment_page_offers_the_reviewed_correction(
    client, signer, case, signed, correct, recorder, reviewer, ordered
):
    client.force_login(signer)
    url = page.address(signed)
    assert client.post(url, page.opening(reason=WHY)).url == url
    text = client.get(url).content.decode()
    assert "<legend>Corrected clinical results" not in text and PROTEIN not in text
    waiting = correct("Negative", reviewed=False)
    text = client.get(url).content.decode()
    assert "Waiting for review" in text and "Negative" not in text
    assert "No reviewed correction is available to select." not in text
    review(reviewer, ordered[1], result=2)
    shown = client.get(url)
    form = shown.context["form"]
    text = shown.content.decode()
    assert dict(form.fields[PROTEIN].choices)[str(waiting.pk)]
    for part in ("Negative", "Trace", WHY):
        assert part in text, part
    values = {PROTEIN: str(waiting.pk), "reason": WHY}
    assert client.post(url, page.entries(signed, **values)).url == url
    checked = page.review(client, signed, **values)
    text = checked.content.decode()
    assert "Corrected results" in text and "Negative" in text and "Trace" in text
    # Corrected again after the review: the page stops and says why.
    correct("1+", reviewed=False)
    stopped = page.confirm(client, signed, page.evidence(checked))
    text = stopped.content.decode()
    assert "Clinical results changed" in text and not stopped.context["can_review"]
    assert ReportVersion.objects.count() == 1
    review(reviewer, ordered[1], result=3)
    latest = ClinicalResult.objects.get(order=ordered[1], sequence=3)
    values[PROTEIN] = str(latest.pk)
    assert client.post(url, page.entries(signed, revision=2, **values)).url == url
    checked = page.review(client, signed, revision=3, **values)
    done = page.confirm(client, signed, page.evidence(checked), revision=3)
    assert done.status_code == 302 and ReportVersion.objects.count() == 2


def test_an_amendment_that_leaves_a_correction_out_says_so(client, signer, case, signed, correct):
    made = correct("Negative")
    client.force_login(signer)
    url = page.address(signed)
    client.post(url, page.opening(reason=WHY))
    values = {"site:B": "Another site", "reason": WHY}
    assert client.post(url, page.entries(signed, **values, **{PROTEIN: ""})).url == url
    left = page.review(client, signed, **values, **{PROTEIN: ""})
    assert left.context["uncorrected_results"] == ["Result of Protein (specimen B)"]
    assert "Each has a later result on the case" in left.content.decode()
    values[PROTEIN] = str(made.pk)
    assert client.post(url, page.entries(signed, revision=2, **values)).url == url
    left = page.review(client, signed, revision=3, **values)
    assert "Each has a later result on the case" not in left.content.decode()


def test_a_correction_made_as_the_review_is_drawn_is_named(
    client, signer, case, signed, correct, monkeypatch
):
    """The page reads the draft and then the review: it names what the review read."""
    client.force_login(signer)
    url = page.address(signed)
    client.post(url, page.opening(reason=WHY))
    values = {"site:B": "Another site", "reason": WHY}
    client.post(url, page.entries(signed, **values))
    reading = amendments.preview_amendment

    def late(*args, **kwargs):
        correct("Negative")
        return reading(*args, **kwargs)

    monkeypatch.setattr(amendments, "preview_amendment", late)
    shown = page.review(client, signed, **values)
    assert shown.context["uncorrected_results"] == ["Result of Protein (specimen B)"]


def test_a_result_corrected_again_while_the_editor_is_open(client, signer, case, signed, correct):
    """The field is gone when the page is sent. An untouched one stops nothing; a choice does."""
    made = correct("Negative")
    client.force_login(signer)
    url = page.address(signed)
    client.post(url, page.opening(reason=WHY))
    correct("1+", reviewed=False)
    values = {"site:B": "Another site", "reason": WHY}
    refused = client.post(url, page.entries(signed, **values, **{PROTEIN: str(made.pk)}))
    assert clinical_fields.RESULT_CHANGED in refused.content.decode()
    assert refused.context["form"]["site:B"].value() == "Another site"
    assert client.post(url, page.entries(signed, **values, **{PROTEIN: ""})).url == url


def test_a_correction_back_to_the_signed_value_asks_for_no_amendment(
    client, reviewer, case, signed, correct, ordered
):
    client.force_login(reviewer)
    form = reverse("clinical:review", args=[case.pk, ordered[1].pk])
    for number, value, asked in ((2, "Negative", True), (3, "Trace", False)):
        correct(value, reviewed=False)
        answer = client.post(form, {"result": number}, follow=True).content.decode()
        assert "Result marked reviewed." in answer
        assert (AMEND in answer) == asked, value


def test_the_version_page_and_the_portal_copy_show_what_was_replaced(
    client, signer, viewer_signer, case, signed, correct
):
    made = amendment(
        signer, case, signed, reason=WHY, values=[(PROTEIN, str(correct("Negative").pk))]
    )
    client.force_login(viewer_signer)
    text = client.get(reverse("reports:version", args=[made.number])).content.decode()
    assert f"Corrected in {made.number}. Earlier values:" in text and "Result, replaced" in text
    first = client.get(reverse("reports:version", args=[signed.number])).content.decode()
    assert "Earlier values:" not in first


def test_the_case_panel_reads_as_many_queries_for_any_number_of_corrections(
    django_assert_max_num_queries, viewer_signer, case, signed, correct, recorder, reviewer, ordered
):
    correct("Negative")
    facts = case_facts(viewer_signer, case.pk, clinical=True)
    with CaptureQueriesContext(connection) as one:
        case_panel(viewer_signer, facts)
    record(recorder, ordered[0], Decimal("114.5"), "None", "", expected=1, why=WHY)
    review(reviewer, ordered[0], result=2)
    with django_assert_max_num_queries(len(one)):
        case_panel(viewer_signer, facts)


# --- Concurrency and upgrade ----------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_an_amendment_waiting_for_a_correction_decides_from_it(
    signer, case, signed, correct, recorder, ordered
):
    saved(signer, case, signed, values=[(PROTEIN, str(correct("Negative").pk))])
    with signed_in(signer):
        seen = preview(signer, case, signed).seen
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            record(recorder, ordered[1], "1+", expected=2, why=WHY)
            pid, waiting = submit(pool, partial(amendment, signer, case, signed, seen=seen))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError):
            waiting.result(timeout=WAIT)
    assert ReportVersion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("amended", [False, True])
def test_the_migration_is_reversed_only_until_a_signed_result_is_corrected(
    signer, case, signed, correct, amended
):
    with restore_release():
        migrate(("reports", "0028_clinical_release"))
        migrate(("reports", "0029_clinical_corrections"))
        made = correct("Negative")
        if amended:
            with patch("reports.opening.record"):  # its table (reports.0031) is later still
                amendment(signer, case, signed, reason=WHY, values=[(PROTEIN, str(made.pk))])
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0029"):
            migrate(("reports", "0028_clinical_release"))
        assert ClinicalOrder.objects.filter(cancelled_at=None).count() == 2
