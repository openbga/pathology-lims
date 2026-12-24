import uuid
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases import views
from cases.models import Case, Part
from cases.services import accession_case
from cases.tests.issued import move_case
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from patients.services import add_identifier, create_patient


@pytest.fixture
def data(accessioner, accession_args):
    args = accession_args()
    received = timezone.localtime(args["received_at"])
    return {
        "case_type": args["case_type"].pk,
        "priority": args["priority"].pk,
        "received_at": received.strftime("%Y-%m-%dT%H:%M"),
        "collected_on": received.date().isoformat(),
        "received_by": accessioner.pk,
        "received_via": "mail",
        "patient_mode": "existing",
        "patient_lookup": args["patient"].number,
        "patient": f"{args['patient'].pk}.{args['patient'].revision}",
        "submission_id": str(uuid.uuid4()),
        "part-TOTAL_FORMS": "1",
        "part-INITIAL_FORMS": "0",
        "part-0-containers": "1",
        "part-0-procedure": args["parts"][0]["procedure"].pk,
        "part-0-fixative": args["parts"][0]["fixative"].pk,
        "part-0-site_text": "Example tissue",
    }


def test_accession_find_add_and_save(client, accessioner, clinic, patient, mrn, data):
    add_identifier(
        actor=accessioner,
        patient_id=patient.pk,
        scheme=mrn.pk,
        value="SYNTH-77129",
        issuer="Example issuer",
    )
    client.force_login(accessioner)
    url = reverse("cases:new") + f"?client={clinic.pk}"
    for path in (reverse("cases:list"), reverse("cases:new"), url):
        assert client.get(path).status_code == 200
    result = client.post(url, {**data, "find_patient": "1", "patient_lookup": "77129"})
    assert b"No active patient matched" in result.content
    data["patient_lookup"] = "SYNTH-77129"
    result = client.post(url, {**data, "find_patient": "1"})
    assert patient.number.encode() in result.content and b"Zzcasefamily" not in result.content
    assert AccessRecord.objects.filter(kind=AccessKind.FOUND, object_id=str(patient.pk)).exists()
    patient.refresh_from_db()
    data["patient"] = f"{patient.pk}.{patient.revision}"
    result = client.post(url, {**data, "add_part": "1"})
    assert b"Part B" in result.content and b"Example tissue" in result.content
    assert result.context["formset"].forms[1]["containers"].value() == "1"
    data["part-TOTAL_FORMS"] = "2"
    for key in list(data):
        if key.startswith("part-0-"):
            data[key.replace("part-0-", "part-1-")] = data[key]
    result = client.post(url, data)
    assert result.status_code == 302, result.context["form"].errors if result.context else ""
    case = Case.objects.get()
    assert case.parts.count() == 2
    assert result.url == reverse("cases:detail", args=[case.pk])
    detail = client.get(result.url)
    assert detail.status_code == 200 and case.number.encode() in detail.content
    assert b"Zzcasefamily" not in detail.content
    assert "no-store" in detail["Cache-Control"]
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).exists()
    # An edited retry opens the original receipt and reports exactly what happened.
    repeated = client.post(url, {**data, "part-TOTAL_FORMS": "1"}, follow=True)
    assert repeated.redirect_chain[-1][0] == result.url
    assert b"This form was already saved" in repeated.content
    assert case.parts.count() == 2
    assert Case.objects.count() == 1


def test_create_new_patient_and_list_filters(client, accessioner, female, clinic, data):
    client.force_login(accessioner)
    url = reverse("cases:new") + f"?client={clinic.pk}"
    data.update(
        patient_mode="new",
        family_name="Synthetic-Intake",
        sex=female.pk,
        submitter_reference="ORD-SYNTH-07",
    )
    result = client.post(url, data)
    assert result.status_code == 302, (
        (result.context["form"].errors, result.context["formset"].errors)
        if result.context
        else result.content
    )
    case = Case.objects.get()
    assert case.patient.family_name == "Synthetic-Intake"
    for filters, matches in (
        ({"q": case.number}, True),
        ({"q": "ORD-SYNTH-07"}, True),
        ({"q": "Missing"}, False),
        (
            {
                "case_type": case.case_type_id,
                "priority": case.priority_id,
                "client": clinic.pk,
                "status": "accessioned",
            },
            True,
        ),
        ({"received_to": str(case.collected_on - timedelta(days=1))}, False),
        ({"received_to": "9999-12-31"}, True),
        ({"priority": "invalid"}, False),
    ):
        page = client.get(reverse("cases:list"), filters)
        assert page.status_code == 200
        assert (case.number.encode() in page.content) == matches
        assert b"Synthetic-Intake" not in page.content


@pytest.mark.confirmation
def test_private_labels_files_and_direct_access(
    client, accessioner, viewer_accessioner, billing, clinic, make_user, accession_args
):
    args = accession_args()
    args["parts"][0]["container_label"] = "Invented Label Identity"
    scan = b"Invented scanned requisition."
    case = accession_case(
        actor=accessioner, files=[inspect_bytes("Sensitive-name.txt", scan)], **args
    )
    part = Part.objects.get(case_id=case.pk)
    attachment = Attachment.objects.get()
    assert attachment.original_name == "requisition.txt"
    detail = reverse("cases:detail", args=[case.pk])
    reveal = reverse("cases:container-label", args=[case.pk, part.pk])
    file = reverse("attachments:download", args=[attachment.pk])
    for user in (make_user("portal", client=clinic), make_user("no-roles")):
        client.force_login(user)
        assert client.get(detail).status_code in (403, 404)
        assert client.get(file).status_code in (403, 404)
        assert client.post(reveal).status_code in (403, 404)
    client.force_login(billing)
    assert client.get(detail).status_code == 200
    assert b"Invented Label Identity" not in client.get(detail).content
    assert client.get(reverse("cases:new")).status_code == 403
    assert client.post(reveal).status_code == 403 and client.get(file).status_code == 404
    client.force_login(viewer_accessioner)
    assert b"Invented Label Identity" not in client.get(detail).content
    assert b"Invented Label Identity" in client.post(reveal).content
    assert (
        client.post(reverse("cases:container-label", args=[case.pk + 100, part.pk])).status_code
        == 404
    )
    response = client.get(file)
    assert response.content == scan and "no-store" in response["Cache-Control"]
    assert "Sensitive-name" not in response["Content-Disposition"]
    assert (
        AccessRecord.objects.filter(
            kind=AccessKind.FILE, object_type="attachments.attachment"
        ).count()
        == 1
    )
    assert (
        AccessRecord.objects.filter(kind=AccessKind.REVEALED, object_type="cases.part").count() == 1
    )
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    assert "/confirm-reveal/" in client.get(file).url
    assert "/confirm-reveal/" in client.post(reveal).url
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 1


def test_case_detail_records_the_patient_read_even_after_a_move(
    client, accessioner, accession_args, supervisor, female, monkeypatch
):
    case = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    original = views.access.note

    def move_then_note(request, kind, *, target, **kwargs):
        if kind == AccessKind.RECORD and target == case:
            move_case(actor=supervisor, case_id=case.pk, to_patient=other.pk, reason="New match.")
        return original(request, kind, target=target, **kwargs)

    client.force_login(accessioner)
    url = reverse("cases:detail", args=[case.pk])
    with monkeypatch.context() as patch:
        patch.setattr(views.access, "note", move_then_note)
        response = client.get(url)
    assert response.status_code == 200
    assert response.context["case"].patient_pk == case.patient_id
    records = AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    )
    assert records.get().patient_at_read_id == case.patient_id
    assert client.get(url).context["case"].patient_pk == other.pk
    assert list(records.order_by("pk").values_list("patient_at_read_id", flat=True)) == [
        case.patient_id,
        other.pk,
    ]


def test_case_file_added_later(client, accessioner, accession_args):
    case = accession_case(actor=accessioner, **accession_args())
    client.force_login(accessioner)
    path = reverse("cases:files", args=[case.pk])
    assert client.get(path).status_code == 200
    response = client.post(
        path, {"files": SimpleUploadedFile("synthetic.txt", b"Synthetic requisition")}
    )
    assert response.status_code == 302
    assert Attachment.objects.get().owner_id == str(case.pk)


def test_list_query_budget_with_more_than_one_page(
    client, accessioner, accession_args, django_assert_max_num_queries
):
    args = accession_args()
    for _ in range(26):
        accession_case(actor=accessioner, **args)
    client.force_login(accessioner)
    with django_assert_max_num_queries(55):
        result = client.get(reverse("cases:list"), {"per_page": 25})
    assert len(result.context["page_obj"]) == 25
    assert result.context["page_obj"].paginator.count == 26


def test_directory_lookups_follow_the_selected_organization(
    client, accessioner, billing, clinic, other_clinic, clinic_site, clinician
):
    client.force_login(accessioner)
    for kind, expected in (("case-sites", clinic_site.pk), ("case-clinicians", clinician.pk)):
        path = reverse("lookup", args=[kind])
        assert [
            row["value"] for row in client.get(path, {"client": clinic.pk}).json()["results"]
        ] == [str(expected)]
        for scope in (other_clinic.pk, "", "invalid"):
            assert not client.get(path, {"client": scope}).json()["results"]
    client.force_login(billing)
    assert client.get(path, {"client": clinic.pk}).status_code == 403


def test_finder_does_not_match_the_prefix_of_an_overlong_identifier(
    client, accessioner, patient, mrn, clinic, data
):
    value = "A" * 60
    add_identifier(actor=accessioner, patient_id=patient.pk, scheme=mrn.pk, value=value, issuer="")
    client.force_login(accessioner)
    response = client.post(
        reverse("cases:new") + f"?client={clinic.pk}",
        {**data, "find_patient": "1", "patient_lookup": value + "B"},
    )
    assert not response.context["form"].fields["patient"].choices
    assert not AccessRecord.objects.filter(kind=AccessKind.FOUND).exists()


def test_duplicate_patient_confirmation_is_bound_to_the_received_identifier(
    client, accessioner, patient, mrn, clinic, female, data
):
    add_identifier(
        actor=accessioner, patient_id=patient.pk, scheme=mrn.pk, value="SYN-23", issuer=""
    )
    client.force_login(accessioner)
    url = reverse("cases:new") + f"?client={clinic.pk}"
    data.update(
        patient_mode="new",
        family_name="Example-Other",
        sex=female.pk,
        identifier_scheme=mrn.pk,
        identifier_value="SYN-23",
    )
    notice = client.post(url, data)
    assert notice.status_code == 200 and patient.number.encode() in notice.content
    assert not Case.objects.exists()
    form = notice.context["form"]
    token = form["confirm_duplicates_offered"].value()
    assert (
        token
        and AccessRecord.objects.filter(kind=AccessKind.FOUND, object_id=str(patient.pk)).exists()
    )
    result = client.post(
        url, {**data, "confirm_duplicates_offered": token, "confirm_duplicates": "on"}
    )
    assert result.status_code == 302
    assert Case.objects.get().patient_id != patient.pk


def test_a_new_patient_is_accessioned_with_the_system_of_their_identifier(
    client, accessioner, mrn, clinic, female, data
):
    from external_systems.models import ExternalSystem

    client.force_login(accessioner)
    url = reverse("cases:new") + f"?client={clinic.pk}"
    assert "identifier_system" not in client.get(url).context["form"].fields
    system = ExternalSystem.objects.create(name="Orders", address="https://orders.example.org/")
    data.update(
        patient_mode="new", family_name="Example-Other", sex=female.pk, identifier_system=system.pk
    )
    refused = client.post(url, data)
    assert "identifier_scheme" in refused.context["form"].errors
    data.update(identifier_scheme=mrn.pk, identifier_value="SYN-24")
    ExternalSystem.objects.update(is_active=False)
    refused = client.post(url, data)
    assert refused.context["form"].errors["identifier_system"] == [
        "Choose an active external system."
    ]
    assert not Case.objects.exists()
    ExternalSystem.objects.update(is_active=True)
    assert client.post(url, data).status_code == 302
    assert Case.objects.get().patient.identifiers.get().system == system


def test_requisition_file_errors_and_retry_keys_do_not_reprint_original_names(
    client, accessioner, accession_args
):
    case = accession_case(actor=accessioner, **accession_args())
    client.force_login(accessioner)
    url = reverse("cases:files", args=[case.pk])
    original = "Invented-Patient-Filename.txt"
    first = client.post(url, {"files": SimpleUploadedFile(original, b"")})
    assert first.status_code == 200 and b"the file is empty" in first.content
    assert original.encode() not in first.content
    [key] = first.context["form"]["files"].value()
    wrong = client.post(
        url,
        {
            "files-previous": key,
            "files": SimpleUploadedFile("different.txt", b"Synthetic requisition"),
        },
    )
    assert wrong.status_code == 200 and b"Choose each file again" in wrong.content
    saved = client.post(
        url,
        {
            "files-previous": key,
            "files": SimpleUploadedFile(original, b"Synthetic requisition"),
        },
    )
    assert saved.status_code == 302
    assert Attachment.objects.get().original_name == "requisition.txt"


def test_full_two_letter_part_form_fits_the_request_parser(rf):
    from cases.forms import CaseForm, PartForm
    from cases.models import MAX_PARTS

    fields = {name: "" for name in CaseForm.base_fields}
    fields.update(
        {f"part-{i}-{name}": "1" for i in range(MAX_PARTS) for name in PartForm.base_fields}
    )
    fields["part-TOTAL_FORMS"] = str(MAX_PARTS)
    assert len(rf.post("/cases/new/", fields).POST) == len(fields)


def test_full_accession_with_gynecologic_history_fits_the_request_parser(rf, settings):
    from django.core.exceptions import TooManyFieldsSent

    from attachments.limits import max_files
    from cases.forms import PARTS_PREFIX, Parts
    from cytology.gynecology_forms import OTHER_HISTORY_PREFIX, OtherHistory
    from requisitions.forms import IntakeForm

    # Use the intake form, including requisition follow-up and the received-by control.
    # A multipart retry can also submit a key for each file previously selected.
    fields = {name: "" for name in IntakeForm.base_fields if name != "files"}
    fields.update(
        received_by="1",
        csrfmiddlewaretoken="x" * 64,
        find_patient="1",
    )
    fields["files-previous"] = [f"{i:064x}.txt" for i in range(max_files())]
    fields["files-omit"] = "yes"
    for formset in (Parts(prefix=PARTS_PREFIX), OtherHistory(prefix=OTHER_HISTORY_PREFIX)):
        management = formset.management_form
        fields.update({control.html_name: str(control.value()) for control in management})
        fields[management["TOTAL_FORMS"].html_name] = str(formset.max_num)
        # Include every row control, including any formset-added field such as a removal box.
        row_fields = formset.empty_form.fields
        fields.update(
            {
                f"{formset.add_prefix(index)}-{name}": "1"
                for index in range(formset.max_num)
                for name in row_fields
            }
        )

    url = reverse("cases:new")
    assert dict(rf.post(url, fields).POST) == {
        name: value if isinstance(value, list) else [value] for name, value in fields.items()
    }
    too_many = {"field": ["1"] * (settings.DATA_UPLOAD_MAX_NUMBER_FIELDS + 1)}
    with pytest.raises(TooManyFieldsSent):
        _ = rf.post(url, too_many).POST


@pytest.mark.parametrize("gap", [0, 1])
def test_part_letters_survive_blank_rows(client, accessioner, clinic, data, gap):
    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    fields = {
        key.removeprefix("part-0-"): data.pop(key)
        for key in list(data)
        if key.startswith("part-0-")
    }
    data["part-TOTAL_FORMS"] = "4"
    for i in range(4):
        data[f"part-{i}-containers"] = "1"
    for i in range(3):
        if i != gap:
            for name, value in fields.items():
                data[f"part-{i}-{name}"] = value
            data[f"part-{i}-site_text"] = f"Site {i}"
    both = client.post(url, {**data, "priority": ""})
    assert "priority" in both.context["form"].errors
    assert b"Complete this part before recording the next letter." in both.content
    assert both.context["formset"].forms[2]["site_text"].value() == "Site 2"
    result = client.post(url, data)
    assert result.status_code == 200
    assert "Complete this part" in str(result.context["formset"].forms[gap].errors["site_text"])
    assert result.context["formset"].forms[2]["site_text"].value() == "Site 2"
    assert not Case.objects.exists()
    for name, value in fields.items():
        data[f"part-{gap}-{name}"] = value
    data[f"part-{gap}-site_text"] = f"Site {gap}"
    assert client.post(url, data).status_code == 302
    assert list(
        Case.objects.get().parts.order_by("sequence").values_list("designator", "site_text")
    ) == [("A", "Site 0"), ("B", "Site 1"), ("C", "Site 2")]


@pytest.mark.parametrize("demo", [True, False])
def test_demonstration_mark_on_files_and_label(client, viewer_accessioner, accession_args, demo):
    case = accession_case(actor=viewer_accessioner, demonstration=demo, **accession_args())
    client.force_login(viewer_accessioner)
    files = client.get(reverse("cases:files", args=[case.pk]))
    label = client.post(
        reverse("cases:container-label", args=[case.pk, Part.objects.get(case_id=case.pk).pk])
    )
    for heading, expected in (
        (files.context["page_title"], case.number),
        (label.context["page_title"], f"{case.number}-A"),
    ):
        assert heading.endswith(expected + (" (demonstration)" if demo else ""))
    assert files.context["crumbs"][1][0] == label.context["number"] == str(case)


def test_case_page_actions_use_scoped_facts(
    client, accessioner, billing, accession_args, monkeypatch
):
    from cases import actions
    from cases.permissions import can_accession

    monkeypatch.setattr(actions, "_actions", {})
    actions.register_case_action(
        "cases:files",
        "Open specimen work",
        visible_to=lambda user, facts: can_accession(user) and facts.status == "accessioned",
    )
    case = accession_case(actor=accessioner, **accession_args())
    for user, allowed in ((accessioner, True), (billing, False)):
        client.force_login(user)
        page = client.get(reverse("cases:detail", args=[case.pk]))
        assert (b"Open specimen work" in page.content) == allowed


def test_sort_numbers_orders_the_numeric_sequence(client, accessioner, accession_args, nongyn):
    from cases.models import CaseNumberCounter

    args = accession_args()
    first = accession_case(actor=accessioner, **args)
    CaseNumberCounter.objects.update(last=999998)
    middle = accession_case(actor=accessioner, **args)
    last = accession_case(actor=accessioner, **args)
    other = accession_case(actor=accessioner, **{**args, "case_type": nongyn})
    assert [middle.sequence, last.sequence] == [999999, 1000000]
    client.force_login(accessioner)
    ordered = [other.number, first.number, middle.number, last.number]
    for sort, expected in (("number", ordered), ("-number", ordered[::-1])):
        response = client.get(reverse("cases:list"), {"sort": sort})
        assert [r["case_number"] for r in response.context["page_obj"]] == expected


@pytest.mark.urls("attachments.tests.withdraw_urls")
def test_attachment_breadcrumb_uses_the_projected_case_identifier(
    client, supervisor, accession_args
):
    receipt = accession_case(
        actor=supervisor,
        demonstration=True,
        files=[inspect_bytes("requisition.txt", b"Synthetic requisition")],
        **accession_args(),
    )
    attachment = Attachment.objects.get(owner_id=str(receipt.pk))
    client.force_login(supervisor)
    response = client.get(reverse("file-withdraw", args=[attachment.pk]))
    assert response.status_code == 200
    assert response.context["crumbs"][0] == (
        str(receipt),
        reverse("cases:detail", args=[receipt.pk]),
    )


def test_accession_offers_only_patient_identifier_schemes(client, accessioner, clinic, mrn):
    from clients.models import IdentifierScheme

    retired = IdentifierScheme.objects.create(
        kind="patient", code="OLD", name="Retired", is_active=False
    )
    provider = IdentifierScheme.objects.create(kind="clinician", code="STAFF", name="Provider")
    client.force_login(accessioner)
    response = client.get(reverse("cases:new"), {"client": clinic.pk})
    field = response.context["form"].fields["identifier_scheme"]
    assert field.queryset.model is IdentifierScheme
    offered = set(field.queryset.values_list("pk", flat=True))
    assert mrn.pk in offered and offered.isdisjoint({retired.pk, provider.pk})


def test_case_request_uses_protected_diagnostics_before_dispatch(rf):
    from django.views.debug import get_exception_reporter_filter

    for path in (reverse("cases:new"), reverse("cases:list"), "/cases/missing/"):
        request = rf.post(path, {"patient_lookup": "Synthetic-private-identifier"})
        report = get_exception_reporter_filter(request).get_post_parameters(request)
        assert report == {"(posted fields)": "1 withheld"}


@pytest.mark.parametrize(
    ("mode", "estimated"), [("existing", False), ("existing", True), ("new", False)]
)
def test_receipt_validates_specimens_independently_of_patient_birth(
    client, accessioner, viewer_accessioner, female, clinic, data, mode, estimated
):
    from datetime import date

    from core.models import AuditEvent
    from patients.services import create_patient

    client.force_login(accessioner)
    url = reverse("cases:new", query={"client": clinic.pk})
    band = "Under 2 years (estimated)" if estimated else "Under 2 years"
    collected = "2025-04-10"
    for birth, days in ((date(2025, 4, 20), None), (date(2025, 4, 10), 0)):
        details = dict(data, collected_on=collected, submission_id=str(uuid.uuid4()))
        if mode == "new":
            details.update(
                patient_mode="new",
                family_name="Synthetic Receipt",
                sex=female.pk,
                birth_date=birth.isoformat(),
            )
        else:
            patient = create_patient(
                actor=accessioner,
                sex=female,
                family_name="Synthetic Receipt",
                birth_date=birth,
                birth_date_estimated=estimated,
            )
            details.update(
                patient_lookup=patient.number, patient=f"{patient.pk}.{patient.revision}"
            )
        # A specimen error remains attributable to the same part for either patient.
        invalid = client.post(url, {**details, "part-0-removed_at": "2025-04-09T09:00"})
        assert invalid.status_code == 200
        assert not invalid.context["form"].errors
        assert set(invalid.context["formset"].forms[0].errors) == {"removed_at"}
        assert not Case.objects.filter(submission_id=details["submission_id"]).exists()
        received = client.post(url, {**details, "part-0-removed_at": collected + "T09:00"})
        assert received.status_code == 302
        case = Case.objects.get(submission_id=details["submission_id"])
        assert (case.age_value, case.age_unit) == (days, "days" if days is not None else "")
        assert case.age_estimated == estimated
        event = AuditEvent.objects.get(action="case.accessioned", object_id=str(case.pk))
        assert {k: v for k, v in event.after.items() if k.startswith("age")} == {"age_range": band}
        reveal = reverse("cases:collection-age", args=[case.pk])
        for reader in (accessioner, viewer_accessioner):
            client.force_login(reader)
            ordinary = client.get(received.url)
            assert ordinary.context["case"].age == band
            assert (reveal.encode() in ordinary.content) == (reader == viewer_accessioner)
            assert b"Clinical age unavailable" not in ordinary.content
        assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()
        client.force_login(accessioner)
