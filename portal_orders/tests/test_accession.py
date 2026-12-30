"""Accessioning a case from a portal order: what the form starts from, the comparison it asks for,
one case for an order however many people try, and who then sees the link."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from access_review.tests.conftest import reader as reader
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.test_merges import entries
from accounts.confirmation import PASSWORD_FIELD
from cases.models import Case, Part
from cases.services import accession_receipt
from cases.tests.test_correction_services import cancel
from catalog.models import CaseType, Fixative, Priority, Procedure
from clients.models import IdentifierScheme
from clients.tests.conftest import PASSWORD
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from patients.models import Patient
from patients.services import create_patient
from portal_orders.models import OrderAccession
from requisitions.models import Deficiency, DeficiencyReason

from .conftest import BORN, FAMILY, GIVEN, IDENTIFIER, PATIENT_TEXT, REFERENCE

pytestmark = pytest.mark.django_db


def page(name, order):
    return reverse(f"portal_orders:{name}", args=[order.number])


@pytest.fixture
def catalog(db):
    return {
        "case_type": CaseType.objects.create(
            code="SURG", name="Surgical pathology", kind="surgical", prefix="S"
        ),
        "priority": Priority.objects.create(
            code="ROUTINE", name="Routine", position=10, is_default=True
        ),
        "procedure": Procedure.objects.create(code="PUNCH", name="Punch biopsy"),
        "fixative": Fixative.objects.create(code="NBF", name="Example fixative"),
    }


@pytest.fixture
def patient(viewer, sex):
    scheme = IdentifierScheme.objects.create(kind="patient", code="MRN", name="Record number")
    facts = create_patient(
        actor=viewer,
        family_name=FAMILY,
        given_names=GIVEN,
        birth_date=BORN,
        sex=sex,
        identifiers=[(scheme.pk, "", IDENTIFIER)],
    )
    return Patient.objects.get(pk=facts.pk)


@pytest.fixture
def accession(viewer, clinic, catalog, patient):
    """accession_receipt with an order's case, one part."""

    def make(order, actor=None, **changes):
        part = {
            "site_text": "Skin of left forearm, shave",
            "procedure": catalog["procedure"],
            "fixative": catalog["fixative"],
        }
        values = {
            "client": clinic,
            "case_type": catalog["case_type"],
            "priority": catalog["priority"],
            "patient": patient,
            "collected_on": order.collected_on,
            "received_via": "courier",
            "parts": [part],
            "portal_order": order.pk,
            **changes,
        }
        return accession_receipt(actor=actor or viewer, **values)[0]

    return make


@pytest.fixture
def posted(viewer, catalog):
    """What a browser posts from the accession page as drawn, with the choices staff add."""

    def build(response, **changes):
        form, formset = response.context["form"], response.context["formset"]
        data = {}
        for field in form:
            value = field.value()
            if field.name in {"files", "compared"} or value in (None, False):
                continue
            if hasattr(value, "strftime"):
                value = value.strftime(
                    "%Y-%m-%dT%H:%M" if field.name == "received_at" else "%Y-%m-%d"
                )
            data[field.html_name] = value
        data |= {"part-TOTAL_FORMS": len(formset.forms), "part-INITIAL_FORMS": 0}
        for row in formset:
            data |= {
                f.html_name: f.value() for f in row if f.value() is not None and f.name != "id"
            }
            data[row.add_prefix("procedure")] = catalog["procedure"].pk
            data[row.add_prefix("fixative")] = catalog["fixative"].pk
        data |= {"received_via": "courier"}
        return {key: value for key, value in (data | changes).items() if value is not None}

    return build


# --- The form -----------------------------------------------------------------------------------


def test_a_case_is_accessioned_from_the_order(client, submit, viewer, patient, posted, hale, north):
    order = submit()
    client.force_login(viewer)
    assert page("accession", order) in client.get(page("detail", order)).content.decode()
    drawn = client.get(page("accession", order))
    assert "no-store" in drawn["Cache-Control"]
    for text in (*PATIENT_TEXT, "Histologic examination", "Skin of scalp, punch"):
        assert text in drawn.content.decode()
    first = posted(drawn)
    assert first["patient_lookup"] == IDENTIFIER and first["part-TOTAL_FORMS"] == 2
    assert first["part-1-site_text"] == "Skin of scalp, punch"
    assert (first["part-0-laterality"], first["part-1-containers"]) == ("left", "2")

    found = client.post(page("accession", order), first | {"find_patient": "1"})
    assert [row.pk for row in found.context["compared_patients"]] == [patient.pk]
    for detail in ("name", "birth-date"):
        assert reverse("patients:reveal", args=[patient.pk, detail]) in found.content.decode()
    second = posted(found)
    unchecked = client.post(page("accession", order), second)
    assert unchecked.context["form"].errors["compared"] and not Case.objects.exists()

    saved = client.post(page("accession", order), second | {"compared": "on"})
    case = Case.objects.get()
    assert saved.url == reverse("cases:detail", args=[case.pk])
    link = OrderAccession.objects.get()
    assert (link.order, link.case, link.accessioned_by) == (order, case, viewer)
    assert (case.patient, case.site, case.ordering_clinician) == (patient, north, hale)
    assert case.submitter_reference == REFERENCE and case.requisition_codes == "EX-1, EX-2"
    assert case.clinical_history == "Changing pigmented lesion."
    assert (case.collected_on, case.collected_time) == (order.collected_on, order.collected_time)
    # Received when the specimens arrived, not when the practice ordered.
    assert timezone.now() - case.received_at < timedelta(minutes=5)
    parts = list(Part.objects.order_by("sequence").values_list("site_text", "containers"))
    assert parts == [("Skin of left forearm, shave", 1), ("Skin of scalp, punch", 2)]
    # Sent again, the form gives the same case.
    assert client.post(page("accession", order), second | {"compared": "on"}).url == saved.url
    assert Case.objects.count() == 1
    # Each page that showed the order's patient is a recorded reveal of the order.
    reveals = AccessRecord.objects.filter(
        account=viewer, kind="revealed", object_type="portal_orders.portalorder"
    )
    assert reveals.count() == 3


def test_a_new_patient_starts_from_the_order_after_a_search_finds_none(
    client, submit, viewer, posted
):
    order = submit()
    client.force_login(viewer)
    drawn = client.get(page("accession", order))
    none = client.post(page("accession", order), posted(drawn) | {"find_patient": "1"})
    assert none.context["found_none"] and not none.context["compared_patients"]
    data = posted(none, patient_mode="new", compared="on")
    assert (data["family_name"], data["birth_date"]) == (FAMILY, BORN.isoformat())
    assert client.post(page("accession", order), data).status_code == 302
    recorded = Patient.objects.get()
    assert (recorded.family_name, recorded.given_names, recorded.birth_date) == (
        FAMILY,
        GIVEN,
        BORN,
    )
    # The practice's own number is not an identifier until a person says under which scheme.
    assert not recorded.identifiers.exists()


@pytest.mark.parametrize("containers", ["2", ""])
def test_a_specimen_that_did_not_arrive_is_left_out_and_raised(
    client, submit, viewer, patient, posted, containers
):
    order = submit()
    reason = DeficiencyReason.objects.create(code="COUNT", name="Specimen missing")
    client.force_login(viewer)
    found = client.post(
        page("accession", order),
        posted(client.get(page("accession", order))) | {"find_patient": "1"},
    )
    data = posted(
        found,
        compared="on",
        deficiency_reason=f"{reason.pk}:{reason.revision}",
        deficiency_kind="administrative",
        deficiency_note="The second specimen was not in the bag.",
    )
    for name in ("site_text", "laterality", "procedure", "fixative"):
        data[f"part-1-{name}"] = ""
    data["part-1-containers"] = containers
    assert client.post(page("accession", order), data).status_code == 302
    case = Case.objects.get()
    assert case.parts.count() == 1 and Deficiency.objects.get().case == case
    order.refresh_from_db()
    assert len(order.specimens) == 2  # what the practice wrote stays


def test_a_site_or_clinician_that_can_no_longer_be_chosen_is_named(
    client, submit, viewer, posted, north, hale
):
    order = submit()
    client.force_login(viewer)
    address = page("accession", order)
    assert client.get(address).context["not_carried_over"] == []
    type(north).objects.filter(pk=north.pk).update(is_active=False)
    type(hale).objects.filter(pk=hale.pk).update(is_active=False)
    drawn = client.get(address)
    assert drawn.context["not_carried_over"] == [
        ("Site", order.site_name),
        ("Ordering clinician", order.clinician_name),
    ]
    for shown in (drawn, client.post(address, posted(drawn) | {"find_patient": "1"})):
        assert "Not filled in from the order" in shown.content.decode()


def test_each_patient_found_has_its_own_panel_and_working_reveals(
    client, submit, viewer, patient, posted, sex
):
    order = submit()
    scheme = IdentifierScheme.objects.create(kind="patient", code="ALT", name="Other number")
    second = create_patient(
        actor=viewer,
        family_name="Zzother",
        given_names="Example",
        birth_date=BORN,
        sex=sex,
        identifiers=[(scheme.pk, "", IDENTIFIER)],
    )
    client.force_login(viewer)
    address = page("accession", order)
    found = client.post(address, posted(client.get(address)) | {"find_patient": "1"})
    assert len(found.context["compared_patients"]) == 2
    assert "compared" not in found.context["form"].data
    content = found.content.decode()
    for number in (patient.number, second.number):
        assert content.count(f'id="patient-on-file-{number}"') == 1
    # Without scripts a reveal posts its own form, which needs its own token.
    reveals = [form for form in content.split("<form ")[1:] if "hx-post" in form.split(">")[0]]
    assert len(reveals) == 4
    assert all("csrfmiddlewaretoken" in form.split("</form>")[0] for form in reveals)


def test_a_deactivated_organization_is_said_before_the_form(client, submit, viewer, clinic):
    order = submit()
    type(clinic).objects.filter(pk=clinic.pk).update(is_active=False)
    client.force_login(viewer)
    answer = client.get(page("accession", order), follow=True)
    assert answer.redirect_chain[0][0] == page("detail", order)
    assert "is deactivated" in answer.content.decode()


def test_consultation_fields_posted_to_an_order_are_ignored(client, submit, viewer, posted):
    order = submit()
    client.force_login(viewer)
    data = posted(client.get(page("accession", order))) | {"outside-group-TOTAL_FORMS": "1"}
    assert client.post(page("accession", order), data).status_code == 200


# --- Who may, and one case for each order -------------------------------------------------------


def test_the_page_needs_the_role_and_the_capability(client, submit, make_user, orderer, viewer):
    order = submit()
    for user in (
        make_user("keeper", "client_services"),
        make_user("doctor", "pathologist"),
        orderer,
    ):
        client.force_login(user)
        for answer in (
            client.get(page("accession", order)),
            client.post(page("accession", order), {}),
        ):
            assert answer.status_code == 403 and FAMILY.encode() not in answer.content
        assert not AccessRecord.objects.filter(account=user, kind="revealed").exists()
    client.force_login(viewer)
    missing = reverse("portal_orders:accession", args=["RQ-999999"])
    assert client.get(missing).status_code == 404


def test_the_service_checks_the_capability_the_organization_and_the_kind(
    submit, accession, make_user, hospital, catalog
):
    order = submit()
    with pytest.raises(PermissionDenied):
        accession(order, actor=make_user("keeper", "client_services"))
    with pytest.raises(ValidationError, match="of this organization"):
        accession(order, client=hospital)
    with pytest.raises(ValidationError, match="of this organization"):
        accession(order, portal_order=order.pk + 1)
    other = CaseType.objects.create(
        code="NONGYN", name="Example cytology", kind="nongyn_cytology", prefix="N"
    )
    with pytest.raises(ValidationError) as caught:
        accession(order, case_type=other)
    assert "case_type" in caught.value.message_dict
    assert not Case.objects.exists() and not OrderAccession.objects.exists()


def test_a_second_person_is_told_of_the_case_and_a_cancelled_case_frees_the_order(
    client, submit, accession, viewer, make_user, patient, posted
):
    order = submit()
    client.force_login(viewer)
    opened = client.post(
        page("accession", order),
        posted(client.get(page("accession", order))) | {"find_patient": "1"},
    )
    case = accession(order)
    late = client.post(page("accession", order), posted(opened, compared="on"))
    assert late.status_code == 200 and case.number in str(late.context["form"].errors)
    assert late.context["form"]["clinical_history"].value() == "Changing pigmented lesion."
    again = client.get(page("accession", order), follow=True)
    assert again.redirect_chain[0][0] == page("detail", order)
    assert case.number.encode() in again.content
    assert page("accession", order) not in again.content.decode()

    cancel(viewer, Case.objects.get(pk=case.pk))
    freed = client.get(page("detail", order))
    assert b"Not accessioned" in freed.content
    second = accession(order)
    assert second.number != case.number
    assert case.number.encode() not in client.get(page("detail", order)).content
    assert OrderAccession.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_two_people_at_once_make_one_case(submit, accession):
    order = submit()

    def send(_):
        try:
            return accession(order, submission_id=uuid.uuid4())
        except ValidationError as exc:
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    refused = [item for item in results if isinstance(item, ValidationError)]
    assert len(refused) == 1 and Case.objects.get().number in refused[0].messages[0]
    assert OrderAccession.objects.count() == 1


def test_the_link_is_kept_and_the_database_allows_one_open_case(submit, accession, viewer):
    order, other = submit(), submit(submitter_reference="REF-78")
    case, second = accession(order), accession(other)
    link = OrderAccession.objects.get(order=order)
    plain = accession(order, portal_order=None)
    for change in (
        lambda: OrderAccession.objects.filter(pk=link.pk).update(case_id=plain.pk),
        lambda: OrderAccession.objects.filter(pk=link.pk).delete(),
        lambda: OrderAccession.objects.create(order=order, case_id=plain.pk, accessioned_by=viewer),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    assert set(OrderAccession.objects.values_list("case_id", flat=True)) == {case.pk, second.pk}


def test_the_history_names_no_patient(submit, accession, viewer):
    order = submit()
    case = accession(order)
    event = AuditEvent.objects.get(action="portal_order.accessioned")
    assert event.actor == viewer and event.object_id == str(order.pk)
    assert event.after == {"number": order.number, "case": case.pk, "case_number": case.number}


@pytest.mark.confirmation
def test_the_page_waits_for_confirm_it_is_you(client, submit, viewer):
    order = submit()
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    client.force_login(viewer)
    address, back = page("accession", order), page("detail", order)
    asked = client.get(address, HTTP_REFERER=back)
    assert asked.status_code == 302 and asked.url.startswith(reverse("account-confirm-reveal"))
    assert not AccessRecord.objects.filter(kind="revealed").exists()
    client.post(reverse("account-confirm-reveal"), {PASSWORD_FIELD: PASSWORD, "next": back})
    assert FAMILY.encode() in client.get(address).content


# --- What the link shows ------------------------------------------------------------------------


def test_the_requisition_is_on_file_for_the_case(
    client, submit, accession, viewer, make_user, renderer, lab, patient
):
    order = submit()
    case, plain = accession(order), accession(order, portal_order=None)
    client.force_login(viewer)
    without = client.get(reverse("cases:list"), {"files": "none"})
    assert [row["case_pk"] for row in without.context["page_obj"]] == [plain.pk]
    shown = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert page("requisition", order) in shown and "No requisition files attached" not in shown

    # Any staff who may open the case and see patient information, as with an attached scan.
    reader = make_user("reader", "pathologist")
    client.force_login(reader)
    detail = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert order.number in detail and page("requisition", order) not in detail
    assert page("detail", order) not in detail
    assert client.get(page("requisition", order)).status_code == 403
    reader.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    assert client.get(page("requisition", order))["Content-Type"] == "application/pdf"
    record = AccessRecord.objects.get(account=reader, kind="file")
    assert (record.object_id, record.patient_at_read_id) == (str(order.pk), patient.pk)
    unlinked = submit(submitter_reference="REF-79")
    assert client.get(page("requisition", unlinked)).status_code == 403


def test_the_practice_sees_which_order_became_a_case(client, submit, accession, orderer, viewer):
    order, waiting_order = submit(), submit(submitter_reference="REF-78")
    case = accession(order)
    client.force_login(orderer)
    listed = client.get(reverse("portal:orders")).context["page_obj"]
    assert {row.number: row.case_number for row in listed} == {
        order.number: case.number,
        waiting_order.number: None,
    }
    opened = client.get(reverse("portal:order", args=[order.number])).content.decode()
    assert reverse("portal:case", args=[case.pk]) in opened and case.number in opened
    pending = client.get(reverse("portal:order", args=[waiting_order.number]))
    assert b"Not accessioned" in pending.content
    cancel(viewer, Case.objects.get(pk=case.pk))
    after = client.get(reverse("portal:order", args=[order.number]))
    assert case.number.encode() not in after.content and b"Not accessioned" in after.content


def test_staff_filter_the_orders_still_to_accession(client, submit, accession, viewer):
    order, open_order = submit(), submit(submitter_reference="REF-78")
    accession(order)
    client.force_login(viewer)
    for choice, expected in (("none", open_order), ("some", order)):
        found = client.get(reverse("portal_orders:list"), {"case": choice})
        assert [row.number for row in found.context["page_obj"]] == [expected.number]


# --- Access review ------------------------------------------------------------------------------


def test_each_accession_is_in_its_own_patients_report_and_the_order_itself_in_none(
    client, reader, make_user, submit, accession, viewer, patient, sex
):
    supervisor = make_user("supervisor", "supervisor")
    order = submit()
    first = accession(order)
    cancel(supervisor, first)
    another = Patient.objects.get(
        pk=create_patient(
            actor=viewer,
            family_name="Zzother",
            given_names="Qqother",
            birth_date=BORN,
            sex=sex,
            identifiers=[],
        ).pk
    )
    second = accession(order, patient=another)
    client.force_login(viewer)
    assert client.get(page("detail", order)).status_code == 200

    made = {
        event.after["case"]: ("change", str(event.pk))
        for event in AuditEvent.objects.filter(action="portal_order.accessioned")
    }
    submitted = AuditEvent.objects.get(action="portal_order.submitted")
    opened = AccessRecord.objects.get(object_type="portal_orders.portalorder")
    listed = entries(reader)
    for key in (("change", str(submitted.pk)), ("read", str(opened.pk))):
        assert listed[key]["case_id"] is None and listed[key]["patient"] is None
    for case, owner, stranger in ((first, patient, another), (second, another, patient)):
        key = made[case.pk]
        report = entries(reader, patient=owner.pk)
        assert report[key]["case_number"] == case.number and report[key] == listed[key]
        assert key not in entries(reader, patient=stranger.pk)
    for text in PATIENT_TEXT:
        assert text not in str(listed)
