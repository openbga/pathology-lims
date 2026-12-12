"""Full identifiers come from the same keys as the laboratory's printed labels."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.days import laboratory_date
from cases.models import CaseNumberCounter
from core.models import AuditEvent
from histology.selectors import case_slides, slide_by_identifier
from histology.services import gross_part
from histology.tests.helpers import accession_case
from labels.models import Barcode, LabelIssue, LabelKind
from labels.selectors import TARGET
from labels.services import issue_labels
from labels.tests.helpers import configure, selected
from labels.tests.test_render import texts
from stations.identifiers import MAX_LENGTH, Identifier, parse, resolve
from stations.models import Scan
from stations.selectors import lookup_token
from stations.services import SCANNED, lookup


@pytest.mark.parametrize(
    "text",
    [
        "",
        None,
        False,
        123,
        [],
        "S26-123",
        "S26-000000",
        "S26-0000001",
        "S26-2147483648",
        "ABCD26-000001",
        "S26-000001-A0",
        "S26-000001-AAA1",
        "S26-000001-A01",
        "S26-000001-A1-01",
        "S26-000001-ZZ32768",
        "S26-000001-Z-32768",
        "S26-000001-A-0",
        "S26-000001-A-1-1",
        "S26-000001-Å",
        "S26-０００００１-A",
        "s26-000001",
        "S26-000001-a",
        " S26-000001",
        "S26-000001\n",
        "S26-000001\x00",
        "S26-000001-A-" + "1" * 5000,
        "A-1",
        "A1-1",
        "AA1",
    ],
)
def test_only_whole_canonical_ascii(text):
    assert parse(text) is None


def test_printed_ranges_and_distinct_direct_and_block_identifiers():
    longest = "ABC99-2147483647-ZZ32767-32767"
    assert len(longest) == MAX_LENGTH
    assert parse(longest) == Identifier("ABC99-2147483647", "ZZ", 32767, 32767)
    assert parse("S26-000001-A1") == Identifier("S26-000001", "A", 1, None)
    assert parse("S26-000001-A-1") == Identifier("S26-000001", "A", None, 1)
    assert parse("S26-000001-A1-1") == Identifier("S26-000001", "A", 1, 1)
    assert parse("AB00-1000000-AA") == Identifier("AB00-1000000", "AA", None, None)


@pytest.mark.django_db
def test_across_six_digits_and_beyond_z(accessioner, accession_args, plain_assistant):
    year = laboratory_date(timezone.now()).year % 100
    CaseNumberCounter.objects.create(key=f"S{year:02d}", last=999999)
    part = accession_args()["parts"][0]
    case = accession_case(
        actor=accessioner, **accession_args(parts=[part.copy() for _ in range(27)])
    )
    last = case.parts.order_by("sequence").last()
    gross_part(
        actor=plain_assistant,
        case_id=case.pk,
        part_id=last.pk,
        description="Synthetic.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example"],
    )
    item = resolve(accessioner, f"S{year:02d}-1000000-AA1")
    assert item.kind == "block" and item.pk == last.blocks.get().pk


@pytest.mark.django_db
@pytest.mark.parametrize("code", list(Barcode))
def test_every_printed_label_opens_its_exact_item(
    code, case, material, supervisor, plain_assistant, billing, renderer
):
    for kind in LabelKind:
        configure(supervisor, kind, barcode=code)
        data = issue_labels(**selected(plain_assistant, case, kind, all_items=True))
        pages = texts(data)
        issues = LabelIssue.objects.filter(layout__kind=kind).order_by("pk")
        for page, issue in zip(pages, issues, strict=True):
            text = "".join(page.split())
            assert text.startswith(issue.identifier)
            token = lookup_token(billing)
            found = lookup(actor=billing, token=token, identifier=issue.identifier)
            assert found.outcome == "found"
            assert found.item.kind == TARGET[kind]
            assert found.item.pk == getattr(issue, f"{TARGET[kind]}_id")
            assert found.item.case_id == case.pk and found.item.patient_id == case.patient_id
            assert found.item.identifier == issue.identifier
            assert lookup(actor=billing, token=token, identifier=issue.identifier) == found
    assert Scan.objects.count() == LabelIssue.objects.count() == 7
    assert Scan.objects.filter(station="lookup", actor=billing).count() == 7
    assert AuditEvent.objects.filter(action=SCANNED, after__case=case.pk).count() == 7


@pytest.mark.django_db
def test_case_and_shortcuts_are_distinct(case, material, billing):
    token = lookup_token(billing)
    item = lookup(actor=billing, token=token, identifier=case.number).item
    assert (item.kind, item.pk, item.identifier) == ("case", case.pk, case.number)
    with pytest.raises(ValidationError):
        lookup(actor=billing, token=token, identifier=material.part.label)
    assert Scan.objects.count() == 1
    slides = case_slides(billing, case.pk)
    for code, expected in [("a1-1", material.slide), ("A-1", material.direct)]:
        row, error = slide_by_identifier(slides, case.number, code)
        assert error is None and row.pk == expected.pk
        assert resolve(billing, code) is None


@pytest.mark.django_db
def test_unknown_input_never_persists_or_reaches_queries(
    accessioner, accession_args, caplog, billing, identified
):
    private = "Zz-private-container-2098"
    details = accession_args()
    details["parts"][0]["container_label"] = private
    case = accession_case(actor=accessioner, **details)
    values = [private, identified.family_name, identified.number, "ZZ-ID-90417"]
    with CaptureQueriesContext(connection) as queries:
        for value in values + [case.number + "-A1", case.number + "-Z-1", case.number + "-B"]:
            reply = lookup(actor=billing, token=lookup_token(billing), identifier=value)
            assert reply.outcome == "unknown" and reply.item is reply.confirmed is None
    assert Scan.objects.filter(scanned_id=None, case=None, outcome="unknown").count() == 7
    audit = list(AuditEvent.objects.filter(action=SCANNED).values("before", "after", "reason"))
    assert len(audit) == 7
    data = json.dumps(audit) + str(list(Scan.objects.values())) + caplog.text
    sql = " ".join(q["sql"] for q in queries)
    for value in values:
        assert value not in data and value not in sql
    assert "container_label" not in sql and 'FROM "patients_patient"' not in sql


@pytest.mark.django_db
def test_lookup_requires_active_staff_even_with_a_valid_token(make_user, clinic, case, billing):
    valid = lookup_token(billing)
    for user in (
        make_user("guest", client=clinic),
        make_user("no_role", is_superuser=True),
        make_user("inactive", "supervisor", is_active=False),
    ):
        with pytest.raises(PermissionDenied):
            lookup_token(user)
        with pytest.raises(PermissionDenied):
            resolve(user, case.number)
        with pytest.raises(PermissionDenied):
            lookup(actor=user, token=valid, identifier=case.number)
    billing.groups.clear()
    with pytest.raises(PermissionDenied):
        lookup(actor=billing, token=valid, identifier=case.number)
    assert not Scan.objects.exists()
