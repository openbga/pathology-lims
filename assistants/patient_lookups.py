"""Patient identity: find one patient by patient number or by the exact value of an identifier
(find_patient), and one identifying detail of one case's patient to a call (read_case_patient).

It names the patient, so it reaches only a connection the person approved for case work and patient
identity, through a registered assistant the laboratory switched both on for (assistants.registry),
and only an account that may see patient information (core.patient_information.may_view: a
laboratory role and "Can view patient information", within its end date), checked as the account
is held for the call. Emergency access never applies through an assistant.

Each call is a reveal on the terms of the patient's page (patients.views.patient_reveal and
identifier_reveal): one detail asked for by name, the same columns and the same lines; the case
must be one the person may open (cases.selectors.case_records, a cancelled one too, as its page
reveals the name). The laboratory's confirmation before the first reveal of a session
(core.reveal_confirmation) is the one the person gave when approving the connection. Each value sent
is recorded before the answer is built, in the call's transaction, marked with the assistant's
connection (core.access.record_assistant_read): the reveal of the patient, or of each identifier,
as the page records it, and the case as a read of it. A detail with nothing recorded sends no
value and records no reveal, as the page offers no reveal for it. The call's own record names no
value (assistants.models.Activity).

A search is on the terms of Find a patient (patients.views.patient_find, patients.selectors.
find_patients): a patient number, or an identifier's whole value compared by its key, of one scheme
when one is named, never a name. A patient number that names a patient is answered by number
alone; naming a scheme searches only identifiers. It answers for one patient: where an identifier
matches more than one, it sends and records nothing and points to the page. The patient found is
answered with what the patient's page shows every staff role (patients.selectors.PatientFacts)
and, for an identifier, which schemes matched: the value itself is what the assistant sent. Each
match is an access record before the answer is built: a match by number as the patient's page
records it (a read of the patient), a match by identifier as Find a patient records it (found by an
identifier).

Not here: the clinical age at collection, a container's label, and several patients in one answer
(docs/roadmap.md).
"""

from django.core.exceptions import PermissionDenied

from cases.models import Case
from cases.selectors import case_facts, case_records
from core.access import record_assistant_read
from core.models import AccessKind
from core.patient_information import may_view

from .case_lookups import NOT_FOUND, NUMBER
from .models import Disclosure
from .schema import NESTED_LIMIT, PAGE_SIZE, Field, Refusal, Result, Tool

CASE = Disclosure.CASE_WORK
IDENTITY = Disclosure.PATIENT_IDENTITY
IDENTIFIERS = "identifiers"
# The detail asked for, by its name here and on the patient's page (patients.views.DETAILS).
DETAILS = {
    "name": "name",
    "other_names": "other-names",
    "birth_date": "birth-date",
    "address": "address",
    "phone": "phone",
}
TOO_MANY = f"This patient has more than {NESTED_LIMIT} identifiers. Open the patient's page."
NO_PATIENT = (
    "No patient has this patient number or identifier. Check the value: part of a value finds "
    "nothing, and a name is never searched."
)
SEVERAL = (
    "More than one patient holds an identifier with this value. Name the identifier's scheme, or "
    "use Find a patient in the application."
)
NO_SCHEME = "No patient identifier scheme has this code or name."


def _arguments():
    return {
        "case_number": NUMBER,
        "detail": {
            "type": "string",
            "maxLength": 20,
            "enum": [*DETAILS, IDENTIFIERS],
            "description": "The one detail to reveal: name, other_names, birth_date (with the "
            "age today), address, phone, or identifiers (the patient's active identifiers).",
        },
    }


def _find_arguments():
    from patients.models import IDENTIFIER_MAX

    return {
        "value": {
            "type": "string",
            "maxLength": IDENTIFIER_MAX,
            "description": "A patient number such as PT-000123, or the whole value of one of the "
            "patient's identifiers. Spaces, hyphens and letter case do not matter; part of a value "
            "finds nothing. Never a name.",
        },
        "scheme": {
            "type": "string",
            "maxLength": 120,
            "description": "Only identifiers of this patient identifier scheme, by its code or "
            "its name; a patient number then matches nothing. Without it, a value that is a "
            "patient's number finds that patient by number only.",
        },
    }


def _scheme(text):
    from clients.models import IdentifierScheme

    # Retired schemes too, as the page's choice lists them; a code before a name.
    schemes = IdentifierScheme.objects.filter(kind=IdentifierScheme.Kind.PATIENT)
    text = text.strip()
    scheme = schemes.filter(code=text.upper()).first() or schemes.filter(name__iexact=text).first()
    if scheme is None:
        raise Refusal(NO_SCHEME)
    return scheme


def _find(context, arguments):
    from clients.models import identifier_key
    from patients.models import Patient, PatientIdentifier
    from patients.selectors import find_patients

    user = context.user  # as held for the call (assistants.authorization.authorize_call)
    if not may_view(user):
        raise PermissionDenied
    named = arguments.get("scheme", "").strip()
    scheme = _scheme(named) if named else None  # blank is any scheme, as on the page
    found = find_patients(user, arguments["value"], scheme)
    # A patient number that names a patient wins: identifiers are then searched by naming a scheme
    # (which matches no number), so a number is never hidden by another patient's identifier.
    patients = found.by_number or found.by_identifier
    if len(patients) > 1 or (not found.by_number and found.more):
        raise Refusal(SEVERAL)
    if not patients:
        raise Refusal(NO_PATIENT)
    patient = patients[0]
    by_number = bool(found.by_number)
    schemes = []
    if not by_number:
        # The schemes and whether an identifier still matches, from one reading.
        matched = PatientIdentifier.objects.filter(
            patient_id=patient.pk, value_key=identifier_key(arguments["value"]), is_active=True
        )
        if scheme is not None:
            matched = matched.filter(scheme=scheme)
        schemes = sorted(set(matched.values_list("scheme__name", flat=True)))[:PAGE_SIZE]
        if not schemes:
            raise Refusal(NO_PATIENT)
    by_identifier = bool(schemes)
    # Recorded before the answer is built, in the call's transaction (the module's docstring).
    if by_number:
        record_assistant_read(
            AccessKind.RECORD,
            target=Patient(pk=patient.pk),
            account=user,
            connection_id=context.connection_id,
        )
    if by_identifier:
        record_assistant_read(
            AccessKind.FOUND,
            target=Patient(pk=patient.pk),
            account=user,
            connection_id=context.connection_id,
        )
    return Result(
        {
            "patient_number": patient.number,
            "demonstration": patient.is_demonstration,
            "sex": patient.sex,
            "age_range": patient.age,
            "active": patient.is_active,
            "by_number": by_number,
            "schemes": schemes,
            "url": context.url("patients:detail", patient.pk),
        }
    )


def _identifiers(patient_pk):
    from patients.models import PatientIdentifier

    rows = list(
        PatientIdentifier.objects.filter(patient_id=patient_pk, is_active=True)
        .select_related("scheme")
        .order_by("scheme__name", "pk")[: NESTED_LIMIT + 1]
    )
    if len(rows) > NESTED_LIMIT:
        raise Refusal(TOO_MANY)
    return rows


def _reveal(context, arguments):
    from patients.models import Patient
    from patients.views import DETAIL_COLUMNS
    from patients.views import DETAILS as PAGE_DETAILS

    user = context.user  # as held for the call (assistants.authorization.authorize_call)
    if not may_view(user):
        raise PermissionDenied
    pk = (
        Case.objects.filter(pk__in=case_records(user), number=arguments["case_number"].upper())
        .values_list("pk", flat=True)
        .first()
    )
    facts = case_facts(user, pk, records=True) if pk else None
    if facts is None:
        raise Refusal(NOT_FOUND)
    patient_pk = facts.patient_pk
    detail = arguments["detail"]
    lines, identifiers = [], []
    if detail == IDENTIFIERS:
        label = "Identifiers"
        identifiers = _identifiers(patient_pk)
    else:
        page_detail = DETAILS[detail]
        label, read = PAGE_DETAILS[page_detail]
        # Only the columns the detail shows are read, as on the patient's page.
        patient = Patient.objects.only(*DETAIL_COLUMNS[page_detail]).get(pk=patient_pk)
        lines = [line for line in read(patient) if line]
    # Recorded before the answer is built, in the call's transaction (the module's docstring).
    record_assistant_read(
        AccessKind.RECORD,
        target=Case(pk=pk),
        account=user,
        connection_id=context.connection_id,
        patient_id=patient_pk,
    )
    if detail == IDENTIFIERS:
        for identifier in identifiers:
            record_assistant_read(
                AccessKind.REVEALED,
                target=identifier,
                account=user,
                connection_id=context.connection_id,
                patient_id=patient_pk,
            )
    elif lines:
        record_assistant_read(
            AccessKind.REVEALED,
            target=Patient(pk=patient_pk),
            account=user,
            connection_id=context.connection_id,
        )
    return Result(
        {
            "number": facts.number,
            "demonstration": facts.patient_is_demonstration,
            "patient_number": facts.patient_number,
            "detail": label,
            "lines": lines,
            "identifiers": [
                {
                    "scheme": identifier.scheme.name,
                    "issuer": identifier.issuer,
                    "value": identifier.value,
                }
                for identifier in identifiers
            ],
            "url": context.url("patients:detail", patient_pk),
        }
    )


TOOLS = (
    Tool(
        "find_patient",
        "Find a patient by number or identifier",
        "Find one patient by a patient number or by the whole value of one of the patient's "
        "identifiers, optionally of one identifier scheme; never by a name. A patient number "
        "finds that patient by number unless a scheme is named. Returns the patient number, sex, "
        "age range, whether active and which identifier schemes matched, or refuses when more "
        "than one patient holds the identifier. Only for an account that holds Can view patient "
        "information. Patient information; the patient found is recorded as a read, or as found "
        "by an identifier.",
        _find_arguments,
        {
            "patient_number": Field("Patient number", CASE),
            "demonstration": Field("Demonstration patient", CASE, "boolean"),
            "sex": Field("Sex", CASE),
            "age_range": Field("Age range", CASE),
            "active": Field("Active", CASE, "boolean"),
            "by_number": Field("Matched by patient number", CASE, "boolean"),
            "schemes": Field("Identifier schemes matched", IDENTITY, many=True),
            "url": Field("Patient's page in the application", CASE),
        },
        _find,
        required=("value",),
        case_work=True,
        patient_identity=True,
        allowed=may_view,
    ),
    Tool(
        "read_case_patient",
        "Reveal a detail of a case's patient",
        "Reveal one identifying detail of the patient of one case, by the case number and the "
        "detail's name: the name, other names, date of birth with the age today, address, phone, "
        "or the active identifiers. One detail of one patient at a time, never in a list. Only for "
        "an account that holds Can view patient information. Patient information; each detail "
        "revealed is recorded as a reveal of the patient, and the case as a read of it.",
        _arguments,
        {
            "number": Field("Case number", CASE),
            "demonstration": Field("Demonstration patient", CASE, "boolean"),
            "patient_number": Field("Patient number", CASE),
            "detail": Field("Detail", CASE),
            "lines": Field("Detail as the patient's page shows it", IDENTITY, many=True),
            "identifiers": Field(
                "Identifiers",
                IDENTITY,
                "rows",
                fields={
                    "scheme": Field("Scheme", IDENTITY),
                    "issuer": Field("Issuer", IDENTITY),
                    "value": Field("Value", IDENTITY),
                },
            ),
            "url": Field("Patient's page in the application", CASE),
        },
        _reveal,
        required=("case_number", "detail"),
        case_work=True,
        patient_identity=True,
        allowed=may_view,
    ),
)
