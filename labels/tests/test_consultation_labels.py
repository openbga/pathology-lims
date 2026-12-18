from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import BytesIO

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image

from catalog.models import CaseKind
from catalog.selectors import current_revision
from catalog.tests.kinds import CASE_TYPE, STAIN
from consultations import returns
from consultations.services import correct_receipt, correct_source
from consultations.tests.arrivals import DIAGNOSIS, MARKING, REFERENCE, item
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site
from consultations.tests.return_helpers import outside as outside
from consultations.tests.return_helpers import submit
from consultations.tests.test_corrections import receipt_details, source_details
from core import access, pdf, reveal_confirmation
from core.models import AccessKind, AuditEvent
from histology.models import Block, Slide
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, reject
from labels import render, services
from labels.models import Barcode, LabelIssue
from labels.selectors import label_options
from labels.services import issue_labels
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import gross, raised
from stations.identifiers import resolve

from .helpers import configure, selected
from .test_concurrency import waiting
from .test_render import assert_qr, read, texts

pytestmark = pytest.mark.django_db


@pytest.fixture
def arrive(accessioner, consultation_args):
    def receive(*items, **changes):
        return accession_case(
            actor=accessioner, **consultation_args(items=list(items) or None, **changes)
        )

    return receive


def read_picker(user, case, kind):
    with CaptureQueriesContext(connection) as queries:
        rows = label_options(user, case.pk, kind).items
    reads = [query["sql"] for query in queries.captured_queries]
    data = [query for query in reads if 'FROM "auth_group"' not in query]
    assert len(data) <= 7
    assert len(reads) - len(data) <= 5
    sql = " ".join(data)
    for field in ("marking", "description", "designation", "diagnosis", "container_label"):
        assert f'"{field}"' not in sql
    return rows, len(data)


def test_mixed_inventory_uses_local_codes_on_every_label_even_on_hold(
    renderer,
    arrive,
    supervisor,
    histotechnologist,
    accessioner,
    pas,
    reason,
):
    case = arrive(
        item("received-block", "block"),
        item("linked", parent_key="received-block"),
        item("independent"),
        item("requested", stain_revision=current_revision(pas).pk),
        item("tissue", "tissue", 2),
        parts=[{}, {}],
    )
    grouping, container = case.parts.order_by("sequence")
    received = Block.objects.get(part=grouping)
    gross(supervisor, container, ["Example cassette contents"])
    bench = histotechnologist
    cut(bench, case, received, kind="unstained")
    STAIN.change(supervisor, pas, is_active=False)
    raised(accessioner, case, reason, grouping)
    assert resolve(bench, grouping.label) is None

    expected = {
        "container": {"B": ""},
        "cassette": {"A1": "", "B1": ""},
        "slide": {"A1-1": "External", "A1-2": "Unstained", "A-1": "External", "A-2": "PAS"},
    }
    for kind, expected_rows in expected.items():
        configure(supervisor, kind, width_mm=Decimal("28.50"), height_mm=Decimal("26.50"))
        rows, _ = read_picker(bench, case, kind)
        assert {row.identifier: row.stain for row in rows} == {
            f"{case.number}-{suffix}": stain for suffix, stain in expected_rows.items()
        }
        args = selected(bench, case, kind, all_items=True)
        data = issue_labels(**args)
        assert len(rows) == len(expected_rows)
        for index, (row, page) in enumerate(zip(rows, texts(data), strict=True), start=1):
            assert row.pages == 1
            assert "".join(page.split()) == row.identifier + row.stain
            assert resolve(bench, row.identifier).pk == row.pk
            number = str(index)
            pixels = read(
                data,
                "pdftoppm",
                "-f",
                number,
                "-l",
                number,
                "-singlefile",
                "-r",
                "508",
                "-gray",
                "-",
            )
            # Scan the rendered QR modules, including the quiet zone, at 20 pixels per mm.
            assert_qr(Image.open(BytesIO(pixels)), row.identifier, 15, 175, 180)
        assert not access.noted(args["request"])
        assert {issue.identifier for issue in label_options(bench, case.pk, kind).history} == {
            row.identifier for row in rows
        }
    assert LabelIssue.objects.count() == 7
    assert not LabelIssue.objects.filter(part=grouping).exists()
    assert AuditEvent.objects.filter(action=services.ISSUED).count() == 7


def test_picker_data_reads_stay_bounded_as_numbered_slides_grow(
    arrive,
    supervisor,
    histotechnologist,
    he,
):
    case = arrive(
        item("block", "block"),
        item("slide", parent_key="block", stain_revision=current_revision(he).pk),
    )
    bench = histotechnologist
    configure(supervisor, "slide")
    before, small_read_count = read_picker(bench, case, "slide")
    assert len(before) == 1
    cut(bench, case, Block.objects.get(), count=24, kind="recut")
    after, large_read_count = read_picker(bench, case, "slide")
    assert len(after) == 25
    assert large_read_count == small_read_count


def test_layout_change_reprint_and_named_label_privacy(
    renderer,
    arrive,
    supervisor,
    histotechnologist,
    monkeypatch,
):
    case = arrive(item(designation="Private designation", description="Private description"))
    configure(supervisor, "slide")
    selected_before_change = selected(supervisor, case, "slide")
    issue_labels(**selected_before_change)
    layout = configure(
        supervisor, "slide", expected_revision=1, include_name=True, barcode=Barcode.CODE128
    )
    with pytest.raises(ValidationError, match="layout changed"):
        issue_labels(**selected_before_change)
    with pytest.raises(PermissionDenied):
        issue_labels(**selected(histotechnologist, case, "slide"))
    fresh = selected(supervisor, case, "slide")
    monkeypatch.setattr(reveal_confirmation, "may_reveal", lambda request: False)
    with pytest.raises(services.ConfirmationRequired):
        issue_labels(**fresh)
    monkeypatch.setattr(reveal_confirmation, "may_reveal", lambda request: True)
    with pytest.raises(ValidationError, match="reason"):
        issue_labels(**fresh)
    reason_text = "Replace a damaged label."
    [page] = texts(issue_labels(**fresh, reason=reason_text))
    identifier = f"{case.number}-A-1"
    patient = case.patient
    assert " ".join(page.split()) == (
        f"{identifier} External {patient.family_name}, {patient.given_names}"
    )
    [read_note] = access.noted(fresh["request"])
    assert read_note.kind == AccessKind.REVEALED and read_note.object_id == str(patient.pk)
    [reprint, first] = label_options(supervisor, case.pk, "slide").history
    assert (reprint.layout_revision, reprint.ordinal, reprint.reason) == (
        layout.revision,
        2,
        reason_text,
    )
    assert first.ordinal == 1 and not first.reason and not first.include_name
    event = AuditEvent.objects.get(action=services.REPRINTED)
    assert event.after["identifier"] == identifier
    for private in (
        DIAGNOSIS.strip(),
        REFERENCE,
        MARKING.strip(),
        "Private designation",
        "Private description",
        patient.family_name,
    ):
        assert private not in str(event.after)


@pytest.mark.parametrize("kind", ["source", "receipt"])
def test_receipt_evidence_invalidates_a_selection_without_changing_local_numbers(
    arrive,
    supervisor,
    kind,
):
    case = arrive()
    configure(supervisor, "slide")
    stale = selected(supervisor, case, "slide")
    if kind == "source":
        correct_source(**source_details(supervisor, case))
    else:
        correct_receipt(**receipt_details(supervisor, case))
    with pytest.raises(ValidationError, match="labels changed"):
        issue_labels(**stale)
    assert not LabelIssue.objects.exists()
    [item_now] = label_options(supervisor, case.pk, "slide").items
    assert item_now.identifier == f"{case.number}-A-1" and item_now.stain == "External"
    assert [item_now.token] != stale["tokens"]


def test_unmarked_case_keeps_ordinary_container_labels(
    renderer,
    accessioner,
    accession_args,
    supervisor,
    surgical,
):
    requisition = accession_args()
    requisition["parts"][0].update(containers=2, container_label="Private container")
    case = accession_case(actor=accessioner, **requisition)
    configure(supervisor)
    args = selected(supervisor, case)
    CASE_TYPE.change(supervisor, surgical, kind=CaseKind.CONSULTATION)
    assert selected(supervisor, case)["tokens"] == args["tokens"]
    assert [page.strip() for page in texts(issue_labels(**args))] == [f"{case.number}-A"] * 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rollback", [False, True])
def test_issue_waits_for_rejection_and_return_while_siblings_keep_their_labels(
    renderer,
    arrive,
    outside,
    supervisor,
    histotechnologist,
    rollback,
):
    case = arrive(item("return"), item("keep"))
    first, second = Slide.objects.order_by("number")
    configure(supervisor, "slide")
    issue_labels(**selected(histotechnologist, case, "slide"))
    args = selected(histotechnologist, case, "slide", all_items=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            reject(supervisor, case, first, to_cut_again=False)
            returns.record(**submit(supervisor, case, outside, first.receipt_line))
            print_job = waiting(pool, issue_labels, **args, reason="Replace a damaged label.")
            if rollback:
                transaction.set_rollback(True)
        if rollback:
            assert len(texts(print_job.result(timeout=20))) == 2
        else:
            with pytest.raises(ValidationError, match="labels changed"):
                print_job.result(timeout=20)
    still_available = label_options(histotechnologist, case.pk, "slide")
    if rollback:
        assert {row.pk for row in still_available.items} == {first.pk, second.pk}
        assert len(still_available.history) == 3
    else:
        assert [row.pk for row in still_available.items] == [second.pk]
        assert [entry.identifier for entry in still_available.history] == [first.receipt_line.label]
        [page] = texts(issue_labels(**selected(histotechnologist, case, "slide")))
        assert "".join(page.split()) == second.receipt_line.label + "External"


def test_failed_consultation_pdf_leaves_no_issue_or_audit(
    renderer,
    arrive,
    supervisor,
    monkeypatch,
):
    case = arrive(item("one"), item("two"))
    configure(supervisor, "slide", include_name=True)
    args = selected(supervisor, case, "slide", all_items=True)

    def fail(*args, **kwargs):
        raise pdf.RenderError("Private content")

    monkeypatch.setattr(render, "render_pdf", fail)
    with pytest.raises(ValidationError, match="could not be made") as error:
        issue_labels(**args)
    assert "Private content" not in str(error.value)
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])
    assert not AuditEvent.objects.filter(action=services.ISSUED).exists()


def test_slides_only_case_links_to_picker_with_case_return_and_printer_scope(
    client,
    arrive,
    supervisor,
    histotechnologist,
    referring_lab,
    make_user,
):
    case = arrive()
    case_url = reverse("cases:detail", args=[case.pk])
    picker = reverse("labels:print", args=[case.pk, "slide"])
    configure(supervisor, "slide")
    client.force_login(histotechnologist)
    assert f'href="{picker}">Print slide labels</a>'.encode() in client.get(case_url).content
    response = client.get(picker)
    assert response.status_code == 200
    assert response.context["bench_url"] == case_url
    assert response.context["bench_page"] == "Case page"
    assert b"External means the slide arrived without a local stain request." in response.content
    for private in (REFERENCE, MARKING.strip(), case.patient.family_name):
        assert private.encode() not in response.content
    container = client.get(reverse("labels:print", args=[case.pk, "container"]))
    assert not container.context["options"].items
    assert b"No eligible labels" in container.content
    for user in (
        make_user("labels-outside-billing", "billing"),
        make_user("labels-outside-portal", client=referring_lab),
    ):
        client.force_login(user)
        assert client.get(picker).status_code == 403
        assert client.post(picker, {}).status_code == 403
