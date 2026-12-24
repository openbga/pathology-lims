"""Changes to patients and their identifiers (patients.services): who may make them, what they
record, what they refuse. Synthetic data only."""

import json
import zlib
from datetime import date, datetime, timedelta

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from catalog.models import SexValue
from clients.models import IdentifierScheme
from core.models import AuditEvent
from core.patient_information import PATIENT_VALUE
from patients import services
from patients.ages import OLDEST_YEARS, lab_today, years_before
from patients.models import Patient, PatientIdentifier, PatientNumberCounter
from patients.services import (
    DuplicateIdentifier,
    add_identifier,
    create_patient,
    read_confirmation,
    set_identifier_status,
    set_patient_status,
    update_patient,
)

from .support import (
    BIRTH_DATE,
    FAMILY,
    GIVEN,
    IDENTIFIER,
    MARKED_TEXT,
    events,
    payload_text,
    record_patient,
    row_of,
)

pytestmark = pytest.mark.django_db

REASON = "Corrected for a test"
# A different way to write IDENTIFIER: the same matching key.
IDENTIFIER_VARIANTS = ("demo zz 778899", "Demo-ZZ-778899", " DEMOZZ778899 ")


@pytest.fixture(autouse=True)
def sexes(female, male, unknown):
    return {"F": female, "M": male, "U": unknown}


@pytest.fixture
def admin(make_user):
    return make_user("admin-user", "admin", grant=True)


def counts():
    return (Patient.objects.count(), PatientIdentifier.objects.count(), AuditEvent.objects.count())


def refuses(call, field=None, match=None, exception=ValidationError):
    """`call` raises `exception` and records nothing; for a ValidationError, `field` (a key of its
    message dict) or `match` (text in its messages) says why. Returns the exception."""
    before = counts()
    with pytest.raises(exception) as raised:
        call()
    assert counts() == before
    exc = raised.value
    if isinstance(exc, ValidationError):
        if field is not None:
            assert field in exc.message_dict, exc.message_dict
        if match is not None:
            assert match in " ".join(exc.messages), exc.messages
    return exc


def holder_of(actor, sex, scheme, value=IDENTIFIER, **details):
    return record_patient(actor, sex, [(scheme, "Example Hospital", value)], **details)


def confirmed_copy(actor, sex, scheme, value=IDENTIFIER, **details):
    """A second patient holding `value`, saved as a person does: refused, then confirmed."""
    identifiers = [(scheme, "Example Hospital", value)]
    with pytest.raises(DuplicateIdentifier) as notice:
        record_patient(actor, sex, identifiers, **details)
    return record_patient(
        actor,
        sex,
        identifiers,
        confirm_duplicates=True,
        confirmation=notice.value.confirmation,
        **details,
    )


def token_payload(token):
    """The signed payload of a confirmation token, decoded as it travels (base64, perhaps
    compressed), without checking its signature."""
    payload = token.split(":")[0]
    compressed = payload.startswith(".")
    raw = signing.b64_decode(payload.lstrip(".").encode())
    return zlib.decompress(raw) if compressed else raw


# --- create_patient: numbers -------------------------------------------------------------------


def test_numbers_are_issued_in_order_from_one(keeper, female):
    first = record_patient(keeper, female)
    second = record_patient(keeper, female, family_name="Zzother")
    assert (first.number, second.number) == ("PT-000001", "PT-000002")
    assert PatientNumberCounter.objects.get().last == 2
    assert first.revision == 1 and first.is_active and first.created_by == keeper


def test_a_refused_create_issues_no_number(keeper, female, mrn):
    first = record_patient(keeper, female)
    refuses(lambda: create_patient(actor=keeper, sex=female, reason=REASON), "family_name")
    refuses(
        lambda: record_patient(keeper, female, birth_date=lab_today() + timedelta(days=1)),
        "birth_date",
    )
    holder_of(keeper, female, mrn, family_name="Zzholder")
    after_holder = PatientNumberCounter.objects.get().last
    with pytest.raises(DuplicateIdentifier):
        record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    assert PatientNumberCounter.objects.get().last == after_holder
    last = record_patient(keeper, female, family_name="Zzlast")
    assert first.number == "PT-000001" and last.number == "PT-000003"
    numbers = sorted(Patient.objects.values_list("number", flat=True))
    assert numbers == ["PT-000001", "PT-000002", "PT-000003"]


def test_a_number_given_in_the_details_is_not_a_detail(keeper, female):
    refuses(
        lambda: record_patient(keeper, female, number="PT-000099"),
        exception=TypeError,
    )


# --- create_patient: who may ----------------------------------------------------------------


@pytest.mark.parametrize("role", ["supervisor", "client_services", "admin"])
def test_keepers_and_the_administrator_record_patients_without_the_permission(
    make_user, female, role
):
    actor = make_user(f"{role}-plain", role)
    patient = record_patient(actor, female)
    assert patient.created_by == actor


@pytest.mark.parametrize(
    "role", ["histotechnologist", "pathologist", "billing", "cytotechnologist"]
)
def test_other_staff_roles_cannot_record_patients_even_with_the_permission(make_user, female, role):
    actor = make_user(f"{role}-granted", role, grant=True)
    refuses(lambda: record_patient(actor, female), exception=PermissionDenied)


def test_a_portal_account_an_inactive_keeper_and_no_role_cannot_record(make_user, female, portal):
    inactive = make_user("gone", "client_services", is_active=False)
    nobody = make_user("nobody", grant=True)
    for actor in (portal, inactive, nobody, AnonymousUser()):
        refuses(lambda actor=actor: record_patient(actor, female), exception=PermissionDenied)


def test_a_keeper_whose_role_was_removed_while_the_change_waited_is_refused(
    keeper, female, make_user
):
    """The role is read from the database, not from the object the caller holds."""
    keeper.groups.clear()
    refuses(lambda: record_patient(keeper, female), exception=PermissionDenied)


# --- create_patient: the family name, the date of birth -------------------------------------


def test_the_family_name_is_optional_only_with_an_identifier(keeper, female, mrn):
    refuses(
        lambda: create_patient(actor=keeper, sex=female, reason=REASON),
        "family_name",
        services.NAME_OR_IDENTIFIER,
    )
    refuses(
        lambda: create_patient(actor=keeper, sex=female, given_names=GIVEN),
        "family_name",
        services.NAME_OR_IDENTIFIER,
    )
    patient = create_patient(
        actor=keeper, sex=female, identifiers=[(mrn, "Example Hospital", "DEMO-000233")]
    )
    row = row_of(patient)
    assert row.family_name == "" and row.identifiers.count() == 1


def test_a_blank_family_name_counts_as_none(keeper, female):
    refuses(
        lambda: create_patient(actor=keeper, sex=female, family_name="   "),
        "family_name",
        services.NAME_OR_IDENTIFIER,
    )


def test_a_date_of_birth_after_today_in_the_laboratory_zone_is_refused(keeper, female):
    today = lab_today()
    refuses(
        lambda: record_patient(keeper, female, birth_date=today + timedelta(days=1)),
        "birth_date",
        services.BIRTH_DATE_FUTURE,
    )
    assert record_patient(keeper, female, birth_date=today).birth_date == today


def test_a_date_of_birth_more_than_150_years_ago_is_refused(keeper, female):
    limit = years_before(lab_today(), OLDEST_YEARS)
    refuses(
        lambda: record_patient(keeper, female, birth_date=limit - timedelta(days=1)),
        "birth_date",
        services.BIRTH_DATE_TOO_OLD,
    )
    assert record_patient(keeper, female, birth_date=limit).birth_date == limit


def test_an_estimated_date_of_birth_needs_the_date(keeper, female):
    refuses(
        lambda: record_patient(keeper, female, birth_date=None, birth_date_estimated=True),
        "birth_date",
        services.ESTIMATE_NEEDS_DATE,
    )
    patient = record_patient(keeper, female, birth_date_estimated=True)
    assert patient.birth_date_estimated and patient.birth_date == BIRTH_DATE


def test_text_is_stripped_and_too_long_text_is_refused(keeper, female):
    patient = record_patient(keeper, female, family_name="  Zzspaced  ", city="\tZzcity ")
    assert (patient.family_name, patient.city) == ("Zzspaced", "Zzcity")
    refuses(lambda: record_patient(keeper, female, family_name="Z" * 81), "family_name")
    refuses(lambda: record_patient(keeper, female, phone="5" * 41), "phone")


# --- the typed boundary (every argument is typed on entry) ------------------------------------


@pytest.mark.parametrize("flag", ["yes", "true", 1, 0, None, [], "False"])
def test_a_flag_must_be_a_real_boolean(keeper, female, flag):
    refuses(lambda: record_patient(keeper, female, confirm_duplicates=flag), "confirm_duplicates")
    refuses(
        lambda: record_patient(keeper, female, birth_date_estimated=flag), "birth_date_estimated"
    )


def test_a_boolean_estimate_is_accepted_either_way(keeper, female):
    assert record_patient(keeper, female, birth_date_estimated=False).birth_date_estimated is False


@pytest.mark.parametrize("flag", ["yes", 1, 0, None])
def test_status_flags_must_be_real_booleans(keeper, female, flag):
    patient = record_patient(keeper, female)
    refuses(
        lambda: set_patient_status(
            actor=keeper, patient_id=patient.pk, expected_revision=1, is_active=flag, reason=REASON
        ),
        "is_active",
    )
    refuses(
        lambda: set_patient_status(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=1,
            is_active=False,
            reason=REASON,
            confirm_duplicates=flag,
        ),
        "confirm_duplicates",
    )
    refuses(
        lambda: add_identifier(
            actor=keeper,
            patient_id=patient.pk,
            scheme=1,
            value="DEMO-1",
            confirm_duplicates=flag,
        ),
        "confirm_duplicates",
    )


@pytest.mark.parametrize("bad", ["1", True, False, 0, -1, 1.0, None, "", [1]])
def test_the_sex_must_be_a_real_id_or_a_sex_value(keeper, female, bad):
    refuses(lambda: create_patient(actor=keeper, sex=bad, family_name="Zzfamily"), "sex")


def test_the_sex_is_required_and_may_be_an_instance_or_an_id(keeper, female, male):
    refuses(lambda: create_patient(actor=keeper, family_name="Zzfamily"), "sex")
    by_id = create_patient(actor=keeper, sex=female.pk, family_name="Zzfamily")
    by_instance = create_patient(actor=keeper, sex=male, family_name="Zzfamily")
    assert (by_id.sex, by_instance.sex) == (female.name, male.name)
    refuses(lambda: create_patient(actor=keeper, sex=999999, family_name="Zzfamily"), "sex")
    unsaved = SexValue(code="X", name="Unsaved")
    refuses(lambda: create_patient(actor=keeper, sex=unsaved, family_name="Zzfamily"), "sex")


@pytest.mark.parametrize("bad", ["1", True, 0, -1, 1.5, None, [1], "PT-000001"])
def test_patient_ids_and_revisions_must_be_real_integers(keeper, female, bad):
    patient = record_patient(keeper, female)
    refuses(
        lambda: update_patient(
            actor=keeper, patient_id=bad, expected_revision=1, reason=REASON, city="Zznew"
        ),
        "patient",
    )
    refuses(
        lambda: update_patient(
            actor=keeper, patient_id=patient.pk, expected_revision=bad, reason=REASON, city="Zzn"
        ),
        "expected_revision",
    )
    refuses(
        lambda: set_patient_status(
            actor=keeper, patient_id=bad, expected_revision=1, is_active=False, reason=REASON
        ),
        "patient",
    )
    refuses(
        lambda: set_patient_status(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=bad,
            is_active=False,
            reason=REASON,
        ),
        "expected_revision",
    )
    refuses(lambda: add_identifier(actor=keeper, patient_id=bad, scheme=1, value="X1"), "patient")
    refuses(
        lambda: set_identifier_status(
            actor=keeper, identifier_id=bad, expected_revision=1, is_active=False, reason=REASON
        ),
        "identifier",
    )


@pytest.mark.parametrize("bad", ["1", True, 0, None, 1.0])
def test_scheme_ids_must_be_real_integers_or_schemes(keeper, female, mrn, bad):
    refuses(
        lambda: create_patient(
            actor=keeper, sex=female, family_name="Zzf", identifiers=[(bad, "", "DEMO-1")]
        ),
        "scheme",
    )
    patient = record_patient(keeper, female)
    refuses(
        lambda: add_identifier(actor=keeper, patient_id=patient.pk, scheme=bad, value="DEMO-1"),
        "scheme",
    )
    # Instances and real ids are accepted.
    assert add_identifier(actor=keeper, patient_id=patient.pk, scheme=mrn.pk, value="D1")
    assert add_identifier(actor=keeper, patient_id=patient, scheme=mrn, value="D2")


def test_a_patient_instance_is_read_again_not_trusted(keeper, female, mrn):
    patient = record_patient(keeper, female)
    Patient.objects.filter(pk=patient.pk).update(is_active=False)  # the instance says active
    assert patient.is_active
    refuses(
        lambda: add_identifier(actor=keeper, patient_id=patient, scheme=mrn, value="DEMO-1"),
        match=services.PATIENT_INACTIVE,
    )


@pytest.mark.parametrize("bad", [datetime(1961, 4, 17, 0, 0), "1961-04-17", 19610417, 1.5, True])
def test_a_date_of_birth_must_be_a_date(keeper, female, bad):
    refuses(
        lambda: record_patient(keeper, female, birth_date=bad), "birth_date", services.NOT_A_DATE
    )


@pytest.mark.parametrize("name", ["family_name", "given_names", "other_names", "city", "phone"])
@pytest.mark.parametrize("bad", [123, 1.5, True, ["Zz"], b"Zz"])
def test_names_and_contact_details_must_be_text(keeper, female, name, bad):
    refuses(lambda: record_patient(keeper, female, **{name: bad}), name, services.NOT_TEXT)


@pytest.mark.parametrize("name", ["nickname", "created_by", "is_active", "revision", "scheme"])
def test_an_unknown_detail_is_a_programming_error(keeper, female, name):
    refuses(lambda: record_patient(keeper, female, **{name: "x"}), exception=TypeError)
    patient = record_patient(keeper, female)
    refuses(
        lambda: update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=1,
            reason=REASON,
            **{name: "x"},
        ),
        exception=TypeError,
    )


@pytest.mark.parametrize("reason", [123, ["x"], b"x", True])
def test_a_reason_must_be_text(keeper, female, reason):
    patient = record_patient(keeper, female)
    refuses(
        lambda: update_patient(
            actor=keeper, patient_id=patient.pk, expected_revision=1, reason=reason, city="Zzn"
        ),
        "reason",
        services.NOT_TEXT,
    )
    refuses(
        lambda: create_patient(actor=keeper, sex=female, family_name="Zzf", reason=reason),
        "reason",
        services.NOT_TEXT,
    )


def test_identifiers_are_typed_triples_and_read_once(keeper, female, mrn):
    for bad in ("DEMO-1", ("DEMO-1",), (mrn, "x"), (mrn, "x", "y", None, "z"), 5):
        refuses(lambda bad=bad: record_patient(keeper, female, identifiers=[bad]), "value")
    # The fourth item is an external system.
    refuses(lambda: record_patient(keeper, female, [(mrn, "x", "y", "z")]), "system")
    for bad in (123, None, b"D1", ["D1"], True):
        refuses(lambda bad=bad: record_patient(keeper, female, [(mrn, "", bad)]), "value", "text")
    refuses(lambda: record_patient(keeper, female, [(mrn, 123, "D1")]), "issuer")
    # An iterable is consumed once and every identifier in it is saved.
    generated = ((mrn, "Example Hospital", f"DEMO-00{n}") for n in range(3))
    patient = create_patient(actor=keeper, sex=female, family_name="Zzf", identifiers=generated)
    assert row_of(patient).identifiers.count() == 3
    patient = create_patient(
        actor=keeper,
        sex=female,
        family_name="Zzf",
        identifiers=[[mrn.pk, "Example Hospital", "DEMO-009"]],
    )
    assert row_of(patient).identifiers.get().scheme == mrn


def test_identifier_values_need_a_letter_or_digit_and_a_sane_length(keeper, female, mrn):
    refuses(lambda: record_patient(keeper, female, [(mrn, "", "---")]), "value")
    refuses(lambda: record_patient(keeper, female, [(mrn, "", "   ")]), "value")
    refuses(lambda: record_patient(keeper, female, [(mrn, "", "D" * 61)]), "value")
    refuses(lambda: record_patient(keeper, female, [(mrn, "I" * 121, "D1")]), "issuer")
    patient = record_patient(keeper, female, [(mrn, "  Example Hospital ", "  DEMO-1 ")])
    identifier = patient.identifiers.get()
    assert (identifier.value, identifier.issuer) == ("DEMO-1", "Example Hospital")
    assert identifier.value_key == "demo1"


# --- create_patient: the sex and the schemes ----------------------------------------------


def test_a_retired_sex_value_is_refused_for_a_new_patient(keeper, female):
    SexValue.objects.filter(pk=female.pk).update(is_active=False)
    refuses(lambda: record_patient(keeper, female), "sex", services.SEX_NOT_OFFERED)


def test_a_retired_sex_is_kept_on_a_correction_that_does_not_change_it(keeper, female, male, sexes):
    patient = record_patient(keeper, female)
    SexValue.objects.filter(pk=female.pk).update(is_active=False)
    SexValue.objects.filter(pk=male.pk).update(is_active=False)
    changed = update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        reason=REASON,
        city="Zznew",
        sex=female.pk,
    )
    assert changed.sex == female.name and row_of(changed).city == "Zznew"
    assert events("patient.updated")[-1].after["changed"] == ["city"]
    # Changing to a retired value that is not its own is refused.
    refuses(
        lambda: update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=2,
            reason=REASON,
            sex=male.pk,
        ),
        "sex",
    )


def test_a_correction_may_choose_another_active_sex(keeper, female, male):
    patient = record_patient(keeper, female)
    changed = update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, reason=REASON, sex=male
    )
    assert changed.sex == male.name
    assert events("patient.updated")[-1].after["changed"] == ["sex"]


def test_a_retired_scheme_and_a_clinician_scheme_are_refused(
    keeper, female, mrn, health, clinician_scheme
):
    IdentifierScheme.objects.filter(pk=health.pk).update(is_active=False)
    for scheme in (health, clinician_scheme):
        refuses(
            lambda scheme=scheme: record_patient(keeper, female, [(scheme, "", "DEMO-1")]),
            "scheme",
            services.SCHEME_NOT_OFFERED,
        )
    refuses(lambda: record_patient(keeper, female, [(999999, "", "DEMO-1")]), "scheme")
    patient = record_patient(keeper, female)
    for scheme in (health, clinician_scheme):
        refuses(
            lambda scheme=scheme: add_identifier(
                actor=keeper, patient_id=patient.pk, scheme=scheme, value="DEMO-1"
            ),
            "scheme",
        )


def test_the_same_identifier_twice_in_one_create_is_refused(keeper, female, mrn, health):
    refuses(
        lambda: record_patient(
            keeper, female, [(mrn, "Example Issuer", "DEMO-1"), (mrn, "example issuer", "demo 1")]
        ),
        "value",
        services.TWICE,
    )
    # The same value under another scheme, or from another issuer (review R10), is another
    # identifier.
    patient = record_patient(keeper, female, [(mrn, "", "DEMO-1"), (health, "", "DEMO-1")])
    assert patient.identifiers.count() == 2
    other = record_patient(
        keeper, female, [(mrn, "Issuer A", "DEMO-2"), (mrn, "Issuer B", "demo 2")]
    )
    assert other.identifiers.count() == 2


# --- duplicate identifiers across patients --------------------------------------------------


def test_a_duplicate_is_refused_with_a_token_and_saved_only_when_confirmed(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    identifiers = [(mrn, "Another Hospital", IDENTIFIER)]
    notice = refuses(
        lambda: record_patient(keeper, female, identifiers, family_name="Zzsecond"),
        exception=DuplicateIdentifier,
    )
    assert notice.confirmation and set(notice.holders) == {
        (mrn.pk, services.key_digest("demozz778899"))
    }
    assert [found.pk for found in next(iter(notice.holders.values()))] == [holder.pk]
    # The token alone, or the confirmation alone, is not enough.
    refuses(
        lambda: record_patient(
            keeper, female, identifiers, confirmation=notice.confirmation, family_name="Zzsecond"
        ),
        exception=DuplicateIdentifier,
    )
    refuses(
        lambda: record_patient(
            keeper, female, identifiers, confirm_duplicates=True, family_name="Zzsecond"
        ),
        exception=DuplicateIdentifier,
    )
    saved = record_patient(
        keeper,
        female,
        identifiers,
        confirm_duplicates=True,
        confirmation=notice.confirmation,
        family_name="Zzsecond",
    )
    assert saved.number == "PT-000002" and saved.identifiers.count() == 1
    added = events("patient_identifier.added")
    assert "confirmed_duplicate_of" not in added[0].after
    assert added[1].after["confirmed_duplicate_of"] == [holder.pk]
    assert added[1].object_id == str(saved.identifiers.get().pk)


def test_the_notice_names_no_value_and_no_patient(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    notice = refuses(
        lambda: record_patient(keeper, female, [(mrn, "", IDENTIFIER)]),
        exception=DuplicateIdentifier,
    )
    text = " ".join(notice.messages) + str(notice)
    assert IDENTIFIER not in text and "778899" not in text and holder.number not in text


def test_a_confirmation_token_carries_no_identifier_value_or_key_in_clear(keeper, female, mrn):
    holder_of(keeper, female, mrn)
    notice = refuses(
        lambda: record_patient(keeper, female, [(mrn, "", IDENTIFIER)]),
        exception=DuplicateIdentifier,
    )
    token = notice.confirmation
    decoded = token_payload(token).decode()
    for clear in (IDENTIFIER, IDENTIFIER.lower(), "DEMOZZ778899", "demozz778899", "778899", "ZZ"):
        assert clear not in decoded
        # The token is the payload in base64 with its signature: a short value such as "ZZ" can
        # occur in those characters by chance, so only a value of six characters or more is
        # looked for there as well.
        if len(clear) >= 6:
            assert clear not in token
    facts = json.loads(decoded)
    assert facts["identifiers"][0][1] == services.key_digest("demozz778899")
    assert facts == read_confirmation(token)


def test_duplicates_compare_by_the_matching_key(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    for variant in IDENTIFIER_VARIANTS:
        notice = refuses(
            lambda variant=variant: record_patient(keeper, female, [(mrn, "", variant)]),
            exception=DuplicateIdentifier,
        )
        assert [p.pk for found in notice.holders.values() for p in found] == [holder.pk]


def test_only_the_same_scheme_active_patients_and_active_identifiers_count(
    keeper, female, mrn, health
):
    holder = holder_of(keeper, female, mrn)
    other = record_patient(keeper, female, [(health, "", "DEMO-OTHER")], family_name="Zzother")
    # Another scheme: not a duplicate.
    assert record_patient(keeper, female, [(health, "", IDENTIFIER)], family_name="Zzone")
    # The holder's identifier deactivated: not a duplicate.
    identifier = holder.identifiers.get()
    set_identifier_status(
        actor=keeper,
        identifier_id=identifier.pk,
        expected_revision=1,
        is_active=False,
        reason=REASON,
    )
    assert record_patient(keeper, female, [(mrn, "", IDENTIFIER)], family_name="Zztwo")
    # The holder's patient deactivated: not a duplicate either.
    second = Patient.objects.get(family_name="Zztwo")
    set_patient_status(
        actor=keeper,
        patient_id=second.pk,
        expected_revision=1,
        is_active=False,
        reason=REASON,
    )
    assert record_patient(keeper, female, [(mrn, "", IDENTIFIER)], family_name="Zzthree")
    assert other.is_active


def _notice(call):
    with pytest.raises(DuplicateIdentifier) as raised:
        call()
    return raised.value


def test_a_token_issued_to_another_actor_is_refused(keeper, supervisor, female, mrn):
    holder_of(keeper, female, mrn)
    identifiers = [(mrn, "", IDENTIFIER)]
    notice = _notice(lambda: record_patient(keeper, female, identifiers))
    refuses(
        lambda: record_patient(
            supervisor,
            female,
            identifiers,
            confirm_duplicates=True,
            confirmation=notice.confirmation,
        ),
        exception=DuplicateIdentifier,
    )


def test_a_token_issued_for_another_patient_or_for_a_new_one_is_refused(keeper, female, male, mrn):
    holder_of(keeper, female, mrn)
    first = record_patient(keeper, female, family_name="Zzfirst")
    second = record_patient(keeper, female, family_name="Zzsecond")

    def add(patient, **confirm):
        return lambda: add_identifier(
            actor=keeper, patient_id=patient.pk, scheme=mrn, value=IDENTIFIER, **confirm
        )

    notice = _notice(add(first))
    refuses(
        add(second, confirm_duplicates=True, confirmation=notice.confirmation),
        exception=DuplicateIdentifier,
    )
    # A token for a new patient does not confirm adding to an existing one, nor the reverse.
    new_notice = _notice(lambda: record_patient(keeper, female, [(mrn, "", IDENTIFIER)]))
    refuses(
        add(first, confirm_duplicates=True, confirmation=new_notice.confirmation),
        exception=DuplicateIdentifier,
    )
    refuses(
        lambda: record_patient(
            keeper,
            female,
            [(mrn, "", IDENTIFIER)],
            confirm_duplicates=True,
            confirmation=notice.confirmation,
        ),
        exception=DuplicateIdentifier,
    )
    assert add(first, confirm_duplicates=True, confirmation=notice.confirmation)()


@pytest.mark.parametrize("kind", ["empty", "garbage", "other-salt", "altered", "not-text"])
def test_a_forged_token_is_refused(keeper, female, mrn, kind):
    holder_of(keeper, female, mrn)
    identifiers = [(mrn, "", IDENTIFIER)]
    notice = _notice(lambda: record_patient(keeper, female, identifiers))
    facts = read_confirmation(notice.confirmation)
    token = {
        "empty": "",
        "garbage": "not-a-token",
        "other-salt": signing.dumps(facts),
        "altered": notice.confirmation[:-3]
        + ("AAA" if notice.confirmation[-3:] != "AAA" else "BBB"),
        "not-text": 12345,
    }[kind]
    refuses(
        lambda: record_patient(
            keeper, female, identifiers, confirm_duplicates=True, confirmation=token
        ),
        exception=DuplicateIdentifier,
    )
    if kind != "other-salt":
        assert read_confirmation(token) is None


def test_a_token_is_stale_after_the_holders_change(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    identifiers = [(mrn, "", IDENTIFIER)]
    notice = _notice(lambda: record_patient(keeper, female, identifiers))
    # Another patient now holds it too: the notice would show more than the person confirmed.
    newcomer = confirmed_copy(keeper, female, mrn, family_name="Zznewcomer")
    stale = _notice(
        lambda: record_patient(
            keeper, female, identifiers, confirm_duplicates=True, confirmation=notice.confirmation
        )
    )
    assert stale.confirmation != notice.confirmation
    saved = record_patient(
        keeper,
        female,
        identifiers,
        confirm_duplicates=True,
        confirmation=stale.confirmation,
    )
    last = events("patient_identifier.added")[-1]
    assert last.after["confirmed_duplicate_of"] == sorted([holder.pk, newcomer.pk])
    assert saved.identifiers.count() == 1


def test_a_token_is_stale_after_the_only_holder_is_deactivated(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    identifiers = [(mrn, "", IDENTIFIER)]
    notice = _notice(lambda: record_patient(keeper, female, identifiers))
    set_patient_status(
        actor=keeper, patient_id=holder.pk, expected_revision=1, is_active=False, reason=REASON
    )
    # Nothing is held now, so no confirmation is asked and the old token is simply not needed.
    saved = record_patient(
        keeper, female, identifiers, confirm_duplicates=True, confirmation=notice.confirmation
    )
    assert "confirmed_duplicate_of" not in events("patient_identifier.added")[-1].after
    assert saved.identifiers.count() == 1


def test_confirming_without_a_duplicate_records_no_confirmation(keeper, female, mrn):
    saved = record_patient(
        keeper, female, [(mrn, "", IDENTIFIER)], confirm_duplicates=True, confirmation="whatever"
    )
    assert "confirmed_duplicate_of" not in events("patient_identifier.added")[-1].after
    assert saved.identifiers.count() == 1


# --- update_patient --------------------------------------------------------------------------


def correct(actor, patient, revision=None, **details):
    return update_patient(
        actor=actor,
        patient_id=patient.pk,
        expected_revision=revision or patient.revision,
        reason=details.pop("reason", REASON),
        **details,
    )


def test_a_correction_needs_the_role_and_the_permission(
    keeper, keeper_without_grant, histotechnologist, make_user, female, admin, portal
):
    patient = record_patient(keeper, female)
    granted_histo = make_user("histo-granted", "histotechnologist", grant=True)
    for actor in (keeper_without_grant, granted_histo, histotechnologist, portal):
        refuses(
            lambda actor=actor: correct(actor, patient, city="Zznew"), exception=PermissionDenied
        )
    # The role and the permission are checked before the reason is read.
    refuses(
        lambda: correct(keeper_without_grant, patient, city="Zznew", reason=""),
        exception=PermissionDenied,
    )
    assert row_of(correct(keeper, patient, city="Zznew")).city == "Zznew"
    assert row_of(correct(admin, patient, revision=2, city="Zzmore")).city == "Zzmore"


def test_a_permission_given_to_a_role_group_also_counts(make_user, female, keeper):
    from django.contrib.auth.models import Group, Permission

    patient = record_patient(keeper, female)
    actor = make_user("group-granted", "client_services")
    group = Group.objects.get(name="client_services")
    group.permissions.add(
        Permission.objects.get(
            codename="view_patient_information", content_type__app_label="accounts"
        )
    )
    assert row_of(correct(actor, patient, city="Zznew")).city == "Zznew"


def test_a_correction_needs_a_reason(keeper, female):
    patient = record_patient(keeper, female)
    for reason in ("", "   ", None):
        refuses(
            lambda reason=reason: correct(keeper, patient, city="Zznew", reason=reason), "reason"
        )


def test_a_stale_revision_is_refused(keeper, supervisor, female):
    patient = record_patient(keeper, female)
    correct(supervisor, patient, city="Zzfirst")
    refuses(
        lambda: correct(keeper, patient, revision=1, city="Zzsecond"),
        match=services.PATIENT_CHANGED,
    )
    assert Patient.objects.get(pk=patient.pk).city == "Zzfirst"


def test_a_correction_that_changes_nothing_is_refused(keeper, female):
    patient = record_patient(keeper, female)
    refuses(lambda: correct(keeper, patient), match=services.NO_CHANGE)
    refuses(lambda: correct(keeper, patient, city="Zzcity"), match=services.NO_CHANGE)
    refuses(lambda: correct(keeper, patient, city="  Zzcity  "), match=services.NO_CHANGE)
    refuses(
        lambda: correct(keeper, patient, birth_date=BIRTH_DATE, sex=female),
        match=services.NO_CHANGE,
    )
    refuses(lambda: correct(keeper, patient, birth_date_estimated=False), match=services.NO_CHANGE)
    assert Patient.objects.get(pk=patient.pk).revision == 1


def test_a_correction_lists_the_fields_changed_and_no_value(keeper, female, male, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    changed = correct(
        keeper,
        patient,
        family_name="Zznewfamily",
        phone="555-0199",
        birth_date=date(1962, 5, 18),
        birth_date_estimated=True,
        sex=male,
        city="",
    )
    assert changed.revision == 2
    event = events("patient.updated")[0]
    assert event.after["changed"] == [
        "birth_date",
        "birth_date_estimated",
        "city",
        "family_name",
        "phone",
        "sex",
    ]
    assert event.before["revision"] == 1 and event.after["revision"] == 2
    assert event.before["number"] == event.after["number"] == patient.number
    assert event.reason == REASON and event.actor == keeper
    text = payload_text(*events())
    for hidden in (*MARKED_TEXT, "Zznewfamily", "555-0199", "1962-05-18", "1962", "1961"):
        assert hidden not in text
    assert event.before["family_name"] == PATIENT_VALUE
    assert event.before["birth_date"] == PATIENT_VALUE


def test_the_family_name_is_required_unless_an_identifier_names_the_patient(keeper, female, mrn):
    named = record_patient(keeper, female)
    refuses(lambda: correct(keeper, named, family_name=""), "family_name")
    by_identifier = record_patient(keeper, female, [(mrn, "", IDENTIFIER)], family_name="")
    assert row_of(correct(keeper, by_identifier, family_name="Zzlater")).family_name == "Zzlater"
    assert row_of(correct(keeper, by_identifier, revision=2, family_name="")).family_name == ""


def test_a_correction_checks_the_date_of_birth_rules(keeper, female):
    patient = record_patient(keeper, female)
    refuses(
        lambda: correct(keeper, patient, birth_date=lab_today() + timedelta(days=1)), "birth_date"
    )
    refuses(
        lambda: correct(
            keeper, patient, birth_date=years_before(lab_today(), 150) - timedelta(days=1)
        ),
        "birth_date",
    )
    refuses(
        lambda: correct(keeper, patient, birth_date=None, birth_date_estimated=True), "birth_date"
    )
    refuses(lambda: correct(keeper, patient, birth_date=datetime(1962, 1, 1)), "birth_date")
    cleared = correct(keeper, patient, birth_date=None)
    assert row_of(cleared).birth_date is None


def test_a_correction_changes_only_the_fields_given(keeper, female):
    patient = record_patient(keeper, female)
    changed = correct(keeper, patient, city="Zznew")
    stored = row_of(changed)
    assert (stored.family_name, stored.given_names, stored.birth_date) == (
        FAMILY,
        GIVEN,
        BIRTH_DATE,
    )


def test_a_missing_patient_is_not_found(keeper, female):
    with pytest.raises(Patient.DoesNotExist):
        update_patient(
            actor=keeper, patient_id=999999, expected_revision=1, reason=REASON, city="Zzn"
        )


# --- set_patient_status ----------------------------------------------------------------------


def set_status(actor, patient, is_active, revision=None, reason=REASON, **extra):
    return set_patient_status(
        actor=actor,
        patient_id=patient.pk,
        expected_revision=revision or patient.revision,
        is_active=is_active,
        reason=reason,
        **extra,
    )


def test_a_patient_is_deactivated_and_reactivated_with_a_reason(
    keeper_without_grant, supervisor, female
):
    patient = record_patient(supervisor, female)
    off = set_status(keeper_without_grant, patient, False)  # no permission needed
    assert not off.is_active and off.revision == 2
    on = set_status(supervisor, off, True)
    assert on.is_active and on.revision == 3
    assert [e.action for e in events()] == [
        "patient.created",
        "patient.deactivated",
        "patient.reactivated",
    ]
    deactivated, reactivated = events("patient.deactivated")[0], events("patient.reactivated")[0]
    assert deactivated.reason == reactivated.reason == REASON
    assert deactivated.actor == keeper_without_grant and reactivated.actor == supervisor
    assert (deactivated.before["is_active"], deactivated.after["is_active"]) == (True, False)
    assert payload_text(deactivated, reactivated).count(FAMILY) == 0
    # The number and details stay.
    assert Patient.objects.get(pk=patient.pk).number == patient.number


def test_a_patient_status_change_is_for_keepers_only(
    keeper, histotechnologist, billing, make_user, female, portal
):
    patient = record_patient(keeper, female)
    granted = make_user("pathologist-granted", "pathologist", grant=True)
    for actor in (histotechnologist, billing, granted, portal):
        refuses(lambda actor=actor: set_status(actor, patient, False), exception=PermissionDenied)


def test_a_status_change_needs_a_reason_a_current_revision_and_a_change(keeper, female):
    patient = record_patient(keeper, female)
    for reason in ("", "  ", None):
        refuses(lambda reason=reason: set_status(keeper, patient, False, reason=reason), "reason")
    refuses(lambda: set_status(keeper, patient, False, revision=5), match=services.PATIENT_CHANGED)
    refuses(lambda: set_status(keeper, patient, True), match=services.NO_CHANGE)
    off = set_status(keeper, patient, False)
    refuses(lambda: set_status(keeper, off, False), match=services.NO_CHANGE)
    refuses(lambda: set_status(keeper, patient, True, revision=1), match=services.PATIENT_CHANGED)


def test_reactivating_a_patient_whose_identifier_another_patient_now_holds_asks(
    keeper, female, mrn
):
    first = holder_of(keeper, female, mrn, family_name="Zzfirst")
    second = confirmed_copy(keeper, female, mrn, family_name="Zzsecond")
    off = set_status(keeper, second, False)
    # While it was inactive the first stayed active: reactivating asks again.
    notice = refuses(lambda: set_status(keeper, off, True), exception=DuplicateIdentifier)
    refuses(
        lambda: set_status(keeper, off, True, confirm_duplicates=True),
        exception=DuplicateIdentifier,
    )
    refuses(
        lambda: set_status(keeper, off, True, confirmation=notice.confirmation),
        exception=DuplicateIdentifier,
    )
    assert not Patient.objects.get(pk=second.pk).is_active
    on = set_status(keeper, off, True, confirm_duplicates=True, confirmation=notice.confirmation)
    assert on.is_active
    event = events("patient.reactivated")[-1]
    assert event.after["confirmed_duplicate_of"] == [first.pk]


def test_deactivating_never_asks_and_a_patient_without_identifiers_reactivates_plainly(
    keeper, female, mrn
):
    holder_of(keeper, female, mrn)
    second = confirmed_copy(keeper, female, mrn, family_name="Zzsecond")
    off = set_status(keeper, second, False)
    assert "confirmed_duplicate_of" not in events("patient.deactivated")[-1].after
    plain = record_patient(keeper, female, family_name="Zzplain")
    set_status(keeper, set_status(keeper, plain, False), True, revision=2)
    assert off.is_active is False


def test_a_token_for_reactivation_is_not_valid_for_another_patient(keeper, female, mrn):
    holder_of(keeper, female, mrn, family_name="Zzfirst")
    second = confirmed_copy(keeper, female, mrn, family_name="Zzsecond")
    third = confirmed_copy(keeper, female, mrn, family_name="Zzthird")
    off_second, off_third = set_status(keeper, second, False), set_status(keeper, third, False)
    notice = _notice(lambda: set_status(keeper, off_second, True))
    refuses(
        lambda: set_status(
            keeper, off_third, True, confirm_duplicates=True, confirmation=notice.confirmation
        ),
        exception=DuplicateIdentifier,
    )


# --- add_identifier --------------------------------------------------------------------------


def give(actor, patient, scheme, value="DEMO-000101", **extra):
    return add_identifier(actor=actor, patient_id=patient.pk, scheme=scheme, value=value, **extra)


def test_an_identifier_is_added_attributed_and_audited_without_its_value(
    keeper_without_grant, keeper, female, mrn
):
    patient = record_patient(keeper, female)
    identifier = add_identifier(
        actor=keeper_without_grant,
        patient_id=patient.pk,
        scheme=mrn,
        issuer=" Example Hospital ",
        value=f" {IDENTIFIER} ",
    )
    assert identifier.patient == patient.pk and identifier.scheme_id == mrn.pk
    assert identifier.scheme == mrn.name
    identifier = row_of(identifier)
    assert (identifier.issuer, identifier.value) == ("Example Hospital", IDENTIFIER)
    assert identifier.value_key == "demozz778899" and identifier.revision == 1
    assert identifier.is_active and identifier.created_by == keeper_without_grant
    (event,) = events("patient_identifier.added")
    assert event.actor == keeper_without_grant and event.object_id == str(identifier.pk)
    assert event.after["scheme"] == mrn.pk and event.after["patient"] == patient.pk
    assert event.after["issuer"] == "Example Hospital"
    assert event.after["value"] == PATIENT_VALUE and "value_key" not in event.after
    assert IDENTIFIER not in payload_text(event) and "778899" not in payload_text(event)


def test_only_keepers_add_identifiers(keeper, histotechnologist, billing, portal, female, mrn):
    patient = record_patient(keeper, female)
    for actor in (histotechnologist, billing, portal, AnonymousUser()):
        refuses(lambda actor=actor: give(actor, patient, mrn), exception=PermissionDenied)


def test_an_identifier_cannot_be_added_to_an_inactive_patient(keeper, female, mrn):
    patient = record_patient(keeper, female)
    set_status(keeper, patient, False)
    refuses(lambda: give(keeper, patient, mrn), match=services.PATIENT_INACTIVE)


def test_the_same_identifier_cannot_be_added_twice_to_one_patient(keeper, female, mrn, health):
    patient = record_patient(keeper, female)
    first = give(keeper, patient, mrn, IDENTIFIER)
    for variant in (IDENTIFIER, *IDENTIFIER_VARIANTS):
        refuses(
            lambda variant=variant: give(keeper, patient, mrn, variant),
            "value",
            services.ALREADY_HELD,
        )
    # Another scheme is another identifier; a deactivated one may be written again.
    assert give(keeper, patient, health, IDENTIFIER)
    set_identifier_status(
        actor=keeper,
        identifier_id=first.pk,
        expected_revision=1,
        is_active=False,
        reason=REASON,
    )
    assert give(keeper, patient, mrn, IDENTIFIER).pk != first.pk


def test_adding_an_identifier_another_patient_holds_follows_the_duplicate_flow(keeper, female, mrn):
    holder = holder_of(keeper, female, mrn)
    patient = record_patient(keeper, female, family_name="Zzsecond")
    notice = refuses(lambda: give(keeper, patient, mrn, IDENTIFIER), exception=DuplicateIdentifier)
    refuses(
        lambda: give(keeper, patient, mrn, IDENTIFIER, confirm_duplicates=True),
        exception=DuplicateIdentifier,
    )
    # A confirmation for the notice of a different spelling of the same key still holds.
    saved = give(
        keeper,
        patient,
        mrn,
        "demo zz 778899",
        confirm_duplicates=True,
        confirmation=notice.confirmation,
    )
    assert saved.pk
    assert events("patient_identifier.added")[-1].after["confirmed_duplicate_of"] == [holder.pk]


def test_an_identifier_is_refused_without_a_usable_scheme_or_value(
    keeper, female, mrn, health, clinician_scheme
):
    patient = record_patient(keeper, female)
    IdentifierScheme.objects.filter(pk=health.pk).update(is_active=False)
    for scheme in (health, clinician_scheme, 999999):
        refuses(lambda scheme=scheme: give(keeper, patient, scheme), "scheme")
    for value in ("---", "  ", "D" * 61):
        refuses(lambda value=value: give(keeper, patient, mrn, value), "value")
    for value in (None, 5, b"D1"):
        refuses(lambda value=value: give(keeper, patient, mrn, value), "value")
    refuses(lambda: give(keeper, patient, mrn, issuer=5), "issuer")


def test_a_missing_patient_is_not_found_when_adding(keeper, female, mrn):
    with pytest.raises(Patient.DoesNotExist):
        add_identifier(actor=keeper, patient_id=999999, scheme=mrn, value="DEMO-1")


# --- set_identifier_status -------------------------------------------------------------------


def toggle(actor, identifier, is_active, revision=None, reason=REASON, **extra):
    return set_identifier_status(
        actor=actor,
        identifier_id=identifier.pk,
        expected_revision=revision or identifier.revision,
        is_active=is_active,
        reason=reason,
        **extra,
    )


def test_an_identifier_is_deactivated_and_reactivated_by_a_holder_of_the_permission(
    keeper, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "Example Hospital", IDENTIFIER)])
    identifier = patient.identifiers.get()
    off = toggle(keeper, identifier, False)
    assert not off.is_active and off.revision == 2
    on = toggle(keeper, off, True)
    assert on.is_active and on.revision == 3
    deactivated = events("patient_identifier.deactivated")[0]
    reactivated = events("patient_identifier.reactivated")[0]
    assert (deactivated.before["is_active"], deactivated.after["is_active"]) == (True, False)
    assert (reactivated.before["is_active"], reactivated.after["is_active"]) == (False, True)
    assert deactivated.reason == REASON and reactivated.actor == keeper
    assert IDENTIFIER not in payload_text(deactivated, reactivated)


def test_changing_an_identifier_needs_the_role_and_the_permission(
    keeper, keeper_without_grant, make_user, histotechnologist, billing, portal, female, mrn
):
    identifier = record_patient(keeper, female, [(mrn, "", IDENTIFIER)]).identifiers.get()
    granted_histo = make_user("histo-granted", "histotechnologist", grant=True)
    for actor in (keeper_without_grant, granted_histo, histotechnologist, billing, portal):
        refuses(lambda actor=actor: toggle(actor, identifier, False), exception=PermissionDenied)
    refuses(
        lambda: toggle(keeper_without_grant, identifier, False, reason=""),
        exception=PermissionDenied,
    )


def test_an_identifier_status_change_is_typed_and_checked(keeper, female, mrn):
    identifier = record_patient(keeper, female, [(mrn, "", IDENTIFIER)]).identifiers.get()
    for reason in ("", "  ", None):
        refuses(lambda reason=reason: toggle(keeper, identifier, False, reason=reason), "reason")
    for flag in ("yes", 1, None):
        refuses(lambda flag=flag: toggle(keeper, identifier, flag), "is_active")
        refuses(
            lambda flag=flag: toggle(keeper, identifier, False, confirm_duplicates=flag),
            "confirm_duplicates",
        )
    refuses(
        lambda: toggle(keeper, identifier, False, revision=7), match=services.IDENTIFIER_CHANGED
    )
    refuses(lambda: toggle(keeper, identifier, True), match=services.NO_CHANGE)
    off = toggle(keeper, identifier, False)
    refuses(lambda: toggle(keeper, off, False), match=services.NO_CHANGE)
    refuses(lambda: toggle(keeper, identifier, True, revision=1), match=services.IDENTIFIER_CHANGED)
    with pytest.raises(PatientIdentifier.DoesNotExist):
        set_identifier_status(
            actor=keeper, identifier_id=999999, expected_revision=1, is_active=False, reason=REASON
        )


def test_the_last_active_identifier_of_a_patient_without_a_family_name_stays(
    keeper, female, mrn, health
):
    patient = record_patient(
        keeper, female, [(mrn, "", IDENTIFIER), (health, "", "DEMO-HEALTH-1")], family_name=""
    )
    first, second = patient.identifiers.order_by("pk")
    toggle(keeper, first, False)
    refuses(lambda: toggle(keeper, second, False), match=services.LAST_IDENTIFIER)
    # Adding another, or reactivating the first, lets the second go.
    third = give(keeper, patient, mrn, "DEMO-THIRD")
    off = toggle(keeper, second, False)
    refuses(lambda: toggle(keeper, third, False), match=services.LAST_IDENTIFIER)
    assert toggle(keeper, off, True).is_active


def test_a_patient_with_a_family_name_may_lose_every_identifier(keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    off = toggle(keeper, patient.identifiers.get(), False)
    assert not off.is_active and not patient.identifiers.filter(is_active=True).exists()


def test_a_patient_named_by_its_correction_may_lose_its_last_identifier(keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)], family_name="")
    identifier = patient.identifiers.get()
    refuses(lambda: toggle(keeper, identifier, False), match=services.LAST_IDENTIFIER)
    correct(keeper, patient, family_name="Zznamed")
    assert not toggle(keeper, identifier, False).is_active


def test_reactivation_is_refused_when_the_scheme_is_retired(keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    off = toggle(keeper, patient.identifiers.get(), False)
    IdentifierScheme.objects.filter(pk=mrn.pk).update(is_active=False)
    refuses(lambda: toggle(keeper, off, True), "scheme", services.SCHEME_RETIRED)
    # A retired scheme does not stop deactivating what is active under it.
    IdentifierScheme.objects.filter(pk=mrn.pk).update(is_active=True)
    on = toggle(keeper, off, True)
    IdentifierScheme.objects.filter(pk=mrn.pk).update(is_active=False)
    assert not toggle(keeper, on, False).is_active


def test_reactivation_is_refused_when_the_patient_is_inactive(keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    off = toggle(keeper, patient.identifiers.get(), False)
    set_status(keeper, patient, False)
    refuses(lambda: toggle(keeper, off, True), match=services.PATIENT_INACTIVE)


def test_reactivation_is_refused_when_the_patient_holds_it_again(keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    old = toggle(keeper, patient.identifiers.get(), False)
    give(keeper, patient, mrn, IDENTIFIER)
    refuses(lambda: toggle(keeper, old, True), "value", services.ALREADY_HELD)


def test_reactivating_an_identifier_another_patient_holds_follows_the_duplicate_flow(
    keeper, female, mrn
):
    first = holder_of(keeper, female, mrn, family_name="Zzfirst")
    second = confirmed_copy(keeper, female, mrn, family_name="Zzsecond")
    off = toggle(keeper, second.identifiers.get(), False)
    notice = refuses(lambda: toggle(keeper, off, True), exception=DuplicateIdentifier)
    refuses(
        lambda: toggle(keeper, off, True, confirm_duplicates=True), exception=DuplicateIdentifier
    )
    on = toggle(keeper, off, True, confirm_duplicates=True, confirmation=notice.confirmation)
    assert on.is_active
    event = events("patient_identifier.reactivated")[-1]
    assert event.after["confirmed_duplicate_of"] == [first.pk]
    # A token for another identifier does not carry over.
    third = confirmed_copy(keeper, female, mrn, family_name="Zzthird")
    off_third = toggle(keeper, third.identifiers.get(), False)
    off_second = toggle(keeper, on, False, revision=on.revision)
    other = _notice(lambda: toggle(keeper, off_second, True))
    refuses(
        lambda: toggle(
            keeper, off_third, True, confirm_duplicates=True, confirmation=other.confirmation
        ),
        exception=DuplicateIdentifier,
    )


# --- the history holds no patient information ------------------------------------------------


def test_no_audit_event_holds_a_marked_value(keeper, supervisor, female, male, mrn, health):
    first = holder_of(keeper, female, mrn)
    second = confirmed_copy(keeper, female, mrn, family_name="Zzsecond")
    record_patient(keeper, female, [(health, "Example Authority", IDENTIFIER)], family_name="")
    extra = give(keeper, first, health, "DEMO-ZZ-445566")
    toggle(supervisor, extra, False)
    toggle(supervisor, extra, True, revision=2)
    correct(supervisor, first, city="Zznew", phone="555-0188", sex=male)
    off = set_status(keeper, second, False)
    set_status(
        keeper,
        off,
        True,
        confirm_duplicates=True,
        confirmation=_notice(lambda: set_status(keeper, off, True)).confirmation,
    )
    found = events()
    assert len(found) >= 12
    assert {e.action for e in found} >= {
        "patient.created",
        "patient.updated",
        "patient.deactivated",
        "patient.reactivated",
        "patient_identifier.added",
        "patient_identifier.deactivated",
        "patient_identifier.reactivated",
    }
    for event in found:
        text = json.dumps(
            [event.before, event.after, event.action, event.object_type, event.object_id]
        )
        for hidden in (*MARKED_TEXT, "Zznew", "555-0188", "Zzsecond", "445566"):
            assert hidden not in text, (event.action, hidden)
    # What the events do say: the number and the fact that a value was given.
    created = events("patient.created")[0]
    assert created.after["number"] == first.number
    assert created.after["family_name"] == PATIENT_VALUE


def test_a_patient_prints_as_its_number_and_an_identifier_as_its_scheme(keeper, female, mrn):
    # What prints a record without knowing who reads it holds no part of a value (review R15).
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    identifier = patient.identifiers.get()
    assert str(patient) == "PT-000001" and FAMILY not in repr(patient)
    for label in (str(identifier), repr(identifier)):
        assert IDENTIFIER not in label and "8899" not in label
        assert "Medical record number" in label
    correction = row_of(
        update_patient(
            actor=keeper,
            patient_id=patient.pk,
            expected_revision=patient.revision,
            reason="Spelling",
            family_name="Zzcorrected",
        )
    ).corrections.get()
    for label in (str(correction), repr(correction)):
        assert FAMILY not in label and "Zzcorrected" not in label and patient.number in label


# --- isolation -------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_every_change_refuses_to_run_at_a_stricter_isolation(
    keeper, supervisor, female, mrn, isolation
):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    identifier = patient.identifiers.get()
    writes = [
        lambda: record_patient(keeper, female, family_name="Zzother"),
        lambda: correct(supervisor, patient, city="Zznew"),
        lambda: set_status(keeper, patient, False),
        lambda: give(keeper, patient, mrn, "DEMO-OTHER"),
        lambda: toggle(supervisor, identifier, False),
    ]
    before = counts()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        for write in writes:
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                write()
    assert counts() == before


@pytest.mark.django_db(transaction=True)
def test_read_uncommitted_is_allowed(keeper, female):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        assert record_patient(keeper, female).number == "PT-000001"
