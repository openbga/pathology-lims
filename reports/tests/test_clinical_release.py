"""A clinical case's report: when the case is ready, who signs it, what the report and its later
versions give, and what the database refuses whatever writes it. Synthetic data only."""

import subprocess
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.roles import PATIENT_CAPABILITY
from cases.models import Case, ClinicalSpecimen, StageChange
from cases.services import CLOSED
from cases.status import status_of
from catalog.clinical_models import ResultKind
from catalog.clinical_tests import add_field
from catalog.services import create_remote_site, update_specimen_type
from clients.models import PortalAccess
from clinical.models import ClinicalOrder, ClinicalResult, ClinicalResultReview
from clinical.results import Limit
from clinical.tests.conftest import allow_results, allow_review
from clinical.tests.test_orders import cancel, place
from clinical.tests.test_results import NO_RESULT, record, without
from clinical.tests.test_returns import confirm, look, send_back
from core.lab_profile import save_call_log_placement
from core.models import AuditEvent, CallLogPlacement
from histology.status import READY_FOR_REVIEW
from reports import calls, clinical_release, data_copy, render, selectors
from reports.models import ReportVersion
from reports.stage import SIGNED_OUT
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, cancel_with_result, review
from reports.tests.conftest import (
    PASSWORD,
    grant_sign_out,
    nothing_signed,
    poppler_program,
    seen_by,
    sign,
)
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording
from reports.tests.test_cytology_database import changed, original_body
from reports.tests.test_database import at_commit, insert_file, insert_version
from reports.tests.test_remote_sites import sign_from
from reports.tests.test_review_round1_storage import migrate, restore_release
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


def blockers(user, case):
    return " ".join(selectors.preview_content(user, case.pk).blockers)


SPECIMENS = [
    {
        "designator": "A",
        "specimen_type": "Serum",
        "rejected": False,
        "tests": [
            {
                "code": "CNT",
                "name": "Cell count",
                "fields": [
                    {"name": "Hemoglobin", "value": "141.5", "unit": "g/L", "not_given": ""},
                    {"name": "Clots", "value": "None", "unit": "", "not_given": ""},
                    {"name": "Comment", "value": "", "unit": "", "not_given": ""},
                ],
            }
        ],
    },
    {
        "designator": "B",
        "specimen_type": "Urine",
        "rejected": False,
        "tests": [
            {
                "code": "PROT",
                "name": "Protein",
                "fields": [{"name": "Result", "value": "Trace", "unit": "", "not_given": ""}],
            }
        ],
    },
]


# --- When a case is ready -------------------------------------------------------------------------


def test_a_case_is_ready_once_every_result_is_reviewed(
    accessioner,
    recorder,
    reviewer,
    signer,
    case,
    parts,
    count,
    protein,
    lab,
):
    def stage():
        return status_of(accessioner, case)

    assert "No test was ordered on: specimen A, B." in blockers(signer, case)
    (first,) = place(accessioner, parts[0], count)
    record(recorder, first, Decimal(1), "None", "")
    review(reviewer, first)
    assert stage() == "accessioned"
    said = blockers(signer, case)
    assert "No test was ordered on: specimen B." in said and "Waiting" not in said
    (second,) = place(accessioner, parts[1], protein)
    assert "Waiting: Protein (specimen B)." in blockers(signer, case)
    record(recorder, second, "Trace")
    assert stage() == "accessioned" and "Protein (specimen B)" in blockers(signer, case)
    # A returned result still waits for a reviewed one, answered or not.
    send_back(reviewer, second)
    assert stage() == "accessioned" and "Protein (specimen B)" in blockers(signer, case)
    confirm(recorder, second)
    assert stage() == "accessioned" and "Protein (specimen B)" in blockers(signer, case)
    look(reviewer, second, steps=2)
    assert stage() == READY_FOR_REVIEW and blockers(signer, case) == ""
    # A correction waits for a review of its own.
    record(recorder, second, "Negative", expected=1, why=WHY, steps=2)
    assert stage() == "accessioned" and "Protein (specimen B)" in blockers(signer, case)
    review(reviewer, second, result=2)
    assert stage() == READY_FOR_REVIEW
    (third,) = place(accessioner, parts[0], protein)
    assert stage() == "accessioned" and "Protein (specimen A)" in blockers(signer, case)
    cancel(accessioner, third)
    assert stage() == READY_FOR_REVIEW
    # Each move is kept, for the time the case spent in each stage.
    kept = StageChange.objects.filter(case=case).order_by("pk").values_list("stage", flat=True)
    assert list(kept) == ["accessioned", READY_FOR_REVIEW] * 3


def test_a_specimen_whose_orders_were_cancelled_does_not_hold_the_rest(
    accessioner,
    recorder,
    reviewer,
    signer,
    case,
    ordered,
):
    count_order, protein_order = ordered
    cancel(accessioner, protein_order)
    record(recorder, count_order, Decimal(1), "None", "")
    review(reviewer, count_order)
    assert status_of(accessioner, case) == READY_FOR_REVIEW
    body = selectors.preview_content(signer, case.pk).content
    assert [len(row["tests"]) for row in body["clinical"]["specimens"]] == [1, 0]
    cancel_with_result(accessioner, count_order)
    assert status_of(accessioner, case) == "accessioned"
    assert "there is no result to report" in blockers(signer, case)


def test_a_rejected_specimen_is_listed_without_results(
    accessioner,
    supervisor,
    signer,
    viewer_signer,
    synthetic_pdf,
    case,
    ready,
    parts,
    reason,
):
    issue = raised(accessioner, case, reason, part=parts[1], specimen_failure=True)
    assert "Resolve all requisition holds" in blockers(signer, case)
    with pytest.raises(ValidationError):
        sign(signer, case)
    decided(supervisor, issue, "reject", reviewed_material=True)
    assert status_of(accessioner, case) == READY_FOR_REVIEW
    made = sign(signer, case)
    body = selectors.version_content(viewer_signer, made.number)
    row = body["clinical"]["specimens"][1]
    assert row == {**SPECIMENS[1], "rejected": True, "tests": []}
    assert body["parts"][1]["dispositions"][0]["condition"] == "Container was leaking."


# --- Signing --------------------------------------------------------------------------------------


def test_any_pathologist_who_may_sign_out_signs_the_reviewed_results(
    signer, viewer_signer, synthetic_pdf, case, ready
):
    made = sign(signer, case)
    assert made.number == f"{case.number}-R1"
    assert status_of(signer, case) == SIGNED_OUT
    body = selectors.version_content(viewer_signer, made.number)
    assert body["clinical"] == {"format": "pl.clinical-results/1", "specimens": SPECIMENS}
    assert body["diagnoses"] == []
    event = AuditEvent.objects.get(action="report.signed_out")
    assert event.actor == signer and "141.5" not in str(event.after)
    # Neither the person who recorded a result nor the one who reviewed it is named.
    assert "recorder" not in str(body) and "reviewer" not in str(body)


def test_the_case_takes_no_more_tests_or_first_results(
    accessioner,
    reviewer,
    signer,
    synthetic_pdf,
    case,
    ready,
    parts,
    ordered,
    protein,
):
    sign(signer, case)
    for change in (
        lambda: place(accessioner, parts[0], protein),
        lambda: cancel_with_result(accessioner, ordered[0]),
        lambda: sign(signer, case, seen=""),
    ):
        with pytest.raises(ValidationError) as caught:
            change()
        assert caught.value.messages[0].startswith(
            (CLOSED.split("{")[0], "This case is signed out already")
        )
    with pytest.raises(ValidationError, match="reviewed"):
        review(reviewer, ordered[1])


def test_who_may_sign_and_who_may_read_the_page(make_user, signer, supervisor, case, ready):
    named = grant_sign_out(make_user("named-supervisor", "supervisor"))
    plain = make_user("plain-pathologist", "pathologist")
    for person, message in (
        (named, "Only an account that holds the Pathologist role"),
        (plain, "Signing out needs an explicit permission"),
    ):
        assert message in blockers(person, case)
        with pytest.raises(PermissionDenied):
            sign(person, case)
    # The people who record or review results read them here too, and nobody else does.
    for person in (
        allow_results(make_user("a", "billing")),
        allow_review(make_user("b", "billing")),
    ):
        assert selectors.preview_content(person, case.pk).content["clinical"]
    for role in ("billing", "client_services", "pathologists_assistant"):
        with pytest.raises(PermissionDenied):
            selectors.preview_content(make_user(f"only-{role}", role), case.pk)
    assert nothing_signed()


def test_a_change_after_the_page_was_drawn_is_refused(
    accessioner,
    supervisor,
    recorder,
    reviewer,
    signer,
    case,
    ready,
    parts,
    ordered,
    protein,
    serum,
):
    def refuse(seen):
        with pytest.raises(ValidationError) as caught:
            sign(signer, case, seen=seen)
        assert caught.value.code == "changed"

    seen = seen_by(signer, case)
    record(recorder, ordered[1], "Negative", expected=1, why=WHY)
    review(reviewer, ordered[1], result=2)
    refuse(seen)
    # The same words again are still another result.
    seen = seen_by(signer, case)
    record(recorder, ordered[1], "Trace", expected=2, why=WHY)
    record(recorder, ordered[1], "Negative", expected=3, why=WHY)
    review(reviewer, ordered[1], result=4)
    refuse(seen)
    seen = seen_by(signer, case)
    cancel(accessioner, place(accessioner, parts[0], protein)[0])
    refuse(seen)
    seen = seen_by(signer, case)
    for revision, name in ((1, "Serum, spun"), (2, "Serum")):
        update_specimen_type(
            actor=supervisor,
            specimen_type_id=serum.pk,
            expected_revision=revision,
            reason=WHY,
            name=name,
        )
    refuse(seen)
    assert nothing_signed()


# --- Later versions -------------------------------------------------------------------------------


def test_later_versions_keep_the_signed_results(
    signer,
    viewer_signer,
    synthetic_pdf,
    case,
    ready,
    clinical_args,
):
    first = sign(signer, case)
    added = addendum(signer, case, ReportVersion.objects.get(pk=first.pk), text="Synthetic note.")
    # Specimen A was recorded without a site, and specimen B's can be cleared.
    corrected = amendment(
        signer,
        case,
        ReportVersion.objects.get(pk=first.pk),
        values=(("site:B", ""), ("clinical_history", "Corrected history.")),
    )
    for made in (added, corrected):
        body = selectors.version_content(viewer_signer, made.number)
        assert body["clinical"]["specimens"] == SPECIMENS
    assert body["parts"][1]["site"] == "" and body["case"]["clinical_history"].startswith("Corr")


# --- What the report shows ------------------------------------------------------------------------


@pytest.fixture
def worded(accessioner, supervisor, recorder, reviewer, parts, make_test, serum, protein, lab):
    """Limits, a whole number, a negative one, a number without a unit and a missing result."""
    test = make_test("MIX", "Mixed panel", serum, result=False)
    for code, name, decimals in (("LO", "Low", 2), ("HI", "High", 0), ("NEG", "Excess", 3)):
        add_field(
            actor=supervisor,
            test_id=test.pk,
            code=code,
            name=name,
            kind=ResultKind.NUMERIC,
            decimals=decimals,
        )
    add_field(actor=supervisor, test_id=test.pk, code="GONE", name="Ratio", kind=ResultKind.TEXT)
    (mixed,) = place(accessioner, parts[0], test)
    record(
        recorder,
        mixed,
        Limit("<", Decimal("0.5")),
        Limit(">", Decimal(200)),
        Decimal("-1.25"),
        None,
        **without(mixed, "GONE"),
    )
    (other,) = place(accessioner, parts[1], protein)
    record(recorder, other, "Trace\nµg seen")
    for order in (mixed, other):
        review(reviewer, order)
    return parts[0].case


def test_the_database_words_the_results_as_the_page_does(worded):
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_clinical_projection(%s)::text", [worded.pk])
        built = cursor.fetchone()[0]
    section = clinical_release.project(worded.pk)
    assert data_copy.json.loads(built) == section
    fields = section["specimens"][0]["tests"][0]["fields"]
    assert [(line["value"], line["not_given"]) for line in fields] == [
        ("Less than 0.50", ""),
        ("More than 200", ""),
        ("-1.250", ""),
        ("", NO_RESULT),
    ]


def test_the_printed_report_and_its_data_copy_give_the_results(
    renderer, signer, viewer_signer, worded
):
    made = sign(signer, worded)
    _facts, pdf = selectors.version_pdf(viewer_signer, made.number)
    text = " ".join(
        subprocess.check_output([poppler_program("pdftotext"), "-layout", "-", "-"], input=pdf)
        .decode()
        .split()
    )
    for shown in (
        "Clinical pathology report",
        "Clinical results",
        "Specimen A · Serum",
        "Mixed panel (MIX)",
        "Low: Less than 0.50",
        "High: More than 200",
        "Excess: -1.250",
        f"Ratio: Cannot be given: {NO_RESULT}",
        "Specimen B · Urine · Midstream",
        "µg seen",
        "End of report",
    ):
        assert shown in text, shown
    for absent in ("Diagnosis", "Gross description", "Reference"):
        assert absent not in text, absent
    _facts, copy = selectors.version_data(viewer_signer, made.number)
    copy = data_copy.json.loads(copy)
    (section,) = [row for row in copy["sections"] if row["section"] == "clinical_results"]
    assert "diagnosis" not in {row["section"] for row in copy["sections"]}
    assert section["title"] == "Clinical results"
    first = section["specimens"][0]
    assert (first["part"], first["specimen_type"], first["rejected"]) == ("A", "Serum", False)
    assert first["tests"][0]["results"][0] == {
        "name": "Low",
        "value": "Less than 0.50",
        "unit": None,
        "not_given": None,
    }
    assert first["tests"][0]["results"][3]["not_given"] == NO_RESULT


def test_a_report_gives_the_call_log_and_the_remote_site(
    supervisor, signer, viewer_signer, synthetic_pdf, make_user, case, ready, recipient
):
    save_call_log_placement(
        actor=make_user("print-manager", "admin"),
        placement=CallLogPlacement.AFTER_DIAGNOSES,
        reason=WHY,
    )
    site = create_remote_site(actor=supervisor, code="RS-01", name="Home desk", location="Example")
    call = calls.record_call(**recording(signer, case, recipient))
    made = sign_from(signer, case, site)
    body = selectors.version_content(viewer_signer, made.number)
    assert body["clinical"]["specimens"] == SPECIMENS
    assert [entry["message"] for entry in body["call_log"]["entries"]] == [call.message]
    assert [entry["code"] for entry in body["remote_reviews"]] == ["RS-01"]


def test_the_client_reads_the_report_and_no_result_before_it(
    client, make_user, clinic, signer, renderer, case, ready
):
    reader = make_user("portal-reader", client=clinic)
    PortalAccess.objects.create(user=reader, client=clinic, whole_organization=True)
    client.force_login(reader)
    page = reverse("portal:case", args=[case.pk])
    before = client.get(page).content.decode()
    assert case.number in before
    for result in ("Hemoglobin", "141.5", "Trace"):
        assert result not in before
    number = f"{case.number}-R1"
    assert number not in before
    sign(signer, case)
    assert number in client.get(page).content.decode()
    for route in ("portal:download", "portal:download_data"):
        answer = client.get(reverse(route, args=[number]))
        assert answer.status_code == 200, route
    assert b"141.5" in b"".join(answer.streaming_content if answer.streaming else [answer.content])


@pytest.mark.parametrize("texts", [["Line of a long result."] * 70, ["\n".join("x" * 70)]])
def test_a_test_longer_than_a_page_starts_under_its_heading(
    renderer, signer, viewer_signer, case, ready, texts
):
    """Only a test that fits on a page is kept whole, or its heading would fill a page alone."""
    content = selectors.preview_content(viewer_signer, case.pk, reveal=True).content
    section = content["clinical"]["specimens"][0]["tests"][0]
    assert render.presentation(content)["clinical"][0]["tests"][0]["together"]
    section["fields"] = [
        {"name": f"Field {number}", "value": text, "unit": "", "not_given": ""}
        for number, text in enumerate(texts, start=1)
    ]
    assert not render.presentation(content)["clinical"][0]["tests"][0]["together"]
    pdf = render.render_pdf(content)
    page = subprocess.check_output(
        [poppler_program("pdftotext"), "-layout", "-l", "1", "-", "-"], input=pdf
    ).decode()
    assert "Cell count (CNT)" in page and "Field 1:" in page


def test_a_long_result_is_printed_whole(renderer, viewer_signer, case, ready):
    """Text beside a label wraps only after its first space, so a value without one could run off
    the paper: a long field starts a line of its own, and a short one stays beside its label."""
    content = selectors.preview_content(viewer_signer, case.pk, reveal=True).content
    section = content["clinical"]["specimens"][0]["tests"][0]
    run = "".join(chr(ord("a") + number % 26) for number in range(300))
    blank = {"value": "", "unit": "", "not_given": ""}
    section["fields"] = [
        {**blank, "name": "Whole", "value": run},
        {**blank, "name": "Widest", "value": "W" * 60, "unit": "mmol/L"},
        {**blank, "name": "N" * 80, "value": "7.25"},
        {**blank, "name": "Reason", "not_given": run},
        {**blank, "name": "Short", "value": "141.5", "unit": "mmol/L"},
    ]
    printed = subprocess.check_output(
        [poppler_program("pdftotext"), "-layout", "-", "-"], input=render.render_pdf(content)
    ).decode()
    joined = "".join(printed.split())
    assert f"Whole:{run}Widest:{'W' * 60}mmol/L{'N' * 80}:7.25" in joined
    assert f"Cannotbegiven:{run}Short:141.5mmol/L" in joined
    assert [" ".join(row.split()) for row in printed.splitlines() if "Short" in row] == [
        "Short: 141.5 mmol/L"
    ]


# --- The pages ------------------------------------------------------------------------------------


def test_the_sign_page_signs_the_case(client, signer, viewer_signer, synthetic_pdf, case, ready):
    client.force_login(signer)
    url = reverse("reports:sign", args=[case.pk])
    detail = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert url in detail and "Ready for review" in detail
    page = client.get(url)
    text = page.content.decode()
    for shown in ("Clinical results", "Hemoglobin", "141.5", "Nothing written", "Trace"):
        assert shown in text, shown
    for absent in ("No diagnosis", reverse("signout:case", args=[case.pk])):
        assert absent not in text, absent
    answer = client.post(url, {"seen": page.context["preview"].seen, "confirm_password": PASSWORD})
    version = ReportVersion.objects.get()
    assert answer.url == reverse("reports:version", args=[version.number])
    client.force_login(viewer_signer)
    text = client.get(answer.url).content.decode()
    assert reverse("cases:detail", args=[case.pk]) in text and "141.5" in text
    assert reverse("signout:case", args=[case.pk]) not in text
    # Nothing a signed clinical case's report page links to is missing.
    for route in ("reports:add_addendum", "reports:amend"):
        page = client.get(reverse(route, args=[version.number]))
        assert page.status_code == 200, route
        assert reverse("signout:case", args=[case.pk]) not in page.content.decode()
    detail = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert version.number in detail and url not in detail


def test_the_sign_page_says_what_changed_and_what_waits(
    client,
    recorder,
    reviewer,
    signer,
    case,
    ready,
    ordered,
):
    client.force_login(signer)
    url = reverse("reports:sign", args=[case.pk])
    seen = client.get(url).context["preview"].seen
    record(recorder, ordered[1], "Negative", expected=1, why=WHY)
    text = client.post(url, {"seen": seen, "confirm_password": PASSWORD}).content.decode()
    assert "a result was recorded, corrected or reviewed" in text
    assert "Waiting: Protein (specimen B)." in text and "Waiting for a reviewed result." in text
    assert nothing_signed()


def test_only_result_readers_open_the_sign_page(client, make_user, case, ready):
    url = reverse("reports:sign", args=[case.pk])
    client.force_login(make_user("desk", "client_services"))
    assert client.get(url).status_code == 403
    assert url not in client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    client.force_login(make_user("lead", "supervisor"))
    assert client.get(url).status_code == 200


# --- What the database refuses --------------------------------------------------------------------


def test_an_original_gives_exactly_the_reviewed_results(signer, viewer_signer, case, ready):
    at = timezone.now()
    valid = original_body(case, signer, at)
    test = ("clinical", "specimens", 0, "tests", 0)
    for path, value in (
        (("clinical",), None),
        (("clinical", "format"), "pl.clinical-results/2"),
        (("clinical", "specimens"), valid["clinical"]["specimens"][:1]),
        (("clinical", "specimens", 0, "specimen_type"), "Plasma"),
        (("clinical", "specimens", 0, "rejected"), True),
        ((*test, "name"), "Another test"),
        ((*test, "fields"), []),
        ((*test, "fields", 0, "value"), "14.15"),
        ((*test, "fields", 0, "unit"), "g/dL"),
        ((*test, "fields", 0, "not_given"), "Invented"),
        (("parts", 0, "site"), "Another site"),
        (("diagnoses",), [{"parts": ["A"], "diagnosis": "x", "microscopic": "", "comment": ""}]),
        (("recorded_by",), "Private"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            insert_version(case, signer, document=changed(valid, path, value), at=at)
    without_section = {key: value for key, value in valid.items() if key != "clinical"}
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(case, signer, document=without_section, at=at)
    assert nothing_signed()
    key, _ = insert_version(case, signer, document=valid, at=at)
    insert_file(key)
    at_commit()
    assert selectors.version_content(viewer_signer, valid["version"]["number"]) == valid


@pytest.mark.parametrize("change", ["grant", "hold", "correction", "order", "clock"])
def test_the_case_is_checked_again_as_it_is_signed(
    accessioner,
    recorder,
    signer,
    case,
    ready,
    parts,
    ordered,
    protein,
    reason,
    change,
):
    at = timezone.now()
    if change == "grant":
        signer.user_permissions.clear()
    elif change == "hold":
        raised(accessioner, case, reason)
    elif change == "correction":
        record(recorder, ordered[1], "Negative", expected=1, why=WHY)
    elif change == "order":
        place(accessioner, parts[0], protein)
    else:
        at = ClinicalResult.objects.earliest("recorded_at").recorded_at
    at = at if change == "clock" else timezone.now()
    document = original_body(case, signer, at)
    with pytest.raises(IntegrityError), transaction.atomic():
        insert_version(case, signer, document=document, at=at)
    assert nothing_signed()


def test_the_tests_and_results_are_kept_as_signed(
    accessioner,
    recorder,
    reviewer,
    signer,
    synthetic_pdf,
    case,
    ready,
    parts,
    ordered,
    urine,
    protein,
):
    """Each rule of an open case that would refuse the write first is set aside, so the signed
    case's own rule is the one that refuses."""
    from catalog.clinical_tests import latest_version

    sign(signer, case)
    now = timezone.now()
    first = ClinicalResult.objects.get(order=ordered[1])

    def placed():
        ClinicalOrder.objects.create(
            part=parts[0],
            test=protein,
            test_version=latest_version(protein),
            ordered_by=accessioner,
        )

    def cancelled():
        ClinicalOrder.objects.filter(pk=ordered[0].pk).update(
            cancelled_at=now, cancelled_by=accessioner, cancel_reason=WHY
        )

    def recorded():
        ClinicalResult.objects.create(
            order=ordered[1], sequence=1, recorded_at=now, recorded_by=recorder
        )

    def reviewed():
        ClinicalResultReview.objects.create(result=first, reviewed_at=now, reviewed_by=reviewer)

    def retyped():
        ClinicalSpecimen.objects.filter(part=parts[1]).update(specimen_type=parts[0].type_id)

    parts[0].type_id = parts[0].clinical_specimen.specimen_type_id
    for write, table, rule in (
        (placed, "clinical_clinicalorder", None),
        (cancelled, "clinical_clinicalorder", None),
        (recorded, "clinical_clinicalresult", "clinical_result_is_kept"),
        (reviewed, "clinical_clinicalresultreview", None),
        (retyped, "cases_clinicalspecimen", "cases_clinical_specimen_rules"),
    ):
        with pytest.raises(DatabaseError) as refused, transaction.atomic():
            if rule:
                with connection.cursor() as cursor:
                    cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                    cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER {rule}")
            write()
        name = refused.value.__cause__.diag.constraint_name
        assert name == "reports_signed_out_keeps_results", write.__name__
    assert ClinicalResultReview.objects.filter(result=first).count() == 1
    assert ClinicalOrder.objects.filter(cancelled_at=None).count() == 2


def test_the_signed_copy_needs_the_patient_capability(signer, synthetic_pdf, case, ready):
    made = sign(signer, case)
    assert PATIENT_CAPABILITY and Case.objects.filter(pk=made.case_pk).exists()
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, made.number)


@pytest.mark.django_db(transaction=True)
def test_the_migration_is_reversed_only_until_a_clinical_case_is_signed(
    signer, synthetic_pdf, case, ready
):
    def functions():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_proc WHERE proname IN "
                "('reports_clinical_projection', 'reports_signed_out_keeps_results')"
            )
            return cursor.fetchone()[0]

    with restore_release():
        migrate(("reports", "0027_section_codes"))
        assert functions() == 0
        migrate(("reports", "0028_clinical_release"))
        assert functions() == 2
        with patch("reports.opening.record"):  # its table (reports.0031) is later still
            sign(signer, case)
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0028"):
            migrate(("reports", "0027_section_codes"))
        assert functions() == 2 and ReportVersion.objects.count() == 1
