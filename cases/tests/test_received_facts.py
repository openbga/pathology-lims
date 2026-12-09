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
    ("born", "days", "answers", "ranges"),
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
        (
            date(2025, 3, 15),
            [date(2025, 1, 1)],
            ["Clinical age unavailable. Check the collection date and the patient record."],
            ["Under 2 years"],
        ),
        (date(2025, 3, 15), [date(2024, 12, 31)], [""], [""]),
        (None, [date(2025, 6, 1)], [""], [""]),
    ],
)
def test_age_precision_by_capability(
    born,
    days,
    answers,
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
    for collected, answer, band in zip(days, answers, ranges, strict=True):
        row = accession_case(
            actor=accessioner, **accession_args(patient=patient, collected_on=collected)
        )
        if band == "Under 2 years":
            assert Case.objects.get(pk=row.pk).age_range_upper_years == 1
        for reader in (accessioner, viewer_accessioner):
            client.force_login(reader)
            assert case_facts(reader, row.pk).age == band
            detail = client.get(reverse("cases:detail", args=[row.pk]))
            assert detail.context["case"].age == band
            values = list_rows(reader).get(case_pk=row.pk)
            assert {k for k in values if k.startswith("age_")} == {
                "age_range_upper_years",
                "age_estimated",
            }
        revealed = client.post(
            reverse("cases:collection-age", args=[row.pk]), HTTP_HX_REQUEST="true"
        )
        assert revealed.status_code == (200 if answer else 404)
        if answer:
            assert revealed.context["lines"] == [answer]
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


def test_finder_has_the_same_age_boundary(
    client, accessioner, viewer_accessioner, clinic, female, accession_args
):
    born = lab_today()
    facts = create_patient(
        actor=accessioner,
        family_name="Synthetic",
        sex=female,
        birth_date=born,
        birth_date_estimated=True,
    )
    path = reverse("cases:new", query={"client": clinic.pk})
    for user in (accessioner, viewer_accessioner):
        client.force_login(user)
        page = client.post(
            path, {"patient_mode": "existing", "patient_lookup": facts.number, "find_patient": "1"}
        )
        choices = list(page.context["form"].fields["patient"].choices)
        assert any("Under 2 years (estimated)" in label for _, label in choices)
        assert b"0 days" not in page.content

    # A holder can record the same estimated patient; the receipt and event retain their
    # ordinary precision. Only the explicit reveal shows the estimated clinical value.
    receipt = accession_case(
        actor=viewer_accessioner,
        **accession_args(patient=facts, collected_on=born, received_at=None),
    )
    assert not hasattr(receipt, "age_value")
    event = AuditEvent.objects.get(action="case.accessioned", object_id=str(receipt.pk))
    assert {key: value for key, value in event.after.items() if key.startswith("age")} == {
        "age_range": "Under 2 years (estimated)"
    }
    assert case_facts(viewer_accessioner, receipt.pk).age == "Under 2 years (estimated)"
    shown = client.post(reverse("cases:collection-age", args=[receipt.pk]), HTTP_HX_REQUEST="true")
    assert shown.context["lines"] == ["0 days (estimated)"]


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
        for reader in (billing, viewer_accessioner):
            client.force_login(reader)
            detail = client.get(reverse("cases:detail", args=[receipt.pk]))
            assert detail.context["case"].age == band
            assert f'href="{patient_url}"' in detail.content.decode()
            patient_page = client.get(patient_url)
            assert patient_page.context["patient"].age_text == band
            directory = client.get(reverse("patients:list"))
            listed = next(row for row in directory.context["page_obj"] if row.pk == selected.pk)
            assert listed.age == listed.age_text == band
            if "days" in exact:
                assert all(
                    exact.encode() not in page.content for page in (detail, patient_page, directory)
                )


@pytest.mark.confirmation
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("birth_day", "answer"),
    [
        (1, "10 days"),
        (20, "Clinical age unavailable. Check the collection date and the patient record."),
    ],
)
def test_collection_age_reveal(
    client, accessioner, viewer_accessioner, accession_args, female, birth_day, answer
):
    from django.db import connection

    from core.models import AccessKind, AccessRecord, RevealConfirmationRule

    from .conftest import PASSWORD

    patient = create_patient(
        actor=accessioner, sex=female, family_name="Synthetic", birth_date=date(2025, 2, birth_day)
    )
    case = accession_case(
        actor=accessioner,
        demonstration=True,
        **accession_args(patient=patient, collected_on=date(2025, 2, 11)),
    )
    # A later correction affects the patient page. The case must reveal its original snapshot.
    update_patient(
        actor=viewer_accessioner,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        birth_date=date(2025, 1, 1),
        reason="Corrected synthetic birth date",
    )
    back = reverse("cases:detail", args=[case.pk])
    address = reverse("cases:collection-age", args=[case.pk])
    gate = reverse("account-confirm-reveal")
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    assert (
        client.post(
            reverse("account_login"), {"login": viewer_accessioner.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    assert client.get(address).status_code == client.head(address).status_code == 405
    reads = AccessRecord.objects.filter(kind=AccessKind.REVEALED)
    age_reads = []

    def observe(execute, statement, params, many, context):
        if 'FROM "cases_case"' in statement and '"cases_case"."age_value"' in statement:
            age_reads.append(connection.in_atomic_block)
        return execute(statement, params, many, context)

    with connection.execute_wrapper(observe):
        detail = client.get(back)
        assert b"Under 2 years" in detail.content and answer.encode() not in detail.content
        assert address.encode() in detail.content
        for hx in (False, True):
            headers = {"HX-Request": "true"} if hx else {}
            asked = client.post(address, headers=headers)
            assert asked.status_code == (204 if hx else 302)
            assert asked["HX-Redirect" if hx else "Location"].startswith(gate)
            assert answer.encode() not in asked.content
        assert age_reads == [] and not reads.exists()
        assert client.post(gate, {"next": back, "confirm_password": PASSWORD}).status_code == 302
        assert not reads.exists()
        for hx in (True, False):
            headers = {"HX-Request": "true"} if hx else {}
            shown = client.post(address, headers=headers)
            assert shown.status_code == 200 and shown.context["lines"] == [answer]
            assert b"data-vr-forget" in shown.content and "no-store" in shown["Cache-Control"]
            if not hx:
                assert str(case).encode() in shown.content and b"Back to case" in shown.content
            receipt = reads.get(request_ref=shown["X-Request-ID"])
            assert (receipt.account_id, receipt.object_type, receipt.object_id) == (
                viewer_accessioner.pk,
                "patients.patient",
                str(patient.pk),
            )
        assert age_reads == [True, True] and reads.count() == 2
        viewer_accessioner.user_permissions.clear()
        assert client.post(address).status_code == 403
        assert age_reads == [True, True] and reads.count() == 2


def test_empty_missing_and_denied_collection_age(
    client, accessioner, viewer_accessioner, billing, clinic, make_user, accession_args, female
):
    from core.models import AccessKind, AccessRecord

    patient = create_patient(actor=accessioner, sex=female, family_name="Synthetic")
    row = accession_case(actor=accessioner, **accession_args(patient=patient))
    url = reverse("cases:collection-age", args=[row.pk])
    missing = reverse("cases:collection-age", args=[row.pk + 1000])
    client.force_login(viewer_accessioner)
    assert url.encode() not in client.get(reverse("cases:detail", args=[row.pk])).content
    assert client.post(url).status_code == client.post(missing).status_code == 404
    for user in (billing, make_user("unassigned", grant=True), make_user("portal", client=clinic)):
        client.force_login(user)
        assert client.post(url).status_code == client.post(missing).status_code == 403
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()
