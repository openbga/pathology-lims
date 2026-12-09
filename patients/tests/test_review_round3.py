"""Review round 3 of Patients and their identifiers (.local fix-verification report, "Round 2 at
f64eeb9"): V7 to V10 and the three R01 instances that report named, each at its cause, with the
cases next to it. The age rule and the accession contracts are in test_round3_age_and_accession.py;
R01 and R05 as a whole are walked in test_patients_surface.py and the boundary gate
(test_patient_data_carriers_are_detected and the three test_patient_* files beside it)."""

import inspect

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.db.models import QuerySet
from django.urls import reverse
from django.utils.html import escape

from accounts.models import User
from clients.clinicians import update_scheme
from core.models import AuditEvent
from patients import history, services, views
from patients.history import patient_history
from patients.models import Patient, PatientCorrection, PatientIdentifier, PatientNumberCounter
from patients.selectors import IdentifierFacts, PatientFacts

from .support import FAMILY, IDENTIFIER, PHONE, record_patient

pytestmark = pytest.mark.django_db


def counts():
    return (
        Patient.objects.count(),
        PatientIdentifier.objects.count(),
        PatientCorrection.objects.count(),
        PatientNumberCounter.objects.count(),
        AuditEvent.objects.count(),
        list(Patient.objects.order_by("pk").values_list("revision", "is_active")),
        list(PatientIdentifier.objects.order_by("pk").values_list("revision", "is_active")),
    )


# --- V7: a change reports failure only when nothing was recorded --------------------------------


def unavailable(*args, **kwargs):
    raise RuntimeError("Projection unavailable for the test")


def change_calls(keeper, female, mrn):
    """Each change, on its own synthetic patient, and the projection its result is read with."""
    patient = record_patient(keeper, female, [(mrn, "Example", "DEMO-V7-0001")])
    identifier = patient.identifiers.get()
    return [
        (
            "_patient_facts",
            lambda: services.create_patient(actor=keeper, sex=female, family_name="Zzv7"),
        ),
        (
            "_patient_facts",
            lambda: services.update_patient(
                actor=keeper, patient_id=patient.pk, expected_revision=1, reason="V7", phone=""
            ),
        ),
        (
            "_patient_facts",
            lambda: services.set_patient_status(
                actor=keeper,
                patient_id=patient.pk,
                expected_revision=1,
                is_active=False,
                reason="V7",
            ),
        ),
        (
            "_identifier_facts",
            lambda: services.add_identifier(
                actor=keeper, patient_id=patient.pk, scheme=mrn, value="DEMO-V7-0002"
            ),
        ),
        (
            "_identifier_facts",
            lambda: services.set_identifier_status(
                actor=keeper,
                identifier_id=identifier.pk,
                expected_revision=1,
                is_active=False,
                reason="V7",
            ),
        ),
        (
            "_identifier_facts",
            lambda: services.correct_identifier(
                actor=keeper,
                identifier_id=identifier.pk,
                expected_revision=1,
                value="DEMO-V7-0003",
                issuer="Example",
                reason="V7",
            ),
        ),
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("index", range(6))
def test_a_change_whose_result_cannot_be_read_records_nothing(
    keeper, female, mrn, monkeypatch, index
):
    assert connection.get_autocommit()
    projection, call = change_calls(keeper, female, mrn)[index]
    before = counts()
    monkeypatch.setattr(services, projection, unavailable)
    with pytest.raises(RuntimeError, match="Projection unavailable"):
        call()
    assert counts() == before


# --- V8: a notice names the identifier its save changes -----------------------------------------


def notice(call):
    with pytest.raises(services.DuplicateIdentifier) as raised:
        call()
    return raised.value.confirmation


def test_correction_notices_for_two_identifiers_of_one_patient_differ(keeper, female, mrn):
    record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    patient = record_patient(
        keeper, female, [(mrn, "Example", "DEMO-OLD-A"), (mrn, "Example", "DEMO-OLD-B")]
    )
    first, second = patient.identifiers.order_by("pk")

    def correct(old, **confirm):
        return services.correct_identifier(
            actor=keeper,
            identifier_id=old.pk,
            expected_revision=old.revision,
            issuer="Example",
            value=IDENTIFIER,
            reason="Correct entry",
            **confirm,
        )

    tokens = [notice(lambda old=old: correct(old)) for old in (first, second)]
    signed = [services.read_confirmation(token) for token in tokens]
    assert signed[0] != signed[1]
    assert signed[0]["subject"] == [first.pk, 1] and signed[1]["subject"] == [second.pk, 1]
    # The notice of one does not confirm the other.
    with pytest.raises(services.DuplicateIdentifier):
        correct(second, confirm_duplicates=True, confirmation=tokens[0])
    assert isinstance(
        correct(second, confirm_duplicates=True, confirmation=tokens[1]), IdentifierFacts
    )


def test_reactivation_notices_for_two_identifiers_of_one_patient_differ(keeper, female, mrn):
    record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)], family_name="Zzholder")
    patient = record_patient(
        keeper,
        female,
        [(mrn, "Issuer A", "DEMO-REACT-1"), (mrn, "Issuer B", "DEMO-REACT-2")],
    )
    first, second = patient.identifiers.order_by("pk")
    for old, value in ((first, IDENTIFIER), (second, IDENTIFIER)):
        # Both rows become the held identifier under different issuers, then inactive.
        replacement = services.correct_identifier(
            actor=keeper,
            identifier_id=old.pk,
            expected_revision=1,
            value=value,
            issuer=old.issuer,
            reason="Setup",
            **_confirming(keeper, old, value),
        )
        services.set_identifier_status(
            actor=keeper,
            identifier_id=replacement.pk,
            expected_revision=1,
            is_active=False,
            reason="Setup",
        )
    inactive = list(patient.identifiers.filter(value=IDENTIFIER).order_by("pk"))

    def reactivate(row, **confirm):
        return services.set_identifier_status(
            actor=keeper,
            identifier_id=row.pk,
            expected_revision=row.revision,
            is_active=True,
            reason="Back",
            **confirm,
        )

    tokens = [notice(lambda row=row: reactivate(row)) for row in inactive]
    assert services.read_confirmation(tokens[0]) != services.read_confirmation(tokens[1])
    with pytest.raises(services.DuplicateIdentifier):
        reactivate(inactive[1], confirm_duplicates=True, confirmation=tokens[0])


def _confirming(actor, old, value):
    """The confirmation keywords a correction of `old` to `value` needs, if any."""
    try:
        services.correct_identifier(
            actor=actor,
            identifier_id=old.pk,
            expected_revision=old.revision,
            value=value,
            issuer=old.issuer,
            reason="Setup",
        )
    except services.DuplicateIdentifier as raised:
        return {"confirm_duplicates": True, "confirmation": raised.confirmation}
    raise AssertionError("expected a duplicate notice")


# --- V9: a form is offered only when it can be saved, and a refusal says why ---------------------


@pytest.fixture
def retire(supervisor):
    def retire(scheme):
        update_scheme(
            actor=supervisor,
            scheme_id=scheme.pk,
            expected_revision=scheme.revision,
            reason="Retired for the test",
            is_active=False,
        )

    return retire


def deactivate(keeper, patient):
    services.set_patient_status(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=Patient.objects.get(pk=patient.pk).revision,
        is_active=False,
        reason="Off",
    )


@pytest.mark.parametrize("unavailable", ["scheme-retired", "patient-inactive", "inactive"])
def test_correct_is_offered_only_when_a_correction_can_be_saved(
    client, keeper, female, mrn, retire, unavailable
):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    old = patient.identifiers.get()
    if unavailable == "scheme-retired":
        retire(mrn)
        message = services.SCHEME_RETIRED
    elif unavailable == "patient-inactive":
        deactivate(keeper, patient)
        message = services.PATIENT_INACTIVE
    else:
        services.add_identifier(
            actor=keeper, patient_id=patient.pk, scheme=mrn, value="DEMO-SECOND-ID"
        )
        services.set_identifier_status(
            actor=keeper, identifier_id=old.pk, expected_revision=1, is_active=False, reason="Off"
        )
        message = services.CORRECT_ACTIVE
    client.force_login(keeper)
    url = reverse("patients:identifier-correct", args=[old.pk])
    detail = client.get(reverse("patients:detail", args=[patient.pk]))
    page = client.get(url)
    assert url.encode() not in detail.content
    assert page.status_code == 200 and b'name="value"' not in page.content
    assert page.context["unavailable"] == message
    assert escape(message).encode() in page.content


def test_a_stale_correction_shows_its_warning_with_the_reason_it_cannot_be_saved(
    client, keeper, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    old = patient.identifiers.get()
    client.force_login(keeper)
    url = reverse("patients:identifier-correct", args=[old.pk])
    revision = client.get(url).context["form"].initial["expected_revision"]
    services.correct_identifier(
        actor=keeper,
        identifier_id=old.pk,
        expected_revision=revision,
        reason="First",
        value="DEMO-UPDATED",
        issuer="Example",
    )
    written = AuditEvent.objects.count()
    response = client.post(
        url,
        {"value": "DEMO-SECOND", "issuer": "Example", "reason": "Second", "expected_revision": 1},
    )
    assert response.status_code == 200 and AuditEvent.objects.count() == written
    assert escape(services.IDENTIFIER_CHANGED).encode() in response.content
    assert escape(services.CORRECT_ACTIVE).encode() in response.content
    assert b'name="value"' not in response.content


def test_no_identifier_is_offered_for_an_inactive_patient(client, keeper, female, mrn):
    patient = record_patient(keeper, female)
    deactivate(keeper, patient)
    client.force_login(keeper)
    page = client.get(reverse("patients:identifier-add", args=[patient.pk]))
    assert page.status_code == 200 and b'name="value"' not in page.content
    assert escape(services.PATIENT_INACTIVE).encode() in page.content


def test_an_add_refused_because_the_patient_was_deactivated_meanwhile_says_so(
    client, keeper, female, mrn
):
    patient = record_patient(keeper, female)
    client.force_login(keeper)
    url = reverse("patients:identifier-add", args=[patient.pk])
    assert b'name="value"' in client.get(url).content
    deactivate(keeper, patient)
    response = client.post(url, {"scheme": mrn.pk, "issuer": "", "value": "DEMO-LATE-1"})
    assert response.status_code == 200 and not patient.identifiers.exists()
    assert escape(services.PATIENT_INACTIVE).encode() in response.content
    assert b'name="value"' not in response.content


@pytest.mark.parametrize("unavailable", ["scheme-retired", "patient-inactive"])
def test_reactivation_is_not_offered_when_it_cannot_be_saved(
    client, keeper, female, mrn, retire, unavailable
):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    identifier = patient.identifiers.get()
    services.set_identifier_status(
        actor=keeper, identifier_id=identifier.pk, expected_revision=1, is_active=False, reason="X"
    )
    if unavailable == "scheme-retired":
        retire(mrn)
        message = services.SCHEME_RETIRED
    else:
        deactivate(keeper, patient)
        message = services.PATIENT_INACTIVE
    client.force_login(keeper)
    page = client.get(reverse("patients:identifier-status", args=[identifier.pk]))
    assert page.status_code == 200 and b'name="reason"' not in page.content
    assert escape(message).encode() in page.content


def test_the_last_identifier_of_a_nameless_patient_is_not_offered_for_deactivation(
    client, keeper, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)], family_name="")
    identifier = patient.identifiers.get()
    client.force_login(keeper)
    url = reverse("patients:identifier-status", args=[identifier.pk])
    page = client.get(url)
    assert b'name="reason"' not in page.content
    assert escape(services.LAST_IDENTIFIER).encode() in page.content
    services.add_identifier(actor=keeper, patient_id=patient.pk, scheme=mrn, value="DEMO-OTHER-2")
    assert b'name="reason"' in client.get(url).content


def test_an_available_change_still_offers_its_form(client, keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    identifier = patient.identifiers.get()
    client.force_login(keeper)
    for name, args in (
        ("patients:identifier-correct", [identifier.pk]),
        ("patients:identifier-status", [identifier.pk]),
        ("patients:identifier-add", [patient.pk]),
    ):
        page = client.get(reverse(name, args=args))
        assert page.context["unavailable"] == "", name
        assert b'name="reason"' in page.content or b'name="value"' in page.content, name


# --- V10: a replacement's history keeps its correction and its confirmation ----------------------


def test_a_confirmed_replacement_keeps_both_explanations(keeper, female, mrn):
    holder = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    other = record_patient(keeper, female, [(mrn, "Example", "DEMO-EARLIER")])
    old = other.identifiers.get()
    details = dict(
        actor=keeper,
        identifier_id=old.pk,
        expected_revision=old.revision,
        issuer="Example",
        value=IDENTIFIER,
        reason="Correct transcription",
    )
    token = notice(lambda: services.correct_identifier(**details))
    services.correct_identifier(**details, confirm_duplicates=True, confirmation=token)
    entries = patient_history(keeper, other.pk)
    added = [e for e in entries if e["title"].startswith("Identifier added")][-1]
    assert "correction of an earlier identifier" in added["detail"]
    assert f"Confirmed as a different patient from {holder.number}" in added["detail"]
    replaced = [e for e in entries if e["title"].startswith("Identifier corrected")][-1]
    assert replaced["detail"] == "Replaced by the corrected identifier added with it."


def test_an_entry_with_one_explanation_keeps_it_alone(keeper, female, mrn):
    holder = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    other = record_patient(keeper, female)
    add = dict(actor=keeper, patient_id=other.pk, scheme=mrn, issuer="Example", value=IDENTIFIER)
    token = notice(lambda: services.add_identifier(**add))
    services.add_identifier(**add, confirm_duplicates=True, confirmation=token)
    entries = patient_history(keeper, other.pk)
    assert entries[-1]["detail"] == (
        f"Confirmed as a different patient from {holder.number}, who holds the same identifier."
    )
    assert entries[0]["detail"] is None  # recorded, nothing more to say


# --- R01: the list helper, the history's attribution and the historical formatter ---------------


def test_the_list_helper_is_given_no_patient_records(client, keeper, female, billing, monkeypatch):
    record_patient(keeper, female)
    original = views.list_response
    seen = []

    def inspect_arguments(request, **kwargs):
        seen.append(kwargs)
        return original(request, **kwargs)

    monkeypatch.setattr(views, "list_response", inspect_arguments)
    client.force_login(billing)
    response = client.get(reverse("patients:list"), {"sort": "number"})
    assert response.status_code == 200 and len(seen) == 1
    assert "queryset" not in seen[0] and not any(
        isinstance(value, QuerySet) for value in seen[0].values()
    )
    page = response.context["page_obj"]
    assert all(isinstance(row, PatientFacts) for row in page.object_list)
    assert page.paginator.object_list == [] and page.paginator.count == 1
    assert [row.number for row in page] == ["PT-000001"]


def test_the_list_keeps_its_sort_filters_and_pages(client, keeper, female, male):
    for number, sex in enumerate((female, male, female), start=1):
        record_patient(keeper, sex, family_name=f"Zzsort{number}")
    client.force_login(keeper)
    rows = client.get(reverse("patients:list"), {"sort": "-number"}).context["page_obj"]
    assert [row.number for row in rows] == ["PT-000003", "PT-000002", "PT-000001"]
    rows = client.get(reverse("patients:list"), {"sex": male.pk}).context["page_obj"]
    assert [row.number for row in rows] == ["PT-000002"]
    # Paging past 25 rows: test_views, the list's query budget test.
    refused = client.get(reverse("patients:list"), {"active": "maybe"}).context["page_obj"]
    assert list(refused) == []  # an invalid filter shows no rows, never all


def test_the_history_names_who_acted_without_their_account(keeper, female, billing):
    patient = record_patient(keeper, female)
    entries = patient_history(billing, patient.pk)
    assert entries and not any(isinstance(entry["actor"], User) for entry in entries)
    assert {str(entry["actor"]) for entry in entries} == {keeper.get_full_name() or "keeper"}


def test_the_history_offers_reveals_only_to_a_reader_who_may_see(keeper, female, billing):
    patient = record_patient(keeper, female)
    services.update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, reason="Fix", phone=""
    )
    assert any(entry["reveals"] for entry in patient_history(keeper, patient.pk))
    assert not any(entry["reveals"] for entry in patient_history(billing, patient.pk))
    assert "viewer" not in inspect.signature(patient_history).parameters


def test_the_historical_formatter_is_private_and_its_read_checks_the_reader(
    keeper, female, billing, keeper_without_grant
):
    assert not hasattr(history, "earlier_lines")
    patient = record_patient(keeper, female)
    services.update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, reason="Fix", phone=""
    )
    correction = PatientCorrection.objects.get(patient=patient)
    for reader in (billing, keeper_without_grant):
        with pytest.raises(PermissionDenied):
            history._earlier_detail(reader, correction.pk, "phone")
    earlier = history._earlier_detail(keeper, correction.pk, "phone")
    assert (earlier.correction, earlier.patient, earlier.lines) == (
        correction.pk,
        patient.pk,
        (PHONE,),
    )
    assert PHONE not in repr(earlier) and FAMILY not in repr(earlier)
    assert history._earlier_detail(keeper, correction.pk, "name") is None  # not changed by it
    assert history._earlier_detail(keeper, correction.pk + 1000, "phone") is None
    assert history._earlier_detail(keeper, correction.pk, "nothing") is None


def test_a_refused_correction_shows_no_earlier_detail(client, keeper, female, billing):
    patient = record_patient(keeper, female)
    services.update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, reason="Fix", phone=""
    )
    correction = PatientCorrection.objects.get(patient=patient)
    client.force_login(billing)
    url = reverse("patients:correction-reveal", args=[correction.pk, "phone"])
    response = client.post(url)
    assert response.status_code == 403 and PHONE.encode() not in response.content
