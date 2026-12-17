"""One audited issue per selected item, with no patient details stored. Synthetic records only."""

import json
import subprocess
from decimal import Decimal
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management.base import OutputWrapper
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.views.debug import SafeExceptionReporterFilter

from cases.models import Case
from cases.tests import issued
from catalog.services import update_stain
from core import access, pdf, reveal_confirmation
from core.models import AccessKind, AuditEvent
from core.seeding import SeedContext
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block
from histology.services import withdraw_block
from histology.tests.helpers import accession_case
from labels import render, services
from labels.models import Barcode, LabelIssue, LabelKind, LabelLayout
from labels.seed import DEMO_STOCK, seed_setup
from labels.selectors import label_options, layout_for, layout_history, layouts
from labels.services import ConfirmationRequired, issue_labels
from labels.tests.helpers import configure, request_of, selected
from patients.services import create_patient, update_patient
from reports.tests.conftest import poppler_program, sign

pytestmark = pytest.mark.django_db


def pdf_text(data):
    return subprocess.run(
        [poppler_program("pdftotext"), "-layout", "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout.decode()


def test_supervisor_sets_one_type_with_attribution_and_no_stock_defaults(
    supervisor,
    case,
    plain_assistant,
):
    before = layouts(supervisor)
    assert [layout.kind for layout in before] == LabelKind.values
    assert all(
        not row.include_name and not row.revision and row.stock == "Not set" for row in before
    )
    assert not label_options(plain_assistant, case.pk, "container").can_issue
    with pytest.raises(ValidationError, match="supervisor"):
        issue_labels(**selected(plain_assistant, case))

    first = configure(supervisor)
    assert first.stock == "57.25 × 32.5 mm"
    assert first.revision == 1 and not first.include_name
    with pytest.raises(ValidationError, match="changed"):
        configure(supervisor, include_name=True)
    with pytest.raises(ValidationError, match="No layout"):
        configure(supervisor, expected_revision=1)
    second = configure(supervisor, expected_revision=1, barcode="code128", include_name=True)
    assert second.pk != first.pk
    assert layout_for(supervisor, "container") == second
    assert not layout_for(supervisor, "slide").pk
    assert layout_history(supervisor, "container") == [second, first]
    event = AuditEvent.objects.get(action=services.LAYOUT_SAVED, object_id=str(second.pk))
    assert event.actor == supervisor and event.reason == second.reason
    assert event.before["width_mm"] == "57.25"
    assert event.before["revision"] == 1 and event.after["revision"] == 2
    assert event.after["include_name"] is True and event.before["include_name"] is False


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "other"},
        {"reason": "    "},
        {"reason": "X" * 1001},
        {"expected_revision": False},
        {"include_name": "yes"},
        {"barcode": "plain"},
        {"width_mm": 25},
        {"height_mm": Decimal("0")},
        {"width_mm": Decimal("NaN")},
        {"width_mm": Decimal("42.004")},
        {"width_mm": Decimal("8.74")},
        {"width_mm": Decimal("8.75"), "height_mm": Decimal("25")},
        {"width_mm": Decimal("14.10"), "height_mm": Decimal("25")},
        {"width_mm": Decimal("16.50"), "height_mm": Decimal("10")},
        {"height_mm": Decimal("8.74")},
        {"barcode": "code128", "width_mm": Decimal("46.49")},
        {"barcode": "code128", "height_mm": Decimal("11")},
    ],
)
def test_refuse_invalid_configuration(supervisor, changes):
    with pytest.raises(ValidationError):
        configure(supervisor, **changes)
    assert not LabelLayout.objects.exists()
    assert not AuditEvent.objects.filter(action=services.LAYOUT_SAVED).exists()


def test_layout_validation_needs_no_pdf_libraries_and_issuance_fails_before_a_name_read(
    monkeypatch, supervisor, case
):
    def unexpected(*args, **kwargs):
        pytest.fail("Read a patient name or tried to render without the PDF libraries.")

    monkeypatch.setattr(pdf, "renderer_error", lambda: OSError("Private details"))
    monkeypatch.setattr(pdf, "layout", unexpected)
    monkeypatch.setattr(pdf, "write_pdf", unexpected)
    monkeypatch.setattr(services, "_name", unexpected)
    saved = configure(
        supervisor, width_mm=Decimal("14.11"), height_mm=Decimal("25"), include_name=True
    )
    with pytest.raises(ValidationError, match="fit"):
        configure(supervisor, expected_revision=1, width_mm=Decimal("8.75"))
    assert layout_for(supervisor, "container") == saved
    assert AuditEvent.objects.filter(action=services.LAYOUT_SAVED).count() == 1
    args = selected(supervisor, case)
    with pytest.raises(ValidationError, match="administrator") as error:
        issue_labels(**args)
    assert "Private details" not in str(error.value)
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])
    assert not AuditEvent.objects.filter(action=services.ISSUED).exists()


@pytest.mark.parametrize("width", ["16.49", "16.50", "21"])
def test_stacked_qr_issues_each_selected_part_once(renderer, supervisor, case, width):
    layout = configure(supervisor, width_mm=Decimal(width), height_mm=Decimal("25"))
    data = issue_labels(**selected(supervisor, case, all_items=True))
    issues = list(LabelIssue.objects.order_by("identifier"))
    assert len(issues) == 2
    assert all(row.layout == layout and row.ordinal == row.pages == 1 for row in issues)
    pages = pdf_text(data).split("\f")[:-1]
    assert ["".join(page.split()) for page in pages] == [row.identifier for row in issues]
    assert AuditEvent.objects.filter(action=services.ISSUED).count() == 2


def test_demo_seeds_only_missing_layouts_and_never_issues(supervisor, make_user):
    actor = make_user("demo_supervisor", "supervisor")
    saved = configure(supervisor, "slide", include_name=True)
    output = StringIO()
    ctx = SeedContext(password="", stdout=OutputWrapper(output))
    seed_setup(ctx)
    assert LabelLayout.objects.count() == 3
    assert layout_for(supervisor, "slide") == saved
    assert layout_for(supervisor, "cassette").stock == "25 × 12 mm"
    assert (
        LabelLayout.objects.filter(actor=actor, is_demonstration=True, include_name=False).count()
        == 2
    )
    customized = configure(supervisor, "cassette", expected_revision=1, width_mm=Decimal("60"))
    seed_setup(ctx)
    assert output.getvalue() == ""
    assert LabelLayout.objects.count() == 4
    assert layout_for(supervisor, "cassette") == customized
    assert layout_for(supervisor, "slide") == saved
    assert AuditEvent.objects.filter(action=services.LAYOUT_SAVED).count() == 4
    assert not LabelIssue.objects.exists()


def test_demo_reports_invalid_trial_stock_and_sets_other_layouts(make_user, monkeypatch):
    make_user("demo_supervisor", "supervisor")
    monkeypatch.setitem(DEMO_STOCK, LabelKind.CASSETTE, ("1", "1"))
    output = StringIO()
    seed_setup(SeedContext(password="", stdout=OutputWrapper(output)))
    assert output.getvalue().splitlines() == ["Skipped the demonstration cassette label layout."]
    assert set(LabelLayout.objects.values_list("kind", flat=True)) == {
        LabelKind.CONTAINER,
        LabelKind.SLIDE,
    }
    assert AuditEvent.objects.filter(action=services.LAYOUT_SAVED).count() == 2


def test_demo_reports_missing_layouts_when_its_actor_cannot_save(supervisor, make_user):
    make_user("demo_supervisor", "billing")
    saved = configure(supervisor, "slide")
    output = StringIO()
    seed_setup(SeedContext(password="", stdout=OutputWrapper(output)))
    assert output.getvalue().splitlines() == [
        "Skipped the demonstration container label layout.",
        "Skipped the demonstration cassette label layout.",
    ]
    assert list(LabelLayout.objects.all()) == [saved]
    assert AuditEvent.objects.filter(action=services.LAYOUT_SAVED).count() == 1


@pytest.mark.parametrize(
    "role", ["client_services", "billing", "cytotechnologist", "portal", "superuser"]
)
def test_only_the_bench(case, supervisor, make_user, clinic, role):
    configure(supervisor)
    if role == "portal":
        user = make_user("visitor", client=clinic)
    elif role == "superuser":
        user = make_user("owner", is_superuser=True, is_staff=True)
    else:
        user = make_user("other", role, grant=True)
    with pytest.raises(PermissionDenied):
        label_options(user, case.pk, "container")
    args = selected(supervisor, case)
    with pytest.raises(PermissionDenied):
        issue_labels(**(args | {"request": request_of(user)}))
    with pytest.raises(PermissionDenied):
        layouts(user)
    with pytest.raises(PermissionDenied):
        configure(user, "slide")
    assert not LabelIssue.objects.exists()


@pytest.mark.parametrize(
    "role", ["supervisor", "admin", "pathologist", "pathologists_assistant", "histotechnologist"]
)
def test_either_bench_prints_without_a_patient_read(renderer, case, supervisor, make_user, role):
    configure(supervisor)
    user = make_user("atbench", role)
    if role not in ("supervisor", "admin"):
        with pytest.raises(PermissionDenied):
            layout_history(user, "container")
        with pytest.raises(PermissionDenied):
            configure(user, "slide")
    with CaptureQueriesContext(connection) as queries:
        args = selected(user, case)
        data = issue_labels(**args)
    sql = " ".join(row["sql"] for row in queries)
    for field in ("family_name", "given_names", "birth_date", "container_label"):
        assert f'"{field}"' not in sql
    assert data.startswith(b"%PDF-")
    assert not access.noted(args["request"])
    issue = LabelIssue.objects.get()
    assert issue.actor == user and issue.ordinal == issue.pages == 1 and not issue.reason
    event = AuditEvent.objects.get(action=services.ISSUED)
    assert event.actor == user and event.object_id == str(issue.pk)
    assert event.after["part"] == issue.part_id and event.after["case"] == case.pk


def test_patient_read_needs_confirmation_and_capability_even_for_admin(
    renderer,
    case,
    supervisor,
    make_user,
    patient,
    monkeypatch,
):
    configure(supervisor, include_name=True)
    admin = make_user("lab-admin", "admin")
    assert not label_options(admin, case.pk, "container").can_issue
    with pytest.raises(PermissionDenied):
        issue_labels(**selected(admin, case))
    args = selected(supervisor, case, all_items=True)
    monkeypatch.setattr(reveal_confirmation, "may_reveal", lambda request: False)
    with CaptureQueriesContext(connection) as queries, pytest.raises(ConfirmationRequired):
        issue_labels(**args)
    assert not any('"family_name"' in row["sql"] for row in queries)
    assert not access.noted(args["request"])
    assert not LabelIssue.objects.exists()
    monkeypatch.setattr(reveal_confirmation, "may_reveal", lambda request: True)
    text = pdf_text(issue_labels(**args))
    assert " ".join(text.split()).count(f"{patient.family_name}, {patient.given_names}") == 2
    assert patient.number not in text
    [read] = access.noted(args["request"])
    assert (read.kind, read.object_type, read.object_id, read.account_id) == (
        AccessKind.REVEALED,
        "patients.patient",
        str(patient.pk),
        supervisor.pk,
    )
    recorded = json.dumps(
        list(AuditEvent.objects.filter(action=services.ISSUED).values("after", "reason"))
    )
    recorded += str(list(LabelIssue.objects.values()))
    assert patient.family_name not in recorded and patient.given_names not in recorded
    assert patient.number not in recorded and "%PDF" not in recorded


@pytest.mark.parametrize("loss", ["group", "grant", "inactive"])
def test_authority_checked_on_the_held_account(case, supervisor, assistant, loss):
    configure(supervisor, include_name=True)
    args = selected(assistant, case)
    if loss == "group":
        assistant.groups.clear()
    elif loss == "grant":
        assistant.user_permissions.clear()
    else:
        type(assistant).objects.filter(pk=assistant.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        issue_labels(**args)
    assert not access.noted(args["request"]) and not LabelIssue.objects.exists()


def test_patient_move_or_name_change_refuses_old_selection(
    case,
    supervisor,
    assistant,
    patient,
    female,
    monkeypatch,
):
    configure(supervisor, include_name=True)

    def no_read(*args):
        pytest.fail("A stale selection must not read the name.")

    monkeypatch.setattr(services, "_name", no_read)
    form = selected(assistant, case)
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name="Zzcorrected",
        reason="Spelling corrected.",
    )
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**form)
    form = selected(assistant, case)
    other = create_patient(actor=supervisor, sex=female, family_name="Zzother")
    issued.move_case(
        actor=supervisor, case_id=case.pk, to_patient=other.pk, reason="Registration corrected."
    )
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**form)
    assert not access.noted(form["request"]) and not LabelIssue.objects.exists()


def test_duplicate_foreign_stale_and_unselected_items_cannot_issue(
    supervisor,
    case,
    another_case,
    assistant,
    parts,
):
    configure(supervisor)
    args = selected(assistant, case)
    [token] = args["tokens"]
    foreign = selected(assistant, another_case)["tokens"][0]
    for tokens in ([], [token, token], [token, foreign], [None], token, [token, "X" * 64]):
        with pytest.raises(ValidationError):
            issue_labels(**(args | {"tokens": tokens}))
    with pytest.raises(ValidationError):
        issue_labels(**(args | {"request": request_of(supervisor)}))
    issued.correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        reason="Count corrected.",
        containers=2,
    )
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**args)
    assert not LabelIssue.objects.exists()


def test_container_count_maps_to_pages_and_one_issue_across_layouts(
    renderer,
    supervisor,
    accessioner,
    accession_args,
    plain_assistant,
):
    details = accession_args()
    details["parts"][0].update(containers=3, container_label="Zzsealed")
    case = accession_case(actor=accessioner, **details)
    first = configure(supervisor)
    form = selected(plain_assistant, case)
    data = issue_labels(**form)
    text = pdf_text(data)
    assert text.count("\f") == 3 and text.count(case.parts.get().label) == 3
    assert "Zzsealed" not in text
    issue = LabelIssue.objects.get()
    assert issue.layout == first and issue.ordinal == 1 and issue.pages == 3
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**form, reason="This is still a stale first issue.")
    second = configure(supervisor, expected_revision=1, barcode=Barcode.CODE128)
    with pytest.raises(ValidationError, match="layout changed"):
        issue_labels(**form)
    new = selected(plain_assistant, case)
    with pytest.raises(ValidationError, match="reason"):
        issue_labels(**new, reason="  ")
    reason = "Label stock jammed."
    issue_labels(**new, reason=reason)
    options = label_options(plain_assistant, case.pk, "container")
    [item] = options.items
    assert (item.issued, item.reprints, item.pages) == (2, 1, 3)
    recent, original = options.history
    assert recent.reason == reason and recent.actor == plain_assistant.username
    assert recent.layout_revision == second.revision and original.layout_revision == first.revision
    assert recent.ordinal == 2 and recent.pages == 3
    assert AuditEvent.objects.get(action=services.REPRINTED).reason == reason


def test_cassettes_and_slides_belong_to_active_material(
    renderer,
    case,
    grossed,
    parts,
    assistant,
    supervisor,
    histotechnologist,
    he,
):
    configure(supervisor, "cassette")
    configure(supervisor, "slide")
    first, second = Block.objects.filter(part=parts[0]).order_by("number")
    args = selected(histotechnologist, case, "cassette", all_items=True)
    withdraw_block(
        actor=assistant,
        case_id=case.pk,
        block_id=second.pk,
        expected_revision=second.revision,
        reason="Not submitted.",
    )
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**args)
    assert not LabelIssue.objects.exists()
    data = issue_labels(**selected(histotechnologist, case, "cassette", all_items=True))
    assert f"{case.number}-A1" in pdf_text(data)
    (cut,) = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(first.pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(first.pk, 2, 1)], kind="unstained"
    )
    prepare_from_part(
        actor=histotechnologist,
        case_id=case.pk,
        part_id=parts[1].pk,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        name="New catalog wording",
        reason="Catalog edited.",
    )
    with CaptureQueriesContext(connection) as queries:
        rows = label_options(assistant, case.pk, "slide").items
    assert [row.stain for row in rows] == ["HE", "Unstained", "HE"]
    assert all('FROM "catalog_stain"' not in q["sql"] for q in queries)
    assert sum('"catalog_stainrevision"' in q["sql"] for q in queries) == 1
    args = selected(assistant, case, "slide", all_items=True)
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=cut.pk,
        expected_revision=cut.revision,
        reason="Damaged.",
        to_cut_again=True,
    )
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**args)
    text = pdf_text(issue_labels(**selected(assistant, case, "slide", all_items=True)))
    assert f"{case.number}-A1-2" in text and "Unstained" in text
    assert f"{case.number}-B-1" in text and "HE" in text
    assert f"{case.number}-A1-1" not in text and "New catalog wording" not in text
    assert LabelIssue.objects.filter(slide__isnull=False).count() == 2


def test_cancelled_case_has_no_live_label_options(case, supervisor):
    configure(supervisor)
    args = selected(supervisor, case)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate requisition.")
    with pytest.raises(Case.DoesNotExist):
        label_options(supervisor, case.pk, "container")
    with pytest.raises(ValidationError):
        issue_labels(**args)
    assert not LabelIssue.objects.exists()


def test_sign_out_closes_label_work(renderer, drafted, signer, supervisor):
    configure(supervisor)
    args = selected(supervisor, drafted)
    sign(signer, drafted)
    with pytest.raises(Case.DoesNotExist):
        label_options(supervisor, drafted.pk, "container")
    with pytest.raises(ValidationError):
        issue_labels(**args)
    assert not LabelIssue.objects.exists()


@pytest.mark.parametrize("failure", ["pdf", "audit"])
def test_failed_batch_issues_nothing(renderer, case, supervisor, monkeypatch, failure):
    configure(supervisor, include_name=True)
    args = selected(supervisor, case, all_items=True)
    if failure == "pdf":

        def fail(*args, **kwargs):
            raise pdf.RenderError("Private content")

        monkeypatch.setattr(render, "render_pdf", fail)
    else:
        original = services.record_event

        def fail(**kwargs):
            original(**kwargs)
            if LabelIssue.objects.count() == 2:
                raise ValidationError("Audit not saved.")

        monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(ValidationError) as error:
        issue_labels(**args)
    assert "Private content" not in str(error.value)
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])
    assert not AuditEvent.objects.filter(action=services.ISSUED).exists()


def test_database_keeps_layout_and_issuance_history(renderer, case, supervisor):
    layout = configure(supervisor)
    issue_labels(**selected(supervisor, case))
    issue = LabelIssue.objects.get()
    for model in (LabelLayout, LabelIssue):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.update(reason="Retrospective change.")
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {model._meta.db_table}")
    for ordinal, reason in [(1, ""), (2, "  "), (3, "Gap")]:
        with pytest.raises(IntegrityError), transaction.atomic():
            LabelIssue.objects.create(
                layout=layout,
                part_id=issue.part_id,
                identifier=issue.identifier,
                pages=issue.pages,
                actor=supervisor,
                ordinal=ordinal,
                reason=reason,
            )
    assert LabelIssue.objects.count() == LabelLayout.objects.count() == 1


def test_mixed_initial_and_reprint_needs_reason_for_the_issued_item(
    renderer, supervisor, case, parts
):
    configure(supervisor)
    issue_labels(**selected(supervisor, case))
    batch = selected(supervisor, case, all_items=True)
    batch["tokens"].reverse()  # PDF and history still follow part order.
    with pytest.raises(ValidationError, match="reason"):
        issue_labels(**batch)
    assert not LabelIssue.objects.filter(part=parts[1]).exists()
    reason = "Damaged label on the first part."
    text = pdf_text(issue_labels(**batch, reason=reason))
    assert text.index(parts[0].label) < text.index(parts[1].label)
    second, initial = LabelIssue.objects.order_by("pk")[1:]
    assert second.ordinal == 2 and second.reason == reason
    assert initial.ordinal == 1 and initial.reason == ""
    assert second.issued_at == initial.issued_at
    with pytest.raises(ValidationError, match="changed"):
        issue_labels(**batch, reason=reason)
    assert LabelIssue.objects.count() == 3


def test_oversized_batch_cannot_partially_issue_or_read_a_name(
    supervisor,
    accessioner,
    accession_args,
    monkeypatch,
):
    configure(supervisor, include_name=True)
    details = accession_args()
    details["parts"][0]["containers"] = render.MAX_PAGES + 1
    case = accession_case(actor=accessioner, **details)
    form = selected(supervisor, case)
    monkeypatch.setattr(services, "_name", lambda *_: pytest.fail("Read a name for a refused PDF"))
    with pytest.raises(ValidationError, match="labels for one PDF"):
        issue_labels(**form)
    assert not LabelIssue.objects.exists() and not access.noted(form["request"])


def test_named_issue_redacts_the_patient_name_in_a_non_http_traceback(
    settings, monkeypatch, supervisor, case
):
    settings.DEBUG = False
    configure(supervisor, include_name=True)

    def fail_render(*args, patient_name, **kwargs):
        assert patient_name
        raise BufferError("Test rendering failure.")

    monkeypatch.setattr(pdf, "renderer_error", lambda: None)
    monkeypatch.setattr(render, "render_pdf", fail_render)
    with pytest.raises(BufferError) as caught:
        issue_labels(**selected(supervisor, case))

    reporter = SafeExceptionReporterFilter()
    for entry in caught.traceback:
        if entry.frame.code.name == "fail_render":
            variables = dict(reporter.get_traceback_frame_variables(None, entry.frame.raw))
            assert variables["patient_name"] == reporter.cleansed_substitute
            break
    else:
        pytest.fail("No rendering frame in the traceback.")
    assert not LabelIssue.objects.exists()


def test_no_patient_name_cannot_silently_make_an_unnamed_label(
    supervisor,
    identified,
    case,
    monkeypatch,
):
    monkeypatch.setattr(pdf, "renderer_error", lambda: None)
    configure(supervisor, include_name=True)
    identified.refresh_from_db()
    update_patient(
        actor=supervisor,
        patient_id=identified.pk,
        expected_revision=identified.revision,
        family_name="",
        given_names="",
        reason="Identified by the supplied record number alone.",
    )
    args = selected(supervisor, case)
    with pytest.raises(ValidationError, match="requires a patient name"):
        issue_labels(**args)
    assert not LabelIssue.objects.exists() and not access.noted(args["request"])


def test_layout_rolls_back_if_the_history_fails(supervisor, monkeypatch):
    def fail(**kwargs):
        raise ValidationError("Could not record the event.")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(ValidationError, match="record the event"):
        configure(supervisor)
    assert not LabelLayout.objects.exists()
