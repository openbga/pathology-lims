"""What reaches a clinical specimen beside its case page: custody, container labels, requisition
follow-up, retention, the assistant look-up, and the migration's own rules. Synthetic data only."""

from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from archive.loans import NO_TISSUE, request_loan
from cases.models import Case, Part
from cases.selectors import case_facts
from cases.services import accession_case
from cases.status import CANCELLED, status_of
from cases.tests.issued import cancel_case
from cases.tests.test_clinical_cases import (  # noqa: F401
    LABEL,
    case,
    clinical,
    clinical_args,
    serum,
    urine,
)
from catalog import report_template_scope, report_templates
from catalog.models import CaseType
from catalog.services import create_reason
from custody.models import CustodyEvent
from custody.tests.helpers import location, move
from labels.models import LabelIssue, LabelKind
from labels.selectors import label_options
from labels.services import issue_labels
from labels.tests.helpers import configure, selected
from labels.tests.test_services import pdf_text
from referrals.dispatch_selectors import options as dispatch_options
from referrals.dispatch_views import case_panel
from reports.tests.conftest import renderer  # noqa: F401
from requisitions.tests.helpers import decided, raised
from retention.dates import add_period
from retention.dates import case_panel as retention_panel
from retention.services import create_rule
from stations.models import Kind, Station
from stations.selectors import workspace

MIGRATION = import_module("cases.migrations.0008_clinical_specimens")


@pytest.fixture
def specimen(case):  # noqa: F811
    return case.parts.get(designator="A")


def test_a_specimen_is_handed_over_and_the_handling_corrected(
    supervisor,
    accessioner,
    case,  # noqa: F811
    specimen,
):
    bench, fridge = location(supervisor), location(supervisor, "FRIDGE")
    move(accessioner, case, specimen, bench)
    move(accessioner, case, specimen, fridge, correction=True, reason="Wrong shelf recorded.")
    assert [event.destination.location_id for event in CustodyEvent.objects.order_by("pk")] == [
        bench.pk,
        fridge.pk,
    ]


def test_container_labels_print_the_identifier_only(
    renderer,  # noqa: F811
    supervisor,
    case,  # noqa: F811
    specimen,
):
    configure(supervisor)
    text = pdf_text(issue_labels(**selected(supervisor, case)))
    assert text.count(specimen.label) == 2  # one page per container
    assert LABEL not in text
    assert LabelIssue.objects.get().pages == 2
    for kind in (LabelKind.CASSETTE, LabelKind.SLIDE):
        assert not label_options(supervisor, case.pk, kind).items


def test_a_requisition_problem_is_raised_and_a_specimen_rejected(
    supervisor,
    accessioner,
    case,  # noqa: F811
    specimen,
):
    reason = create_reason(actor=supervisor, code="LEAK", name="Leaking container")
    issue = raised(accessioner, case, reason, specimen, specimen_failure=True)
    decided(accessioner, issue, "reject", reviewed_material=True)
    case.refresh_from_db()
    assert status_of(accessioner, case) == "accessioned"
    # Rejecting the last one cancels the case, as for tissue.
    last = raised(accessioner, case, reason, case.parts.get(designator="B"), specimen_failure=True)
    decided(accessioner, last, "reject", cancel=True)
    assert status_of(accessioner, case) == CANCELLED


def test_retention_dates_each_specimen_from_its_own_rules(client, supervisor, case):  # noqa: F811
    def rule(item_type, amount, starts_from="receipt"):
        return create_rule(
            actor=supervisor,
            item_type=item_type,
            amount=amount,
            unit="days",
            starts_from=starts_from,
            source="Synthetic policy",
        )

    def rows():
        facts = case_facts(supervisor, case.pk, records=True, clinical=True)
        return retention_panel(supervisor, facts).rows

    assert case_panel(supervisor, case_facts(supervisor, case.pk, clinical=True)) is None
    # Residual tissue rules are not about clinical specimens.
    rule("residual_tissue", 14)
    requisition, *specimens = rows()
    assert requisition.item_type == "requisition"
    assert [row.identifier for row in specimens] == [
        part.label for part in case.parts.order_by("sequence")
    ]
    assert {(row.item_type, row.label) for row in specimens} == {
        ("clinical_specimen", "Clinical specimen")
    }
    assert all(row.kept.until is None and not row.kept.waits for row in specimens)

    # The date comes from the rule alone: the case is open and no result is recorded.
    rule("clinical_specimen", 7)
    received = timezone.localdate(case.received_at)
    assert {row.kept.until for row in rows()[1:]} == {add_period(received, 7, "days")}
    assert {row.kept.basis for row in rows()[1:]} == {"7 days from receipt in the laboratory"}

    client.force_login(supervisor)
    note = b"Check them before discarding it."
    assert note in client.get(reverse("cases:detail", args=[case.pk])).content
    hold = client.get(reverse("retention:hold-place", args=[case.pk]))
    assert b"residual tissue or clinical specimens" in hold.content

    # No report is signed on a clinical case, so a rule counted from it waits, and a cancelled
    # case counts from its cancellation.
    rule("clinical_specimen", 30, starts_from="report")
    assert {(row.kept.until, row.kept.waits) for row in rows()[1:]} == {
        (None, "the first signed report")
    }
    assert note not in client.get(reverse("cases:detail", args=[case.pk])).content
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate accession")
    cancelled = timezone.localdate(Case.objects.get(pk=case.pk).cancelled_at)
    assert {row.kept.until for row in rows()[1:]} == {add_period(cancelled, 30, "days")}


def test_no_retrieval_send_out_or_station_work_is_offered(
    supervisor,
    case,  # noqa: F811
    specimen,
):
    with pytest.raises(ValidationError) as refused:
        request_loan(
            actor=supervisor,
            case_number=case.number,
            requester="Example Reference Laboratory",
            purpose="Synthetic review",
            needed_by=None,
        )
    assert refused.value.message_dict == {"case_number": [NO_TISSUE.format(number=case.number)]}
    with pytest.raises(Case.DoesNotExist):
        dispatch_options(supervisor, case.pk)
    for station, kind, item in (
        (Station.GROSSING, Kind.PART, specimen.pk),
        (Station.ASSEMBLY, Kind.CASE, case.pk),
    ):
        with pytest.raises(Case.DoesNotExist):
            workspace(supervisor, case_id=case.pk, station=station, kind=kind, item_id=item)


def test_a_report_template_is_not_limited_to_a_clinical_case_type(
    supervisor,
    clinical,  # noqa: F811
    surgical,
):
    fields = {"case_types": {surgical.pk: surgical.revision, clinical.pk: clinical.revision}}
    with pytest.raises(ValidationError) as refused:
        report_templates._scope(fields, lock=False)
    assert refused.value.message_dict == {"case_types": [report_templates.NOT_CLINICAL]}
    offered = report_template_scope.SOURCES["case_types"][1]()
    assert surgical in offered and clinical not in offered


def test_the_migration_is_not_unapplied_over_a_clinical_case(case):  # noqa: F811
    with pytest.raises(DatabaseError, match="stays applied"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(MIGRATION.GUARD)


def test_unapplying_puts_the_earlier_part_rules_back(
    accessioner,
    accession_args,
    clinical,  # noqa: F811
    punch,
):
    """The reversed SQL and the rules again, in one transaction of a laboratory with no clinical
    case: tissue parts keep their rules both ways."""
    with connection.cursor() as cursor:
        cursor.execute(MIGRATION.GUARD)
        cursor.execute(MIGRATION.REVERSE)
        cursor.execute("SELECT count(*) FROM pg_proc WHERE proname LIKE 'cases\\_clinical%'")
        assert cursor.fetchone() == (0,)
    part = Part.objects.get(case_id=accession_case(actor=accessioner, **accession_args()).pk)
    with pytest.raises(DatabaseError, match="requires a count"), transaction.atomic():
        Part.objects.create(
            case_id=part.case_id,
            sequence=9,
            designator="I",
            created_by=accessioner,
            procedure=punch,
        )
    with connection.cursor() as cursor:
        cursor.execute(MIGRATION.RULES)
    with pytest.raises(DatabaseError, match="cannot switch"), transaction.atomic():
        CaseType.objects.filter(pk=part.case.case_type_id).update(kind="clinical")
