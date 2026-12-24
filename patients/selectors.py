"""Reads of patients for pages and for the items built on them (a case's patient picker).

Every staff role finds a patient by its number or by the exact value of an identifier, and reads
the facts shown without the permission: the number, the sex, the age, the status and whether it is
a demonstration record (PatientFacts). Only staff who may see patient information
(core.patient_information.may_view: a laboratory role and the permission) find a patient by
name and date of birth (NamedPatient). An identifier is matched by its whole matching key
(clients.models.identifier_key) among active identifiers, never by a part of it.

The rule for what leaves this app (R01 of its review): an answer `patients` gives another app, a
general helper (a list, a grid), a template or any caller, by a return value or an exception, holds
only the facts its recipient may use: never a Patient, a PatientIdentifier, a PatientCorrection, a
queryset or manager of one, or a marked value, unless the reader holds a laboratory role and the
permission, any confirmation the laboratory asks for covers the read, and the answer carries its
access record. So what the public reads here return is a projection, PatientFacts: a caller cannot
show a marked value by accident, and no marked value is held where nothing needs it. The age is
worked out from the date of birth inside the read; the date itself is not returned. The reads that
show identifying details, the search by name (_find_by_name) and the masked identifiers
(_identifier_rows), are this app's own: the page that shows them holds the reader, decides the
confirmation and notes each read with its answer (patients.views), so no other caller gets them.
patients/tests/test_patients_surface.py walks every public function here, in services and in
history; the boundary gate (test_patient_interfaces_give_only_authorized_facts,
test_patient_pages_give_each_reader_only_its_facts) classifies each new one and every page.

None of the public reads records anything: the page that shows what they found notes it, so a
caller that shows a patient found by an identifier notes it (core.access.note, AccessKind.FOUND,
target its Patient row by `facts.pk`: `Patient(pk=facts.pk)` is enough), as Find a patient does.

For a caller in another app (each checks the reader itself):

- find_patients(user, text, scheme=None) -> FoundPatients: by number or exact identifier, every
  staff role;
- patient_by_number(user, number) -> PatientFacts or None, every staff role;
- offered_patients(user, pks=None) -> a list of the PatientFacts of the active patients a new
  record may name, every staff role; offered_patient(user, pk) -> the PatientFacts of the posted
  choice, or None (a form validates the posted id with it and stores `facts.pk`);
- what a case keeps of its patient (CasePatient) comes from patients.services.hold_case_patient,
  which holds the patient for the case's write.

The age in PatientFacts is the age range for every reader, holders of the permission included
(patients.ages): a clinical age is shown only with a reveal of the date of birth it comes from.
"""

import re
from dataclasses import dataclass

from django.db.models import Q
from django.views.decorators.debug import sensitive_variables

from accounts.roles import require_staff
from clients.models import IdentifierScheme, identifier_key

from .ages import age_text, lab_today
from .models import NUMBER_DIGITS, NUMBER_PREFIX, Patient, PatientIdentifier
from .permissions import require_viewer

# The columns a facts read loads: no marked field but the date of birth, which the age is worked
# out from inside the read and which is not returned.
FACT_COLUMNS = (
    "id",
    "number",
    "sex__name",
    "birth_date",
    "birth_date_estimated",
    "is_demonstration",
    "is_active",
    "revision",
    "created_at",
    "created_by__first_name",
    "created_by__last_name",
    "created_by__username",
)

# A patient number as typed: PT-000123, pt 123, PT000123.
NUMBER_TYPED = re.compile(r"^\s*PT[\s-]?0*([0-9]{1,18})\s*$", re.IGNORECASE)
FOUND_LIMIT = 50
NAME_LIMIT = 25
NAME_MIN = 2


@sensitive_variables()
def offered_schemes():
    """The active patient identifier schemes, by name: what a new identifier may use."""
    return IdentifierScheme.objects.filter(
        kind=IdentifierScheme.Kind.PATIENT, is_active=True
    ).order_by("name", "pk")


@sensitive_variables()
def patient_schemes():
    """Every patient identifier scheme, retired ones included, by name (for filters)."""
    return IdentifierScheme.objects.filter(kind=IdentifierScheme.Kind.PATIENT).order_by(
        "-is_active", "name", "pk"
    )


@sensitive_variables()
def offered_patients(user, pks=None, day=None):
    """The facts (PatientFacts) of the active patients a new record may name, newest first, for
    every staff role; only those of `pks` (ids) when given; the age range on `day` (the
    laboratory's today by default: a case's collection day for a case's move). A page lets a person
    choose by number or identifier (find_patients) and posts the id; offered_patient checks it."""
    require_staff(user)
    found = Patient.objects.filter(is_active=True)
    if pks is not None:
        found = found.filter(pk__in=list(pks))
    return facts_rows(found.order_by("-pk"), day)


@sensitive_variables()
def offered_patient(user, pk, day=None):
    """The facts of the active patient with id `pk` (a whole number), or None: what a form that
    names a patient validates the posted choice against; the age range on `day`. Every staff
    role."""
    require_staff(user)
    if not isinstance(pk, int) or isinstance(pk, bool):
        return None
    found = offered_patients(user, [pk], day)
    return found[0] if found else None


@sensitive_variables()
def number_from(text):
    """The patient number `text` names (PT-000123 however spaced or capitalised), or None."""
    match = NUMBER_TYPED.match(text or "")
    if not match:
        return None
    return f"{NUMBER_PREFIX}{int(match.group(1)):0{NUMBER_DIGITS}d}"


@sensitive_variables()
def facts_rows(queryset, day=None):
    """PatientFacts of each patient of `queryset` (or of a page of one), in its order, read with
    FACT_COLUMNS only, the age on `day` (the laboratory's today by default) as the age range,
    whoever reads it (patients.ages: the clinical age is shown only with a reveal)."""
    day = day or lab_today()
    return [_facts_row(row, day) for row in queryset.values(*FACT_COLUMNS)]


@sensitive_variables()
def _facts_row(row, day):
    creator = " ".join(
        part for part in (row["created_by__first_name"], row["created_by__last_name"]) if part
    ) or (row["created_by__username"] or "")
    return PatientFacts(
        pk=row["id"],
        number=row["number"],
        sex=row["sex__name"] or "",
        age=age_text(row["birth_date"], day, estimated=row["birth_date_estimated"]),
        is_active=row["is_active"],
        is_demonstration=row["is_demonstration"],
        revision=row["revision"],
        created_at=row["created_at"],
        created_by=creator,
    )


@sensitive_variables()
def patient_by_number(user, number, day=None):
    """The facts of the patient whose number `number` names (PatientFacts), or None; the age range
    on `day` (the laboratory's today by default). Every staff role."""
    require_staff(user)
    number = number_from(number)
    if number is None:
        return None
    found = facts_rows(Patient.objects.filter(number=number), day)
    return found[0] if found else None


@dataclass(frozen=True)
class FoundPatients:
    """What a search by number or identifier found, as PatientFacts: the patient with that number,
    if any, and the patients holding the identifier (each found by an identifier is a read the
    page that shows it notes)."""

    by_number: tuple
    by_identifier: tuple
    more: bool = False

    @property
    @sensitive_variables()
    def patients(self):
        seen, found = set(), []
        for patient in (*self.by_number, *self.by_identifier):
            if patient.pk not in seen:
                seen.add(patient.pk)
                found.append(patient)
        return found


@sensitive_variables()
def find_patients(user, text, scheme=None):
    """Patients whose number is `text`, or who hold an active identifier whose matching key is
    `text`'s (of `scheme`, an IdentifierScheme, when given). Every staff role. At most
    FOUND_LIMIT by identifier, newest first."""
    require_staff(user)
    text = text if isinstance(text, str) else ""
    by_number = ()
    number = number_from(text)
    if number is not None and scheme is None:
        by_number = tuple(facts_rows(Patient.objects.filter(number=number)))
    key = identifier_key(text)
    by_identifier = ()
    more = False
    if key:
        holders = PatientIdentifier.objects.filter(value_key=key, is_active=True)
        if scheme is not None:
            holders = holders.filter(scheme=scheme)
        found = facts_rows(
            Patient.objects.filter(pk__in=holders.values("patient_id")).order_by("-pk")[
                : FOUND_LIMIT + 1
            ]
        )
        more = len(found) > FOUND_LIMIT
        by_identifier = tuple(found[:FOUND_LIMIT])
    return FoundPatients(by_number, by_identifier, more)


@sensitive_variables()
def _find_by_name(user, family_name, given_names="", birth_date=None):
    """(NamedPatient tuple, more): patients whose family name begins with `family_name`, or whose
    other names hold it (letter case aside), narrowed by given names that begin with `given_names`
    and by the exact date of birth, at most NAME_LIMIT, by name. Only for staff who may see patient
    information: showing them is a reveal of each, which the page notes."""
    require_viewer(user)
    family_name = (family_name or "").strip()
    if len(family_name) < NAME_MIN:
        return [], False  # the form asks for more
    found = Patient.objects.select_related("sex", "created_by").filter(
        Q(family_name__istartswith=family_name) | Q(other_names__icontains=family_name)
    )
    given_names = (given_names or "").strip()
    if given_names:
        found = found.filter(given_names__istartswith=given_names)
    if birth_date is not None:
        found = found.filter(birth_date=birth_date)
    found = list(found.order_by("family_name", "given_names", "pk")[: NAME_LIMIT + 1])
    day = lab_today()
    named = tuple(
        NamedPatient(
            facts=facts(patient, day),
            name=", ".join(part for part in (patient.family_name, patient.given_names) if part),
            other_names=patient.other_names,
            birth_date=patient.birth_date,
            birth_date_estimated=patient.birth_date_estimated,
        )
        for patient in found[:NAME_LIMIT]
    )
    return named, len(found) > NAME_LIMIT


@dataclass(frozen=True)
class PatientFacts:
    """What every staff role sees of a patient: no name, date of birth, address, phone or
    identifier. Pages give templates this, never the patient, so a template cannot show a marked
    value by accident. `age` is the age range (patients.ages), for every reader: a clinical age is
    shown only with a reveal of the date of birth; "" when no date of birth is recorded."""

    pk: int
    number: str
    sex: str
    age: str
    is_active: bool
    is_demonstration: bool
    revision: int
    created_at: object
    created_by: str

    @property
    @sensitive_variables()
    def age_text(self):
        return self.age or "Not recorded"


@dataclass(frozen=True, repr=False)
class NamedPatient:
    """A patient a search by name found, for a holder of the permission: its facts, and the name
    and date of birth the search matched (a reveal). Its repr names the patient by number only."""

    facts: PatientFacts
    name: str
    other_names: str
    birth_date: object
    birth_date_estimated: bool

    @sensitive_variables()
    def __repr__(self):
        return f"NamedPatient({self.facts.number})"


@dataclass(frozen=True)
class IdentifierFacts:
    """What a change of an identifier returns: its id, its patient's id, its scheme, status and
    revision. Never its value, issuer or masked value."""

    pk: int
    patient: int
    scheme: str
    scheme_id: int
    is_active: bool
    revision: int


@sensitive_variables()
def facts(patient, day=None):
    """The unmarked facts of `patient` (its sex value as read with it), the age on `day` as
    facts_rows gives it: the age range."""
    creator = patient.created_by
    return PatientFacts(
        pk=patient.pk,
        number=patient.number,
        sex=patient.sex.name if patient.sex_id else "",
        age=age_text(
            patient.birth_date,
            day or lab_today(),
            estimated=patient.birth_date_estimated,
        ),
        is_active=patient.is_active,
        is_demonstration=patient.is_demonstration,
        revision=patient.revision,
        created_at=patient.created_at,
        created_by=(creator.get_full_name() or creator.get_username()) if creator else "",
    )


@dataclass(frozen=True)
class RecordedDetails:
    """For staff who may see patient information: which identifying details are recorded, so the
    page offers a Reveal for each, without their values."""

    name: bool
    other_names: bool
    birth_date: bool
    birth_date_estimated: bool
    address: bool
    phone: bool


@sensitive_variables()
def recorded_details(user, pk):
    """Which identifying details of patient `pk` are recorded (RecordedDetails, flags only), for a
    reader who may see patient information: the page offers a Reveal for each."""
    require_viewer(user)
    return recorded(Patient.objects.get(pk=pk))


@sensitive_variables()
def recorded(patient):
    return RecordedDetails(
        name=bool(patient.family_name or patient.given_names),
        other_names=bool(patient.other_names),
        birth_date=patient.birth_date is not None,
        birth_date_estimated=patient.birth_date_estimated,
        address=bool(patient.address_lines()),
        phone=bool(patient.phone),
    )


@dataclass(frozen=True, repr=False)
class IdentifierRow:
    """An identifier as a holder of the permission sees it before revealing it: the scheme, the
    issuer, the external system it comes from ("" for none) and the masked value."""

    pk: int
    scheme: str
    scheme_active: bool
    issuer: str
    system: str
    system_active: bool
    masked: str
    is_active: bool
    revision: int
    created_at: object
    created_by: str

    @property
    @sensitive_variables()
    def cell(self):
        """The id of the page cell its reveal fills."""
        return f"identifier-{self.pk}"

    @sensitive_variables()
    def __repr__(self):
        return f"IdentifierRow({self.pk}, {self.scheme})"


@sensitive_variables()
def _identifier_rows(user, pk):
    """The identifiers of patient `pk` as a holder of the permission sees them before revealing
    them (IdentifierRow: scheme, issuer, system, masked value), active first. A part of each
    value is shown, so only for a reader who may see patient information."""
    require_viewer(user)
    rows = []
    for identifier in (
        PatientIdentifier.objects.filter(patient_id=pk)
        .select_related("scheme", "system", "created_by")
        .order_by("-is_active", "scheme__name", "pk")
    ):
        creator = identifier.created_by
        rows.append(
            IdentifierRow(
                pk=identifier.pk,
                scheme=identifier.scheme.name,
                scheme_active=identifier.scheme.is_active,
                issuer=identifier.issuer,
                system=identifier.system.name if identifier.system else "",
                system_active=identifier.system is None or identifier.system.is_active,
                masked=identifier.masked,
                is_active=identifier.is_active,
                revision=identifier.revision,
                created_at=identifier.created_at,
                created_by=(creator.get_full_name() or creator.get_username()) if creator else "",
            )
        )
    return rows


@dataclass(frozen=True)
class CasePatient:
    """A held patient's identity, revision, sex and displayable age facts for accession."""

    pk: int
    number: str
    revision: int
    sex_id: int
    sex: str
    age_range_upper_years: int | None
    age_estimated: bool
    is_demonstration: bool = False


# --- Possible duplicates (patients.views.patient_duplicates) ------------------------------------


@dataclass(frozen=True)
class DuplicateGroup:
    """Patient records that may be one person: they share an active identifier (`basis`
    "identifier", `scheme` the scheme's name, never the value) or have the same name and date of
    birth (`basis` "name"). `patients` are PatientFacts, oldest record first."""

    basis: str
    scheme: str
    patients: tuple


@sensitive_variables()
def possible_duplicates(user, *, basis="", page=1, per_page=25, descending=False):
    """One page of complete groups. Match keys stay in the database, including in the union.

    An identifier matches by scheme, issuer and whole normalized value, whatever external system
    either names: a number recorded once with its system and once without is still found. Names
    require a family name and date of birth, with exact family and given names ignoring case and
    outer spaces.
    Inactive records are eligible, merged ones are not. Separate demonstration and real records.
    """
    from django.contrib.postgres.aggregates import ArrayAgg
    from django.core.paginator import Paginator
    from django.db.models import BigIntegerField, Count, F, Min, Value
    from django.db.models.functions import Lower, Trim

    from core.lists import presented_page_of

    require_viewer(user)
    shared = (
        PatientIdentifier.objects.filter(is_active=True, patient__merged_into__isnull=True)
        .values("scheme_id", "issuer_key", "value_key", "patient__is_demonstration")
        .annotate(
            scheme_key=F("scheme_id"),
            holders=ArrayAgg("patient_id", distinct=True, order_by="patient_id"),
            count=Count("patient_id", distinct=True),
            first=Min("patient_id"),
            origin=Min("pk"),
        )
        .filter(count__gt=1)
        .order_by()
        .values_list("first", "scheme_key", "origin", "holders")
    )
    named = (
        Patient.objects.filter(merged_into__isnull=True, birth_date__isnull=False)
        .annotate(family=Lower(Trim("family_name")), given=Lower(Trim("given_names")))
        .exclude(family="")
        .values("family", "given", "birth_date", "is_demonstration")
        .annotate(
            scheme_key=Value(None, output_field=BigIntegerField()),
            holders=ArrayAgg("pk", order_by="pk"),
            count=Count("pk"),
            first=Min("pk"),
            origin=Min("pk"),
        )
        .filter(count__gt=1)
        .order_by()
        .values_list("first", "scheme_key", "origin", "holders")
    )
    matches = {"identifier": shared, "name": named, "": shared.union(named, all=True)}[basis]
    ordered = matches.order_by("-first" if descending else "first", "scheme_key", "origin")
    current = Paginator(ordered, per_page).get_page(page)
    groups = list(current.object_list)
    ids = {pk for _, _, _, holders in groups for pk in holders}
    facts = {row.pk: row for row in facts_rows(Patient.objects.filter(pk__in=ids))}
    schemes = dict(
        IdentifierScheme.objects.filter(
            pk__in={scheme for _, scheme, _, _ in groups if scheme}
        ).values_list("pk", "name")
    )
    rows = [
        DuplicateGroup(
            basis="identifier" if scheme_id else "name",
            scheme=schemes.get(scheme_id, ""),
            patients=tuple(facts[pk] for pk in holders),
        )
        for _, scheme_id, _, holders in groups
    ]
    return presented_page_of(
        rows, number=current.number, count=current.paginator.count, per_page=per_page
    )
