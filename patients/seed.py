"""Demonstration seed for patients (core.seeding). Synthetic data only: every family name begins
"Demo-", addresses are on invented streets in Exampleville, phone numbers are 555-01xx, and every
identifier value begins DEMO, so a revealed detail reads as a demonstration value wherever it is
shown. Everything is written through the audited services, each patient in its own savepoint.

The patients show what the item does: identifiers under the starter schemes (patients.setup) with
the demonstration organizations as issuers; two patients holding the same record number from two
issuers, confirmed as different people; an identifier written wrongly and corrected with a
reason; a patient whose date of birth is estimated from an age; a patient recorded by an
identifier alone; an infant whose age is in months; a patient deactivated as recorded twice,
and their active record under the same identifier and birth date.
Dates of birth are fixed past dates, or counted back from the laboratory's day, so nothing is in
the future at any hour in any zone. Each patient is marked as a demonstration record
(Patient.is_demonstration), which pages show beside its number.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from accounts.models import User
from catalog.models import SexValue
from clients.models import IdentifierScheme

from .ages import lab_today, years_before
from .models import Patient, PatientIdentifier
from .services import (
    DuplicateIdentifier,
    _record_patient,
    correct_identifier,
    hold_identifiers,
    set_patient_status,
)
from .setup import load_starter_schemes

# The staff account the seed records patients as: accessioning and client services.
SEED_ACTOR = "demo_client_services"
# Corrections show the details, so they are made by an account that may see them.
CORRECTION_ACTOR = "demo_supervisor"
# The account the starter schemes are attributed to: the role that keeps them.
SCHEME_ACTOR = "demo_supervisor"
DEMO_REASON = "Demonstration seed"
ADDRESS = {"city": "Exampleville", "region": "NY", "postal_code": "00000", "country": ""}

# (details, sex code, ((scheme code, issuer, value), ...)). A date of birth given as an int is an
# age in years: the seed records the date that many years before its day, estimated. As a
# timedelta, it is that long before the seed's day.
DEMO_PATIENTS = (
    (
        {
            "family_name": "Demo-Alvarez",
            "given_names": "Marisol",
            "birth_date": "1961-04-17",
            "address_line1": "12 Demonstration Way",
            "phone": "555-0161",
            **ADDRESS,
        },
        "F",
        (("MRN", "Example Community Hospital", "DEMO-000101"),),
    ),
    (
        {
            "family_name": "Demo-Okonkwo",
            "given_names": "Chidi Emeka",
            "birth_date": "1978-11-02",
            "address_line1": "48 Sample Avenue",
            "address_line2": "Apartment 3B",
            "phone": "555-0162",
            **ADDRESS,
        },
        "M",
        (
            ("MRN", "Example Digestive Health Practice", "DEMO-000102"),
            ("HEALTH", "Example Regional Health Service", "DEMO 000 000 0103"),
        ),
    ),
    (
        {
            "family_name": "Demo-Lindqvist",
            "given_names": "Astrid Maria",
            "other_names": "Demo-Berg (former family name)",
            "birth_date": "1949-07-30",
            "address_line1": "4 Exempelgatan",
            "city": "Exempelstad",
            "postal_code": "000 00",
            "country": "Sweden",
        },
        "F",
        (("MRN", "Example Dermatology Associates", "DEMO-000417"),),
    ),
    (
        {
            "family_name": "Demo-Haddad",
            "given_names": "Yusuf",
            "birth_date": 67,
            "phone": "555-0164",
        },
        "M",
        (("MRN", "Example Community Hospital", "DEMO-000417"),),
    ),
    (
        {},
        "U",
        (("MRN", "Example Women's Health Clinic", "DEMO-000233"),),
    ),
    (
        {
            "family_name": "Demo-Fairweather",
            "given_names": "Ruth",
            "birth_date": "1935-12-24",
            "address_line1": "7 Placeholder Lane",
            **ADDRESS,
        },
        "F",
        (),
    ),
    (
        {
            "family_name": "Demo-Patel",
            "given_names": "Anika",
            "birth_date": timedelta(days=130),
        },
        "F",
        (("MRN", "Example Community Hospital", "DEMO-000530"),),
    ),
    (
        {
            "family_name": "Demo-Nakamura",
            "given_names": "Kenji",
            "birth_date": "1990-01-09",
        },
        "M",
        (
            ("MRN", "Example Dermatology Associates", "DEMO-000608"),
            ("MRN", "Example Community Hospital", "DEMO-000609"),
        ),
    ),
    (
        {
            "family_name": "Demo-Bauer",
            "given_names": "Hannah",
            "birth_date": "1954-03-12",
            "address_line1": "21 Example Terrace",
            "phone": "555-0165",
            **ADDRESS,
        },
        "F",
        (("MRN", "Example Community Hospital", "DEMO-000601"),),
    ),
    (
        {
            "family_name": "Demo-Kowalski",
            "given_names": "Marek",
            "birth_date": "1968-09-25",
            "address_line1": "84 Sample Street",
            "phone": "555-0166",
            **ADDRESS,
        },
        "M",
        (("MRN", "Example Digestive Health Practice", "DEMO-000602"),),
    ),
    (
        {
            "family_name": "Demo-Mensah",
            "given_names": "Abena",
            "birth_date": "1983-06-14",
            "address_line1": "9 Demonstration Court",
            "phone": "555-0167",
            **ADDRESS,
        },
        "F",
        (("MRN", "Example Women's Health Clinic", "DEMO-000603"),),
    ),
    (
        {
            "family_name": "Demo-Sato",
            "given_names": "Haruto",
            "birth_date": "1957-12-03",
            "address_line1": "15 Placeholder Road",
            "phone": "555-0168",
            **ADDRESS,
        },
        "M",
        (("MRN", "Example Dermatology Associates", "DEMO-000604"),),
    ),
    (
        {
            "family_name": "Demo-Conti",
            "given_names": "Elena",
            "birth_date": "1972-08-19",
            "address_line1": "33 Example Park",
            "phone": "555-0169",
            **ADDRESS,
        },
        "F",
        (("MRN", "Example Community Hospital", "DEMO-000605"),),
    ),
    (
        {
            "family_name": "Demo-Olsen",
            "given_names": "Soren",
            "birth_date": "1946-02-28",
            "address_line1": "6 Sample Drive",
            "phone": "555-0170",
            **ADDRESS,
        },
        "M",
        (("MRN", "Example Reference Laboratory", "DEMO-000606"),),
    ),
    (
        {
            "family_name": "Demo-Ramos",
            "given_names": "Camila",
            "birth_date": "1991-05-07",
            "address_line1": "72 Demonstration Lane",
            "phone": "555-0171",
            **ADDRESS,
        },
        "F",
        (("MRN", "Example Women's Health Clinic", "DEMO-000607"),),
    ),
    (
        {
            # The duplicate of the inactive record, entered in capitals at another reception.
            "family_name": "Demo-NAKAMURA",
            "given_names": "Kenji",
            "birth_date": "1990-01-09",
            "address_line1": "19 Placeholder Circle",
            "phone": "555-0172",
            **ADDRESS,
        },
        "M",
        (("MRN", "Example Dermatology Associates", "DEMO-000608"),),
    ),
)
# An identifier written wrongly at first: (family name, scheme code, issuer, wrong value, right
# value). Recorded, then corrected with a reason (patients.services.correct_identifier).
DEMO_CORRECTED_IDENTIFIER = (
    "Demo-Fairweather",
    "MRN",
    "Example Community Hospital",
    "DEMO-00O311",
    "DEMO-000311",
)
# Deactivated as recorded twice by mistake.
DEMO_INACTIVE = "Demo-Nakamura"


@sensitive_variables()
def seed_setup(ctx):
    """The starter patient identifier schemes, when the laboratory has none of their codes or
    names: a reset has lost them, and a laboratory's own schemes are never changed."""
    actor = User.objects.filter(username=SCHEME_ACTOR).first()
    if actor is None:
        return
    hold_actor(actor)
    created, skipped = load_starter_schemes(actor=actor, reason=DEMO_REASON)
    if ctx.stdout is not None and skipped:
        ctx.stdout.write(
            f"Left out {len(skipped)} starter patient identifier schemes the laboratory's own "
            "refuse."
        )


@sensitive_variables()
def seed_records(ctx):
    """Record the demonstration patients once, when the laboratory has none: each in its own
    savepoint, through the audited services. One the laboratory's own configuration refuses (a
    retired scheme or sex value, say), or that the seed's accounts may no longer record or correct
    (a role or the permission taken away), is left out and counted; the others stand.

    Whether the laboratory has patients is read under the patient identifier lock, which every
    recording of a patient holds until it commits (patients.services): a patient someone records
    while the seed runs is either seen here, and the seed adds none, or recorded after the seed.
    Dates of birth relative to today count from the laboratory's day by the application's clock,
    the day the patient service checks them against (not the seed's day for grant ends).

    For the seeds that follow (cases): ctx.created["patients"] is the ids of the active
    demonstration patients, in the order they were recorded, also on a rerun that records none (an
    empty tuple when there are none). Ids only: a seed that names one holds it with
    patients.services.hold_case_patient, which reads it again under its lock."""
    ctx.created["patients"] = ()
    actor = User.objects.filter(username=SEED_ACTOR).first()
    corrector = User.objects.filter(username=CORRECTION_ACTOR).first()
    if actor is None or corrector is None:
        return
    hold_actor(actor)
    hold_identifiers()  # after the account, as every patient change takes them (patients.services)
    if not Patient.objects.exists():
        _seed_all(ctx, actor, corrector)
    ctx.created["patients"] = tuple(
        Patient.objects.filter(is_demonstration=True, is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


@sensitive_variables()
def _seed_all(ctx, actor, corrector):
    day = lab_today()
    schemes = {
        scheme.code: scheme
        for scheme in IdentifierScheme.objects.filter(
            kind=IdentifierScheme.Kind.PATIENT, is_active=True
        )
    }
    sexes = {sex.code: sex for sex in SexValue.objects.filter(is_active=True)}
    left_out = 0
    for details, sex_code, identifiers in DEMO_PATIENTS:
        try:
            with transaction.atomic():
                _seed_patient(actor, corrector, day, schemes, sexes, details, sex_code, identifiers)
        except ValidationError, KeyError, PermissionDenied:
            left_out += 1
    if ctx.stdout is not None and left_out:
        ctx.stdout.write(
            f"Left out {left_out} demonstration patients the laboratory's records refuse."
        )


@sensitive_variables()
def _confirmed(call):
    """Run `call` (a function taking the confirmation keywords); when it finds an identifier
    another patient holds, confirm the notice it issued and run it again, as a person ticking
    "save anyway" does."""
    try:
        return call()
    except DuplicateIdentifier as duplicate:
        return call(confirm_duplicates=True, confirmation=duplicate.confirmation)


@sensitive_variables()
def _birth_date(value, day):
    """A seeded date of birth and whether it is estimated (module docstring of DEMO_PATIENTS)."""
    from datetime import date

    if value is None:
        return None, False
    if isinstance(value, int):
        return years_before(day, value), True
    if isinstance(value, timedelta):
        return day - value, False
    return date.fromisoformat(value), False


@sensitive_variables()
def _seed_patient(actor, corrector, day, schemes, sexes, details, sex_code, identifiers):
    details = dict(details)
    born, estimated = _birth_date(details.pop("birth_date", None), day)
    family = details.get("family_name", "")
    wrong = DEMO_CORRECTED_IDENTIFIER if family == DEMO_CORRECTED_IDENTIFIER[0] else None
    first = [(schemes[code].pk, issuer, value) for code, issuer, value in identifiers]
    if wrong:
        first.append((schemes[wrong[1]].pk, wrong[2], wrong[3]))
    # The one path that marks a demonstration record (patients.services._record_patient).
    patient_id = _confirmed(
        lambda **confirm: _record_patient(
            actor=actor,
            sex=sexes[sex_code].pk,
            birth_date=born,
            birth_date_estimated=estimated,
            identifiers=first,
            reason=DEMO_REASON,
            demonstration=True,
            confirm_duplicates=confirm.get("confirm_duplicates", False),
            confirmation=confirm.get("confirmation", ""),
            **details,
        )
    )
    if wrong:
        mistaken = PatientIdentifier.objects.get(patient_id=patient_id, value=wrong[3])
        _confirmed(
            lambda **confirm: correct_identifier(
                actor=corrector,
                identifier_id=mistaken.pk,
                expected_revision=mistaken.revision,
                value=wrong[4],
                issuer=wrong[2],
                reason="Demonstration seed: the letter O was typed for a zero",
                **confirm,
            )
        )
    if family == DEMO_INACTIVE:
        set_patient_status(
            actor=actor,
            patient_id=patient_id,
            expected_revision=Patient.objects.get(pk=patient_id).revision,
            is_active=False,
            reason="Demonstration seed: recorded twice by mistake",
        )
