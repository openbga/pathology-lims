"""R01 acceptance through the public HTTP routes. All record and form values are synthetic."""

from collections import Counter
from dataclasses import dataclass
from datetime import date
from html import unescape

import pytest
from django.urls import URLResolver, get_resolver, resolve, reverse
from django.utils.formats import date_format

from clients.models import identifier_key
from core.models import AccessRecord, RevealConfirmationRule
from core.patient_information import fields_of
from patients import services
from patients.models import Patient, PatientCorrection, PatientIdentifier

from .conftest import PASSWORD
from .test_patient_data_carriers_are_detected import (
    assert_safe_response,
    carrier_issues,
    response_issues,
)
from .test_patient_interfaces_give_only_authorized_facts import project_receiver_inputs

pytestmark = pytest.mark.django_db

# Compare concrete paths AND names, including unnamed leaves, aliases and nested includes.
# Adding an endpoint is a deliberate extension to the HTTP acceptance inventory.
ROUTES = {
    "list": ("", "staff"),
    "find": ("find/", "staff"),
    "create": ("new/", "keeper"),
    "detail": ("<int:pk>/", "staff"),
    "edit": ("<int:pk>/correct/", "corrector"),
    "status": ("<int:pk>/status/", "keeper"),
    "reveal": ("<int:pk>/reveal/<slug:detail>/", "reveal"),
    "identifier-add": ("<int:pk>/identifiers/new/", "keeper"),
    "identifier-reveal": ("identifiers/<int:pk>/reveal/", "reveal"),
    "identifier-status": ("identifiers/<int:pk>/status/", "corrector"),
    "identifier-correct": ("identifiers/<int:pk>/correct/", "corrector"),
    "correction-reveal": ("corrections/<int:pk>/reveal/<slug:detail>/", "reveal"),
    # Possible duplicates (a holder's list),
    # the merge page (the Laboratory supervisor role) and the list of merges (numbers only).
    "duplicates": ("duplicates/", "viewer"),
    "merge": ("merge/", "supervisor"),
    "merges": ("merges/", "staff"),
}

DETAIL_FIELDS = {
    "name": ("family_name", "given_names"),
    "other-names": ("other_names",),
    "birth-date": ("birth_date",),
    "address": ("address_line1", "address_line2", "city", "region", "postal_code", "country"),
    "phone": ("phone",),
}
VALUE = "PX-ORCHID-QZYK"
TYPED_EQUIVALENT = "p x o r c h i d q z y k"
ISSUER = "Example issuing facility"
SECOND_NAME = "QuillianExample"
SECOND_ID = "PX-CLAY-ZVJW"


def sample_details(prefix, birthday):
    return {
        "family_name": prefix + "Briar",
        "given_names": prefix + "Finn",
        "other_names": prefix + "Willow",
        "birth_date": birthday,
        "address_line1": prefix + "Cobble Road",
        "address_line2": prefix + "Lilac Building",
        "city": prefix + "Mere",
        "region": prefix + "Haven",
        "postal_code": prefix + "Seven",
        "country": prefix + "Dale",
        "phone": prefix + "Phone-0157",
    }


OLD = sample_details("Earlier", date(1972, 11, 16))
CURRENT = sample_details("Latest", date(1984, 2, 23))


def spellings(values):
    result = set()
    for value in values:
        if isinstance(value, date):
            result.update((value.isoformat(), date_format(value, "DATE_FORMAT")))
        else:
            result.add(value)
    return result


def stored_markers():
    return spellings(
        [
            *OLD.values(),
            *CURRENT.values(),
            VALUE,
            identifier_key(VALUE),
            SECOND_NAME,
            SECOND_ID,
            identifier_key(SECOND_ID),
        ]
    )


def mounted_routes(nodes, prefix="", namespaces=(), in_patients=False):
    for node in nodes:
        path = prefix + str(node.pattern)
        if isinstance(node, URLResolver):
            scope = (*namespaces, node.namespace) if node.namespace else namespaces
            yield from mounted_routes(
                node.url_patterns, path, scope, in_patients or node.app_name == "patients"
            )
        elif (
            in_patients
            or path.startswith("patients/")
            or getattr(node.callback, "__module__", "").startswith("patients.")
        ):
            yield path, namespaces, node.name


def test_every_mounted_patient_route_has_a_method_contract():
    expected = Counter(
        ("patients/" + route, ("patients",), name) for name, (route, _) in ROUTES.items()
    )
    assert Counter(mounted_routes(get_resolver().url_patterns)) == expected


@dataclass
class Records:
    patient: Patient
    identifier: PatientIdentifier
    correction: PatientCorrection
    other: Patient

    def url(self, name, detail="name"):
        pattern, _ = ROUTES[name]
        args = []
        if "<int:pk>" in pattern:
            if name == "correction-reveal":
                target = self.correction
            elif name in ("identifier-status", "identifier-correct", "identifier-reveal"):
                target = self.identifier
            else:
                target = self.patient
            args.append(target.pk)
        if "<slug:detail>" in pattern:
            args.append(detail)
        url = reverse(f"patients:{name}", args=args)
        assert resolve(url).view_name == f"patients:{name}"
        return url


@pytest.fixture
def records(keeper, female, mrn):
    patient = services.create_patient(
        actor=keeper, sex=female, identifiers=[(mrn, ISSUER, VALUE)], **OLD
    )
    services.update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason="Ordinary demographic correction",
        **CURRENT,
    )
    other = services.create_patient(
        actor=keeper, sex=female, family_name=SECOND_NAME, identifiers=[(mrn, ISSUER, SECOND_ID)]
    )
    patient = Patient.objects.get(pk=patient.pk)
    identifier = patient.identifiers.get()
    correction = patient.corrections.get()
    for obj, values in ((patient, CURRENT), (correction, OLD)):
        assert set(values) == fields_of(type(obj))
        assert {key: getattr(obj, key) for key in values} == values
    assert fields_of(PatientIdentifier) == {"value", "value_key"}
    assert identifier.value == VALUE and identifier.value_key == identifier_key(TYPED_EQUIVALENT)
    return Records(patient, identifier, correction, Patient.objects.get(pk=other.pk))


def assert_reads(response, user, *expected):
    """Exact ledger for this response, including refused requests and unrecorded HEADs."""
    ref = response["X-Request-ID"]
    assert ref
    rows = AccessRecord.objects.filter(request_ref=ref).values_list(
        "account_id", "capacity", "kind", "object_type", "object_id"
    )
    assert Counter(rows) == Counter(
        (user.pk, "laboratory", kind, target._meta.label_lower, str(target.pk))
        for kind, target in expected
    )


def assert_unstored(response):
    assert "no-store" in response.headers.get("Cache-Control", "").lower()


def assert_nonholder_answer(response, user, status, *reads):
    assert response.status_code == status
    assert_unstored(response)
    markers = stored_markers() | {VALUE[-4:], SECOND_ID[-4:]}
    assert_safe_response(response, markers=markers)
    assert_reads(response, user, *reads)


@pytest.mark.parametrize("who", ["keeper_without_grant", "billing"])
@pytest.mark.parametrize("name", ROUTES)
@pytest.mark.parametrize("method", ["get", "head", "post"])
def test_nonholder_methods_and_invalid_forms(client, request, records, who, name, method):
    user = request.getfixturevalue(who)
    client.force_login(user)
    kind = ROUTES[name][1]
    url = records.url(name)
    data = {}
    if method == "post":
        data = {
            "create": {"family_name": "TypedUnstored", "sex": ""},
            "edit": {"family_name": "TypedUnstored", "reason": "Reviewed"},
            "status": {"expected_revision": records.patient.revision, "reason": ""},
            "find": {"search": "identifier", "find-text": ""},
            "identifier-add": {"value": "TypedWithoutScheme"},
            "identifier-correct": {"reason": "Reviewed"},
        }.get(name, {})
    with project_receiver_inputs(stored_markers()) as (violations, _):
        response = getattr(client, method)(url, data)
    if kind == "reveal" and method != "post":
        status = 405
    elif name == "duplicates" and method == "post":
        status = 405
    elif kind in ("reveal", "corrector", "viewer", "supervisor") or (
        kind == "keeper" and who == "billing"
    ):
        status = 403
    elif (
        name in ("list", "detail", "merges") and method == "post" and (response.status_code == 405)
    ):
        status = 405  # A read-only endpoint may explicitly disallow POST.
    else:
        status = 200
    reads = (
        [("record", records.patient)]
        if (name == "detail" and method != "head" and status == 200)
        else []
    )
    assert_nonholder_answer(response, user, status, *reads)
    assert not violations, "; ".join(sorted(violations))
    if status == 200 and method == "post" and kind == "keeper":
        assert response.context["form"].errors, name


@pytest.mark.parametrize("who", ["keeper_without_grant", "billing"])
def test_nonholder_find_and_single_detail_variants(client, request, records, who):
    user = request.getfixturevalue(who)
    client.force_login(user)
    for name in ("reveal", "correction-reveal"):
        for detail in DETAIL_FIELDS:
            assert_nonholder_answer(client.post(records.url(name, detail)), user, 403)
    find = records.url("find")
    for text, match, found in (
        (records.patient.number, True, False),
        (TYPED_EQUIVALENT, True, True),
        ("UnmatchedExternalReference", False, False),
    ):
        response = client.post(find, {"search": "identifier", "find-text": text})
        reads = [("found", records.patient)] if found else []
        assert_nonholder_answer(response, user, 200, *reads)
        assert (records.patient.number in response.content.decode()) == match
    response = client.post(find, {"search": "name", "name-family_name": "Lat"})
    assert_nonholder_answer(response, user, 403)


@pytest.mark.parametrize("who", ["keeper_without_grant", "billing"])
def test_duplicate_notices_name_the_holder_and_record_the_read(
    client, request, records, female, mrn, who
):
    user = request.getfixturevalue(who)
    client.force_login(user)
    for url, data in [
        (
            records.url("create"),
            {
                "sex": female.pk,
                "family_name": "TypedUnstored",
                "identifier_scheme": mrn.pk,
                "identifier_value": TYPED_EQUIVALENT,
            },
        ),
        (
            reverse("patients:identifier-add", args=[records.other.pk]),
            {"scheme": mrn.pk, "value": TYPED_EQUIVALENT},
        ),
    ]:
        response = client.post(url, data)
        if who == "billing":
            assert_nonholder_answer(response, user, 403)
        else:
            assert_nonholder_answer(response, user, 200, ("found", records.patient))
            assert records.patient.number in response.content.decode()
            assert "confirm_duplicates_offered" in response.content.decode()
    assert Patient.objects.count() == 2
    assert PatientIdentifier.objects.count() == 2


def test_keeper_nonholder_successful_writes(client, keeper_without_grant, records, female, mrn):
    user = keeper_without_grant
    client.force_login(user)
    response = client.post(
        records.url("create"), {"family_name": "SubmittedExample", "sex": female.pk}
    )
    assert_nonholder_answer(response, user, 302)
    created = Patient.objects.get(family_name="SubmittedExample")
    detail = reverse("patients:detail", args=[created.pk])
    assert response["Location"] == detail
    response = client.post(
        reverse("patients:identifier-add", args=[created.pk]),
        {"scheme": mrn.pk, "value": "SubmittedReference"},
    )
    assert_nonholder_answer(response, user, 302)
    assert response["Location"] == detail
    assert created.identifiers.filter(value="SubmittedReference").exists()
    for active in (False, True):
        created.refresh_from_db()
        response = client.post(
            reverse("patients:status", args=[created.pk]),
            {"expected_revision": created.revision, "reason": "Status reviewed"},
        )
        assert_nonholder_answer(response, user, 302)
        created.refresh_from_db()
        assert created.is_active is active and response["Location"] == detail


def test_reactivation_notice_without_a_grant(
    client, keeper, keeper_without_grant, female, mrn, records
):
    # While this patient was inactive, another patient was registered with the same identifier.
    services.set_patient_status(
        actor=keeper,
        patient_id=records.patient.pk,
        expected_revision=records.patient.revision,
        is_active=False,
        reason="Record inactive",
    )
    latest = services.create_patient(
        actor=keeper,
        sex=female,
        family_name="SubsequentExample",
        identifiers=[(mrn, ISSUER, TYPED_EQUIVALENT)],
    )
    latest = Patient.objects.get(pk=latest.pk)
    records.patient.refresh_from_db()
    client.force_login(keeper_without_grant)
    response = client.post(
        records.url("status"), {"expected_revision": records.patient.revision, "reason": "Reopen"}
    )
    assert_nonholder_answer(response, keeper_without_grant, 200, ("found", latest))
    assert_safe_response(response, markers=(latest.family_name, TYPED_EQUIVALENT))
    assert latest.number in response.content.decode()
    records.patient.refresh_from_db()
    assert not records.patient.is_active


def _body(response):
    return unescape(response.content.decode())


@pytest.mark.confirmation
def test_holder_confirmation_scopes_current_and_earlier_reveals(client, keeper, records):
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    login = client.post(reverse("account_login"), {"login": keeper.username, "password": PASSWORD})
    assert login.status_code == 302
    find = records.url("find")
    name_query = {"search": "name", "name-family_name": "Lat"}
    back = records.url("detail")
    confirm = reverse("account-confirm-reveal")
    for method, url, data in [
        ("post", records.url("reveal"), {}),
        ("post", records.url("identifier-reveal"), {}),
        ("post", records.url("correction-reveal"), {}),
        ("get", records.url("edit"), {}),
        ("post", find, name_query),
    ]:
        asked = getattr(client, method)(url, data)
        assert asked.status_code == 302 and asked["Location"].split("?")[0] == confirm
        assert_unstored(asked)
        assert_safe_response(asked, markers=stored_markers())
        assert_reads(asked, keeper)

    agreed = client.post(confirm, {"next": back, "confirm_password": PASSWORD})
    assert agreed.status_code == 302 and agreed["Location"] == back
    assert_reads(agreed, keeper)
    for name, target, source in [
        ("reveal", records.patient, CURRENT),
        ("correction-reveal", records.correction, OLD),
        ("identifier-reveal", records.identifier, {"value": VALUE}),
    ]:
        groups = {"value": ("value",)} if name == "identifier-reveal" else DETAIL_FIELDS
        for detail, fields in groups.items():
            permitted = spellings(source[field] for field in fields)
            for headers in ({}, {"HX-Request": "true"}):
                shown = client.post(records.url(name, detail), headers=headers)
                assert shown.status_code == 200
                assert_unstored(shown)
                assert_reads(shown, keeper, ("revealed", target))
                assert not response_issues(shown, markers=stored_markers() - permitted)
                body = _body(shown)
                for field in fields:
                    assert any(text in body for text in spellings([source[field]])), (name, field)
                assert not carrier_issues(dict(shown.headers), markers=stored_markers())

    shown = client.post(find, name_query)
    assert shown.status_code == 200
    assert_unstored(shown)
    assert_reads(shown, keeper, ("revealed", records.patient))
    name_fields = ("family_name", "given_names", "other_names", "birth_date")
    permitted = spellings(CURRENT[field] for field in name_fields)
    assert not response_issues(shown, markers=stored_markers() - permitted)
    for field in name_fields:
        assert any(text in _body(shown) for text in spellings([CURRENT[field]]))
    assert not carrier_issues(dict(shown.headers), markers=stored_markers())

    # A correction form may legitimately carry this patient's saved model and its current values.
    shown = client.get(records.url("edit"))
    assert shown.status_code == 200
    assert_unstored(shown)
    assert_reads(shown, keeper, ("revealed", records.patient))
    body = _body(shown)
    assert not any(marker in body for marker in stored_markers() - spellings(CURRENT.values()))
    for value in CURRENT.values():
        assert any(text in body for text in spellings([value]))
    assert not carrier_issues(dict(shown.headers), markers=stored_markers())


@pytest.mark.parametrize("who", ["keeper_without_grant", "billing"])
def test_missing_number_reads_and_form_refusals(client, request, records, who):
    user = request.getfixturevalue(who)
    client.force_login(user)
    missing = max(records.patient.pk, records.other.pk) + 1
    for name in ("detail", "status", "edit", "identifier-add"):
        response = client.get(reverse("patients:" + name, args=[missing]))
        permitted = name == "detail" or (who == "keeper_without_grant" and name != "edit")
        assert_nonholder_answer(response, user, 404 if permitted else 403)


def test_holder_masked_identifier_forms_and_duplicate_corrections(client, keeper, records):
    client.force_login(keeper)
    for name in ("identifier-status", "identifier-correct"):
        for method in ("get", "post"):
            response = getattr(client, method)(records.url(name), {})
            assert response.status_code == 200
            assert_unstored(response)
            assert_safe_response(response, markers=stored_markers())
            assert_reads(response, keeper, ("record", records.identifier))
            assert records.identifier.masked in _body(response)
            if method == "post":
                assert response.context["form"].errors

    # The old identifier remains active while a duplicate replacement awaits confirmation.
    typed = "p x c l a y z v j w"
    assert identifier_key(typed) == identifier_key(SECOND_ID)
    response = client.post(
        records.url("identifier-correct"),
        {
            "value": typed,
            "issuer": ISSUER,
            "expected_revision": records.identifier.revision,
            "reason": "Reviewed the issuing record",
        },
    )
    assert response.status_code == 200
    assert_unstored(response)
    assert_safe_response(response, markers=stored_markers())
    assert_reads(response, keeper, ("record", records.identifier), ("found", records.other))
    assert records.other.number in _body(response)
    assert "confirm_duplicates_offered" in _body(response)
    records.identifier.refresh_from_db()
    assert records.identifier.value == VALUE and records.identifier.is_active


def test_holder_duplicate_identifier_reactivation(client, keeper, records, female, mrn):
    services.set_identifier_status(
        actor=keeper,
        identifier_id=records.identifier.pk,
        expected_revision=records.identifier.revision,
        is_active=False,
        reason="Retired identifier",
    )
    latest = services.create_patient(
        actor=keeper,
        sex=female,
        family_name="FollowupExample",
        identifiers=[(mrn, ISSUER, TYPED_EQUIVALENT)],
    )
    latest = Patient.objects.get(pk=latest.pk)
    records.identifier.refresh_from_db()
    client.force_login(keeper)
    response = client.post(
        records.url("identifier-status"),
        {"expected_revision": records.identifier.revision, "reason": "Review reactivation"},
    )
    assert response.status_code == 200
    assert_unstored(response)
    assert_safe_response(
        response, markers=stored_markers() | {latest.family_name, TYPED_EQUIVALENT}
    )
    assert_reads(response, keeper, ("record", records.identifier), ("found", latest))
    assert latest.number in _body(response) and "confirm_duplicates_offered" in _body(response)
    records.identifier.refresh_from_db()
    assert not records.identifier.is_active
