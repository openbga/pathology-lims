"""Stored receipt facts and their role-specific presentations."""

from datetime import date
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from cases.models import Case, CaseNumberCounter
from cases.numbering import format_number
from cases.selectors import case_facts, list_rows
from cases.services import accession_case
from clients.models import Clinician, ClinicianAffiliation
from core.models import AuditEvent
from patients.ages import lab_today
from patients.selectors import offered_patient
from patients.services import create_patient, update_patient


@pytest.mark.parametrize(
    ("born", "days", "clinical", "ranges"),
    [
        (
            date(1970, 3, 15),
            [date(2025, 3, 14), date(2025, 3, 15)],
            ["54 years", "55 years"],
            ["54–55 years"] * 2,
        ),
        (
            date(2024, 12, 25),
            [date(2024, 12, 31), date(2025, 1, 1)],
            ["6 days", "7 days"],
            ["Under 2 years"] * 2,
        ),
        (
            date(2020, 2, 29),
            [date(2022, 2, 28), date(2022, 3, 1)],
            ["23 months", "2 years"],
            ["1–2 years"] * 2,
        ),
        (None, [date(2025, 6, 1)], [""], [""]),
    ],
)
def test_age_precision_by_capability(
    born,
    days,
    clinical,
    ranges,
    client,
    accessioner,
    viewer_accessioner,
    accession_args,
    female,
):
    patient = create_patient(
        actor=accessioner, sex=female, family_name="Synthetic", birth_date=born
    )
    client.force_login(accessioner)
    for collected, exact, band in zip(days, clinical, ranges, strict=True):
        row = accession_case(
            actor=accessioner, **accession_args(patient=patient, collected_on=collected)
        )
        if band == "Under 2 years":
            assert Case.objects.get(pk=row.pk).age_range_upper_years == 1
        assert case_facts(accessioner, row.pk).age == band
        assert case_facts(viewer_accessioner, row.pk).age == exact
        detail = client.get(reverse("cases:detail", args=[row.pk]))
        assert detail.context["case"].age == band
        for user, expected_columns in (
            (accessioner, {"age_range_upper_years", "age_estimated"}),
            (viewer_accessioner, {"age_value", "age_unit", "age_estimated"}),
        ):
            values = list_rows(user).get(case_pk=row.pk)
            assert {k for k in values if k.startswith("age_")} == expected_columns
        event = AuditEvent.objects.get(action="case.accessioned", object_id=str(row.pk))
        assert {k: v for k, v in event.after.items() if k.startswith("age")} == {"age_range": band}
    listing = client.get(reverse("cases:list"))
    page = listing.context["page_obj"]
    assert page.paginator.object_list == []
    rows = page.object_list
    assert isinstance(rows, list)
    assert {r["age"] for r in rows} == set(ranges)
    assert all(not any(key.startswith("age_") for key in r) for r in rows)


def test_receipt_rechecks_the_revision_in_patient_facts(
    accessioner, viewer_accessioner, patient, accession_args
):
    chosen = offered_patient(accessioner, patient.pk)
    corrected = update_patient(
        actor=viewer_accessioner,
        patient_id=chosen.pk,
        expected_revision=chosen.revision,
        reason="Corrected the synthetic requisition",
        family_name="Synthetic corrected",
    )
    with pytest.raises(ValidationError, match="patient changed"):
        accession_case(actor=accessioner, **accession_args(patient=chosen))
    assert not CaseNumberCounter.objects.exists()
    receipt = accession_case(actor=accessioner, **accession_args(patient=corrected))
    assert Case.objects.get(pk=receipt.pk).patient_id == chosen.pk


def test_finder_has_the_same_age_boundary(client, accessioner, viewer_accessioner, clinic, female):
    born = lab_today()
    facts = create_patient(
        actor=accessioner,
        family_name="Synthetic",
        sex=female,
        birth_date=born,
        birth_date_estimated=True,
    )
    path = reverse("cases:new", query={"client": clinic.pk})
    for user, age in (
        (accessioner, "Under 2 years (estimated)"),
        (viewer_accessioner, "0 days (estimated)"),
    ):
        client.force_login(user)
        page = client.post(
            path, {"patient_mode": "existing", "patient_lookup": facts.number, "find_patient": "1"}
        )
        choices = list(page.context["form"].fields["patient"].choices)
        assert any(age in label for _, label in choices)
        if user == accessioner:
            assert b"0 days" not in page.content


def test_snapshot_and_affiliation_survive_updates(
    accessioner, accession_args, unknown_sex, female, clinician, other_clinic
):
    args = accession_args(ordering_clinician=clinician)
    row = accession_case(actor=accessioner, **args)
    other = create_patient(actor=accessioner, family_name="Other Synthetic", sex=female)
    stranger = Clinician.objects.create(given_names="Second", family_name="Synthetic")
    for update in (
        {"patient_id": other.pk},
        {"sex_at_collection_id": unknown_sex.pk},
        {"sex_label": "Changed"},
        {"age_range_upper_years": 3},
        {"age_value": 3},
        {"age_unit": "days"},
        {"age_estimated": True},
        {"collected_on": date(2020, 1, 10)},
        {"ordering_clinician_id": stranger.pk},
        {"client_id": other_clinic.pk},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Case.objects.filter(pk=row.pk).update(**update)
    assert (
        Case.objects.filter(pk=row.pk).update(
            patient_id=args["patient"].pk, ordering_clinician_id=clinician.pk
        )
        == 1
    )
    assert accession_case(actor=accessioner, **args).sequence == row.sequence + 1
    ClinicianAffiliation.objects.filter(client_id=args["client"].pk, clinician=clinician).update(
        is_active=False
    )
    assert Case.objects.filter(pk=row.pk).update(ordering_clinician_id=clinician.pk) == 1
    with pytest.raises(ValidationError) as refused:
        accession_case(actor=accessioner, **args)
    assert "ordering_clinician" in refused.value.message_dict


def test_database_requires_issued_sequence_and_accurate_facts(accessioner, accession_args, nongyn):
    args = accession_args()
    original = accession_case(actor=accessioner, **args)

    def draft(case_type, sequence, **fields):
        row = Case.objects.get(pk=original.pk)
        row.pk = None
        row.case_type = case_type
        row.sequence = sequence
        row.number = format_number(case_type.prefix, row.year, sequence)
        row.submission_id = uuid4()
        for name, value in fields.items():
            setattr(row, name, value)
        return row

    for row in (draft(nongyn, 1), draft(args["case_type"], 2)):
        with pytest.raises(IntegrityError, match="issued"), transaction.atomic():
            row.save(force_insert=True)
    second = accession_case(actor=accessioner, **args)
    assert second.sequence == 2
    CaseNumberCounter.objects.update(last=3)
    for fields in (
        {"age_value": 4},
        {"age_range_upper_years": None},
        {"age_unit": "days"},
        {"sex_label": "Different"},
    ):
        with pytest.raises(IntegrityError, match="copies"), transaction.atomic():
            draft(args["case_type"], 3, **fields).save(force_insert=True)
    draft(args["case_type"], 3).save(force_insert=True)
    assert accession_case(actor=accessioner, **args).sequence == 4


@pytest.mark.parametrize(
    ("born", "days", "clinical", "band"),
    [
        (
            date(2025, 3, 5),
            (date(2025, 3, 14), date(2025, 3, 15)),
            ("9 days", "10 days"),
            "Under 2 years",
        ),
        (
            date(1970, 3, 15),
            (date(2025, 3, 14), date(2025, 3, 15)),
            ("54 years", "55 years"),
            "54–55 years",
        ),
    ],
)
def test_age_on_case_and_linked_patient_pages(
    client,
    monkeypatch,
    accessioner,
    billing,
    viewer_accessioner,
    accession_args,
    female,
    born,
    days,
    clinical,
    band,
):
    selected = create_patient(
        actor=accessioner, sex=female, family_name="Synthetic", birth_date=born
    )
    patient_url = reverse("patients:detail", args=[selected.pk])
    for day, exact in zip(days, clinical, strict=True):
        monkeypatch.setattr("patients.selectors.lab_today", lambda day=day: day)
        receipt = accession_case(
            actor=accessioner, **accession_args(patient=selected, collected_on=day)
        )
        for reader, shown in ((billing, band), (viewer_accessioner, exact)):
            client.force_login(reader)
            detail = client.get(reverse("cases:detail", args=[receipt.pk]))
            assert detail.context["case"].age == shown
            assert f'href="{patient_url}"' in detail.content.decode()
            patient_page = client.get(patient_url)
            assert patient_page.context["patient"].age_text == shown
            directory = client.get(reverse("patients:list"))
            listed = next(row for row in directory.context["page_obj"] if row.pk == selected.pk)
            assert listed.age == listed.age_text == shown
            if reader == billing and "days" in exact:
                assert all(
                    exact.encode() not in page.content for page in (detail, patient_page, directory)
                )
