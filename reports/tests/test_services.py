"""Signing out a case (reports.services.sign_out): what a signature writes, each refusal with
nothing written, and payloads free of the patient. Rendering needs WeasyPrint's libraries (see
tests/test_pdf.py); CI requires them. Synthetic data only."""

import json

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import SignInEvent, SignInFactor
from accounts.roles import SIGN_OUT_CAPABILITY
from accounts.tests.test_confirm_identity import code_for, wrong_code
from cases import status
from cases.tests.conftest import PASSWORD
from core import signoffs
from core.models import AuditEvent, Lab, SignOff
from histology.checking import reject_slide, send_back
from patients.services import update_patient
from reports import rules, services
from reports.content import build, canonical, checksum, local_instant, seen_claim
from reports.models import Report, ReportFile, ReportVersion
from reports.seen import read as read_claim
from reports.selectors import preview_content
from reports.stage import SIGNED_OUT
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import (
    IDENTIFIER_VALUE,
    grant_sign_out,
    nothing_signed,
    part_ids,
    seen_by,
    sign,
    signed_in,
)
from signout.diagnosis import remove_diagnosis, save_diagnosis
from signout.models import Diagnosis
from signout.services import assign_case, take_case

pytestmark = pytest.mark.django_db

WRONG = "wrong-guess-729"


@pytest.fixture(autouse=True)
def renders(request):
    """Every signature renders its PDF: skip where WeasyPrint's libraries are missing, unless
    REQUIRE_WEASYPRINT=1 (tests/test_pdf.py)."""
    request.getfixturevalue("renderer")


def refused(call, message, error=ValidationError):
    with pytest.raises(error) as caught:
        call()
    words = " ".join(getattr(caught.value, "messages", [str(caught.value)]))
    assert message in words, words
    return caught.value


# --- A signature --------------------------------------------------------------------------------


def test_the_case_pathologist_signs_out_and_the_report_is_released(signer, drafted, identified):
    facts = sign(signer, drafted)
    version = ReportVersion.objects.with_content().get()
    report = Report.objects.get()
    assert report.case_id == drafted.pk and version.report_id == report.pk
    assert facts.number == version.number == f"{drafted.number}-R1"
    assert (version.sequence, version.kind) == (1, "original")
    assert version.content_sha256 == checksum(version.content)
    # The signer does not hold Can view patient information: told that checksums are recorded,
    # never their values nor the PDF's size.
    assert (facts.content_sha256, facts.pdf_sha256, facts.size) == (None, None, None)
    assert not facts.checksums_shown
    assert version.signed_by_id == signer.pk
    stored = ReportFile.objects.with_pdf().get(version=version)
    data = bytes(stored.pdf)
    assert data.startswith(b"%PDF-") and stored.size == len(data)
    assert len(stored.pdf_sha256) == 64
    # The sign-off: Signed out, of this version, by the signer, at the version's moment.
    sign_off = SignOff.objects.get()
    assert version.signoff_id == sign_off.pk and signoffs.intact(sign_off)
    assert (sign_off.meaning, sign_off.record_type, sign_off.record_id) == (
        "signed_out",
        "reports.reportversion",
        version.pk,
    )
    assert sign_off.signed_by_id == signer.pk and sign_off.signed_at == version.signed_at
    assert signoffs.signed(sign_off)["record"] == {
        "case": drafted.number,
        "version": version.number,
        "content_sha256": version.content_sha256,
        "pdf_sha256": stored.pdf_sha256,
    }
    # The case is Signed out, a closed stage.
    assert status.status_of(signer, drafted) == SIGNED_OUT
    assert SIGNED_OUT not in status.open_codes()


def test_the_content_holds_what_the_report_names(signer, drafted, identified, lab, clinician):
    sign(signer, drafted)
    content = json.loads(ReportVersion.objects.with_content().get().content)
    assert content["laboratory"] == {
        "name": "Example Pathology Laboratory",
        "address": ["1 Example Way", "Exampleton, Example Region EX1 2PL", "Exampleland"],
    }
    case = content["case"]
    assert case["number"] == drafted.number and case["demonstration"] is False
    assert case["collected_on"] == drafted.collected_on.isoformat()
    # Recorded in the laboratory's zone with its offset (review round 1, SO09).
    assert case["received_at"] == local_instant(drafted.received_at)
    assert case["clinical_history"] == "Lesion of the forearm, enlarging."
    patient = content["patient"]
    assert (patient["family_name"], patient["given_names"]) == ("Zzcasefamily", "Qqcasegiven")
    assert patient["identifier"] == {
        "scheme": "Medical record number",
        "issuer": "Example General Hospital",
        "value": IDENTIFIER_VALUE,
    }
    assert patient["sex"] == "Female" and patient["age"]["unit"] == "years"
    assert content["client"] == {"name": "Example Dermatology Clinic", "site": None}
    assert content["parts"] == [
        {
            "designator": "A",
            "site": "Skin, left forearm",
            "laterality": "",
            "gross": "Received in formalin, examined grossly only.",
        },
        {
            "designator": "B",
            "site": "Skin, right shoulder",
            "laterality": "",
            "gross": "Received in formalin, examined grossly only.",
        },
    ]
    assert content["diagnoses"] == [
        {
            "parts": ["A"],
            "diagnosis": "Compound melanocytic nevus.",
            "microscopic": "Nests of bland melanocytes.",
            "comment": "Margins clear.",
        },
        {"parts": ["B"], "diagnosis": "Seborrheic keratosis.", "microscopic": "", "comment": ""},
    ]
    signature = content["signature"]
    assert signature["signer"] == {"id": signer.pk, "name": signoffs.name_of(signer)}
    assert signature["meaning"] == "Signed out"


def test_a_diagnosis_of_several_parts_is_named_once_with_its_parts(signer, assigned):
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=part_ids(assigned), text="Benign.")
    sign(signer, assigned)
    content = json.loads(ReportVersion.objects.with_content().get().content)
    assert [entry["parts"] for entry in content["diagnoses"]] == [["A", "B"]]


def test_the_audit_event_and_the_sign_off_carry_no_patient_value(signer, drafted, identified):
    sign(signer, drafted)
    version = ReportVersion.objects.with_content().get()
    event = AuditEvent.objects.get(object_type="reports.reportversion")
    assert event.action == "report.signed_out" and event.actor_id == signer.pk
    assert event.object_id == str(version.pk)
    assert set(event.after) == {"case", "number", "sequence", "kind", "signoff", "signed_at"}
    assert event.after["number"] == version.number
    # No checksum or size: an audit history may be read without Can view patient information.
    stored = ReportFile.objects.get()
    for value in (version.content_sha256, stored.pdf_sha256):
        assert value not in json.dumps(event.after) and value not in json.dumps(event.before)
    sign_off = SignOff.objects.get()
    carried = json.dumps(event.after) + json.dumps(event.before) + sign_off.content
    content = json.loads(version.content)
    age = content["patient"]["age"]
    for value in ("Zzcasefamily", "Qqcasegiven", IDENTIFIER_VALUE, "Compound melanocytic"):
        assert value not in carried
    assert f'"value":{age["value"]}' not in carried and "Female" not in carried
    # Only the version's own checksum names its content, and the whole of it stays out.
    assert version.content not in carried


def test_the_version_signs_what_the_preview_showed(signer, drafted):
    seen = seen_by(signer, drafted)
    sign(signer, drafted, seen=seen)
    content = json.loads(ReportVersion.objects.with_content().get().content)
    assert seen_claim(content) == read_claim(seen).content
    assert checksum(canonical(content)) == ReportVersion.objects.get().content_sha256


def test_the_claim_is_keyed_and_not_the_checksum(signer, drafted, settings):
    seen = seen_by(signer, drafted)
    body = build(drafted.pk)
    claim = read_claim(seen)
    # The content's part is not the bare checksum of the content, and the bare one is not carried.
    assert claim.content != checksum(canonical(body)) and len(claim.content) == 64
    assert checksum(canonical(body)) not in seen
    # Keyed by the deployment's secret: without the key the same content gives another digest,
    # and the claim itself no longer reads as one the server issued.
    settings.SECRET_KEY = f"{settings.SECRET_KEY}-another"
    assert seen_claim(body) != claim.content
    assert read_claim(seen) is None


def test_a_signer_who_holds_the_capability_is_given_the_checksums(
    viewer_signer, supervisor, ready_case, lab
):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=viewer_signer.pk, seen=None)
    for pk in part_ids(ready_case):
        save_diagnosis(actor=viewer_signer, case_id=ready_case.pk, parts=[pk], text="Nevus.")
    facts = sign(viewer_signer, ready_case)
    version = ReportVersion.objects.get()
    assert facts.content_sha256 == version.content_sha256 and facts.checksums_shown
    assert facts.pdf_sha256 == ReportFile.objects.get().pdf_sha256


def test_a_demonstration_case_is_marked_in_the_content(
    signer, supervisor, accessioner, accession_args, demonstration_patient, punch, formalin, lab
):
    from histology.tests.helpers import accession_case
    from signout.tests.conftest import gross_all

    case = accession_case(
        actor=accessioner,
        **accession_args(
            patient=demonstration_patient,
            parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
        ),
    )
    gross_all(supervisor, case)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Benign.")
    sign(signer, case)
    content = json.loads(ReportVersion.objects.with_content().get().content)
    assert content["patient"]["demonstration"] is True


# --- Who signs ----------------------------------------------------------------------------------


def test_a_case_with_no_pathologist_is_refused(signer, ready_case, lab):
    refused(lambda: sign(signer, ready_case), rules.NOT_ASSIGNED)
    assert nothing_signed()


def test_a_colleagues_case_is_refused(signer, make_user, supervisor, ready_case, lab):
    colleague = grant_sign_out(make_user("colleague", "pathologist"))
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=colleague.pk, seen=None)
    save_diagnosis(actor=colleague, case_id=ready_case.pk, parts=part_ids(ready_case), text="B.")
    refused(lambda: sign(signer, ready_case), "assigned to colleague")
    assert nothing_signed()
    # The colleague signs it.
    sign(colleague, ready_case)
    assert ReportVersion.objects.get().signed_by_id == colleague.pk


def test_without_the_capability_the_pathologist_is_refused(signer, drafted):
    signer.user_permissions.clear()
    refused(lambda: sign(signer, drafted), rules.NO_CAPABILITY, PermissionDenied)
    assert nothing_signed()


def test_the_capability_through_a_role_group_counts(signer, drafted):
    signer.user_permissions.clear()
    group = Group.objects.get(name="pathologist")
    group.permissions.add(
        Permission.objects.get(codename=SIGN_OUT_CAPABILITY, content_type__app_label="accounts")
    )
    sign(signer, drafted)
    assert ReportVersion.objects.exists()


def test_without_the_pathologist_role_the_signer_is_refused(signer, drafted):
    seen = seen_by(signer, drafted)
    signer.groups.remove(Group.objects.get(name="pathologist"))
    refused(lambda: sign(signer, drafted, seen=seen), rules.NOT_ALLOWED, PermissionDenied)
    assert nothing_signed()


def test_the_administrator_role_is_not_the_pathologist_role(signer, drafted):
    signer.groups.set([Group.objects.get_or_create(name="admin")[0]])
    refused(lambda: sign(signer, drafted), rules.NOT_ALLOWED, PermissionDenied)
    # Nor does the preview let an administrator who is not a pathologist sign.
    assert rules.NOT_ALLOWED in preview_content(signer, drafted.pk).blockers
    assert nothing_signed()


def test_a_deactivated_signer_is_refused(signer, drafted):
    seen = seen_by(signer, drafted)
    signer.is_active = False
    signer.save()
    refused(lambda: sign(signer, drafted, seen=seen), rules.NOT_ALLOWED, PermissionDenied)
    assert nothing_signed()


def test_nobody_signs_for_another_account(signer, drafted, make_user):
    other = grant_sign_out(make_user("other-patho", "pathologist"))
    seen = seen_by(signer, drafted)
    refused(
        lambda: sign(signer, drafted, seen=seen, request_user=other),
        "nobody signs for another account",
        PermissionDenied,
    )
    # Nor is the other account's password the signer's.
    other.set_password(PASSWORD + "-other")
    other.save()
    refused(
        lambda: sign(signer, drafted, seen=seen, password=PASSWORD + "-other"),
        "Incorrect password",
    )
    assert nothing_signed()


def test_without_a_signed_in_request_nothing_is_signed(signer, drafted):
    seen = seen_by(signer, drafted)
    call = lambda: services.sign_out(  # noqa: E731
        actor=signer, case_id=drafted.pk, password="x", seen=seen
    )
    refused(call, "nobody signs for another account", PermissionDenied)
    assert nothing_signed()


def test_a_portal_account_is_refused(make_user, clinic, drafted):
    portal = make_user("portal-signer", client=clinic)
    with signed_in(portal):
        call = lambda: services.sign_out(  # noqa: E731
            actor=portal, case_id=drafted.pk, password="x", seen="0" * 64
        )
        refused(call, rules.NOT_ALLOWED, PermissionDenied)
    assert nothing_signed()


# --- When ---------------------------------------------------------------------------------------


def test_a_case_not_ready_for_review_is_refused(signer, supervisor, case, lab):
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Benign.")
    refused(lambda: sign(signer, case), "Accessioned")
    assert nothing_signed()


def test_a_case_with_a_slide_to_check_is_refused(slide_case, signer, histotechnologist):
    case, slide = slide_case
    seen = seen_by(signer, case)
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=True,
    )
    refused(lambda: sign(signer, case, seen=seen), "In histology")
    assert nothing_signed()


def test_a_case_sent_back_to_histology_is_refused(slide_case, signer):
    case, _slide = slide_case
    send_back(actor=signer, case_id=case.pk, reason="Recut, please.", seen_handoffs=0)
    refused(lambda: sign(signer, case), "In histology")
    assert nothing_signed()


def test_a_case_with_checked_slides_signs(slide_case, signer):
    case, _slide = slide_case
    sign(signer, case)
    assert ReportVersion.objects.get().number == f"{case.number}-R1"


def test_a_part_without_a_diagnosis_is_refused(signer, assigned):
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=part_ids(assigned)[:1], text="B.")
    refused(lambda: sign(signer, assigned), "Without one: part B")
    assert nothing_signed()


def test_a_removed_diagnosis_covers_nothing(signer, drafted):
    draft = Diagnosis.objects.order_by("pk").last()
    remove_diagnosis(
        actor=signer, case_id=drafted.pk, diagnosis_id=draft.pk, expected_revision=draft.revision
    )
    refused(lambda: sign(signer, drafted), "Without one: part B")
    assert nothing_signed()


def test_a_signed_case_is_not_signed_again(signer, drafted):
    first = sign(signer, drafted)
    refused(lambda: sign(signer, drafted, seen="0" * 64), f"its report is {first.number}")
    assert ReportVersion.objects.count() == 1 and SignOff.objects.count() == 1


def test_without_the_laboratory_profile_nothing_is_signed(signer, drafted, lab):
    seen = "0" * 64
    Lab.objects.all().delete()
    refused(lambda: sign(signer, drafted, seen=seen), "laboratory's profile is not recorded")
    assert nothing_signed()


# --- What was seen ------------------------------------------------------------------------------


@pytest.mark.parametrize("seen", ["0" * 64, "A" * 64, "abc", 7, None, b"0" * 64])
def test_a_checksum_other_than_the_content_is_refused(signer, drafted, seen):
    call = lambda: services.sign_out(  # noqa: E731
        actor=signer, case_id=drafted.pk, password=PASSWORD, seen=seen
    )
    with signed_in(signer):
        refused(call, "changed since you opened it")
    assert nothing_signed()


def test_a_draft_changed_after_the_page_was_drawn_is_refused(signer, drafted):
    seen = seen_by(signer, drafted)
    draft = Diagnosis.objects.order_by("pk").first()
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        parts=[part_ids(drafted)[0]],
        text="Dysplastic nevus.",
        diagnosis_id=draft.pk,
        expected_revision=draft.revision,
    )
    refused(lambda: sign(signer, drafted, seen=seen), "changed since you opened it")
    assert nothing_signed()
    # The page drawn again signs what it shows.
    sign(signer, drafted)
    content = json.loads(ReportVersion.objects.with_content().get().content)
    assert content["diagnoses"][0]["diagnosis"] == "Dysplastic nevus."


def test_a_patient_corrected_after_the_page_was_drawn_is_refused(signer, supervisor, drafted):
    seen = seen_by(signer, drafted)
    patient = drafted.patient
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        reason="Spelling.",
        family_name="Zzcorrected",
    )
    refused(lambda: sign(signer, drafted, seen=seen), "changed since you opened it")
    assert nothing_signed()


# --- The password and the code ------------------------------------------------------------------


@pytest.mark.parametrize("password", ["", None, 12345678])
def test_a_password_is_required(signer, drafted, password):
    refused(lambda: sign(signer, drafted, password=password), services.PASSWORD_REQUIRED)
    assert nothing_signed()


def test_a_wrong_password_is_refused_and_kept_in_the_sign_in_history(signer, drafted):
    error = refused(lambda: sign(signer, drafted, password=WRONG), "Incorrect password")
    assert "password" in error.message_dict
    assert nothing_signed()
    failure = SignInEvent.objects.get(user=signer)
    assert (failure.kind, failure.factor) == (
        SignInEvent.Kind.REAUTHENTICATION_FAILED,
        SignInFactor.PASSWORD,
    )


def test_a_signature_inside_another_transaction_is_refused(signer, drafted):
    seen = seen_by(signer, drafted)
    with pytest.raises(RuntimeError), transaction.atomic():
        sign(signer, drafted, seen=seen)
    assert nothing_signed()
    assert not SignInEvent.objects.exists()


def test_an_account_without_a_password_cannot_sign(signer, drafted):
    seen = seen_by(signer, drafted)
    signer.set_unusable_password()
    signer.save()
    refused(lambda: sign(signer, drafted, seen=seen), "has no password")
    assert nothing_signed()


@pytest.fixture
def app(signer):
    secret = generate_totp_secret()
    TOTP.activate(signer, secret)
    return secret


def test_with_an_authenticator_the_code_is_asked_too(signer, drafted, app):
    refused(lambda: sign(signer, drafted), services.CODE_REQUIRED)
    refused(lambda: sign(signer, drafted, otp=wrong_code(app)), "code")
    assert nothing_signed()
    assert SignInEvent.objects.filter(
        user=signer,
        factor=SignInFactor.SECOND_FACTOR,
        kind=SignInEvent.Kind.REAUTHENTICATION_FAILED,
    ).exists()
    sign(signer, drafted, otp=code_for(app))
    assert ReportVersion.objects.exists()


def test_a_right_code_with_a_wrong_password_is_refused(signer, drafted, app):
    refused(lambda: sign(signer, drafted, password=WRONG, otp=code_for(app)), "Incorrect")
    assert nothing_signed()


def test_a_render_failure_writes_nothing(signer, drafted, monkeypatch):
    from core.pdf import RenderError

    def fail(html, **kwargs):
        raise RenderError("A PDF font was not loaded: pdffont:example")

    monkeypatch.setattr("reports.render.render_document", fail)
    refused(lambda: sign(signer, drafted), "PDF could not be made")
    assert nothing_signed()


def test_a_failure_while_writing_writes_nothing(signer, drafted, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("the audit event could not be written")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError):
        sign(signer, drafted)
    assert nothing_signed()


@pytest.mark.parametrize("case_id", ["1", 1.0, True, None, -1, 2**63])
def test_a_case_id_that_is_not_one_is_refused(signer, drafted, case_id):
    with signed_in(signer):
        call = lambda: services.sign_out(  # noqa: E731
            actor=signer, case_id=case_id, password="x", seen="0" * 64
        )
        refused(call, "Choose a record from the list")
    assert nothing_signed()


def test_a_case_that_does_not_exist_is_refused(signer, drafted):
    seen = seen_by(signer, drafted)
    with signed_in(signer):
        call = lambda: services.sign_out(  # noqa: E731
            actor=signer, case_id=drafted.pk + 1000, password=PASSWORD, seen=seen
        )
        refused(call, "Choose a case you may open")
    assert nothing_signed()


# --- After the sign-out: the case is closed -----------------------------------------------------


def test_after_the_sign_out_the_open_case_services_refuse(
    signer, supervisor, drafted, pathologist_two
):
    sign(signer, drafted)
    current = drafted.assignments.get(replaced_by__isnull=True)
    refused(
        lambda: assign_case(
            actor=supervisor,
            case_id=drafted.pk,
            pathologist=pathologist_two.pk,
            seen=current.pk,
            reason="Leave.",
        ),
        "past review",
    )
    refused(
        lambda: take_case(actor=pathologist_two, case_id=drafted.pk, seen=current.pk, reason="X."),
        "past review",
    )
    draft = Diagnosis.objects.order_by("pk").first()
    refused(
        lambda: save_diagnosis(
            actor=signer, case_id=drafted.pk, parts=[part_ids(drafted)[0]], text="New."
        ),
        "past review",
    )
    refused(
        lambda: save_diagnosis(
            actor=signer,
            case_id=drafted.pk,
            parts=[part_ids(drafted)[0]],
            text="Changed.",
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        ),
        "past review",
    )
    refused(
        lambda: remove_diagnosis(
            actor=signer,
            case_id=drafted.pk,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
        ),
        "past review",
    )
    refused(
        lambda: send_back(actor=signer, case_id=drafted.pk, reason="Recut.", seen_handoffs=0),
        "This case is closed: it is Signed out",
    )
    assert drafted.assignments.count() == 1 and Diagnosis.objects.get(pk=draft.pk).revision == 1


def test_a_signed_case_leaves_the_lists(signer, supervisor, drafted):
    from cases.models import Case
    from signout.selectors import unassigned_cases, worklist_cases

    assert worklist_cases(signer, signer.pk).filter(pk=drafted.pk).exists()
    sign(signer, drafted)
    assert not worklist_cases(signer, signer.pk).exists()
    assert not worklist_cases(supervisor, signer.pk).exists()
    assert not unassigned_cases(supervisor).exists()
    opened = status.with_status(Case.objects.filter(pk=drafted.pk)).get().status
    assert opened == SIGNED_OUT and opened not in status.open_codes()
    assert status.label_of(SIGNED_OUT) == "Signed out"
    assert [stage.code for stage in status.STAGES][-1] == SIGNED_OUT
