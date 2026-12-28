"""The frozen content of a report version: the document a sign-out signs, renders and keeps
(reports.services), and the one the sign page previews (reports.selectors.preview_content), built
by the same function from the same rows.

The rows. `build` reads the case and the rows it names: the laboratory (its name and the address
where the work was done), the patient (number, names, demonstration mark) with its first active
identifier and that identifier's scheme, the client organization and its site, the ordering
clinician, the case's parts with their grossing, and the case's diagnosis drafts in force with the
parts each covers. The sex and the clinical age are the case's own copies, taken at accession. A
sign-out holds the rows outside the case tree with `hold_sources`, in the lock order of case work
(cases.services): the patients' identifier lock in shared mode (every change of which identifiers
a patient holds takes it exclusively, so none is under way while the sign-out reads them, and
each waits for it), then FOR SHARE the identifier schemes by id, the patient, its active
identifiers by id, the ordering and copy organizations, sites, clinicians and affiliations by id,
then the laboratory. It reads the patient's identifiers after taking the identifier lock,
then locks the case tree and builds from the rows it holds.

What the page showed (`sources_claim`, `signer_claim`). Every source of a printed value outside the
case tree is named in the sign page's claim by a marker that every change of it moves forward and
nothing moves back: the patient, every one of its identifiers (active or not) and their schemes,
the client organization, its site, the clinician (each its `revision`), the laboratory's profile
(its row version, PostgreSQL's `xmin`: every write of the row, by any path, makes a later one), and
the signer's account (how many of its history entries can have changed the printed name: the
history only grows). The claim includes each addition and withdrawal of a copy and the directory
revisions of every active designation. A change made and undone still moves the marker.

The document (FORMAT). Keys are sorted and the JSON has no spaces (`canonical`), so the same rows
always give the same text and the same checksum. It holds the version (number, sequence, kind),
the laboratory, the case (number, collection date and time, receipt, clinical history), the
patient (number, family and given names, one identifier, sex, clinical age), the client and site,
the clinician, the parts (letter, site, side, gross description and, when present, specimen
condition and disposition with the decision) and the diagnoses (the parts
each covers, the diagnosis, microscopic description and comment), and the demonstration marks of
the case and the patient. Dates are ISO: a day as YYYY-MM-DD, a time of day as HH:MM:SS, an
instant (the receipt, the signing) in the laboratory's time zone when the content is built, with
its offset and microseconds (`local_instant`: 2026-12-10T09:05:00.000000-05:00), so the content
records the local time its PDF prints and the instant both. `laboratory_display` shows any of them
as recorded, with no format of one country: a frozen version reads the same whatever the zone is
when it is shown again. `signed` adds the signature (the signer and the signing time):
the body is the document without it, and `seen_claim`, a keyed digest of the body, is the claim
the sign page carries and the sign-out compares (`seen`). On the cytology workflow, the body
also includes the screened preparation roster and adequacy of each active part. The original
signature records the review of that roster. Each later issue keeps that review and any
explicitly signed corrections to adequacy. A clinical case's body has no diagnoses: it includes the
reviewed results of its tests (reports.clinical_release).

Later versions name the exact target but take shared fields from the original or the latest
amendment. An addendum attributes those fields to their source and signs its own addition.
An amendment keeps any addition on the target with its own attribution. Neither nests a previous
document or looks up current patient or directory details. Each issue takes a fresh call log
from the case, if enabled. A previous issue's section is never a source of shared findings.

Remote reviews (`remote_reviews`). A signer who reviewed the report away from the laboratory names
the remote site (reports.remote_sites). `signed` adds it to the issue with the site's code. A later
issue also lists those named on the versions it builds on: its source and, for an amendment, the
version it replaces. That can include the review of an addendum whose own text it does not repeat.
An issue without any has no such section.

Patient information. The document holds the patient's identity: it is a medical record, kept as
the version's content (marked as patient information, reports.apps) and shown only to readers
reports.selectors allows. Nothing here logs or audits it, and every function that holds it keeps
its variables out of error reports.
"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta

from django.db import connection
from django.db.models import F
from django.db.models.expressions import RawSQL
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from cases.days import laboratory_zone
from cases.models import Case, Laterality, Part
from catalog.models import CaseKind, SpecimenType
from clients.models import Client, ClientSite, Clinician, IdentifierScheme
from consultations import material, reporting
from core.concurrency import one_reading
from core.models import CallLogPlacement, Lab, SignOffMeaning
from histology.models import Grossing
from intraoperative import reporting as operative
from jobs.locks import share_lock
from patients.models import Patient, PatientIdentifier
from patients.services import IDENTIFIERS_LOCK
from requisitions.models import Decision, Outcome
from signout import marker_projection
from signout.models import Diagnosis, DiagnosisPart

from . import call_selectors, clinical_release, copies, cytology
from . import gynecology as gynecologic
from .call_models import CallMethod
from .models import REFERRAL_SUMMARY, VersionKind, version_number

FORMAT = "pl.report/1"
ISSUE_FIELDS = frozenset(
    {"version", "signature", "addition", "amendment", "call_log", "remote_reviews"}
)
SIGNATURE_MEANINGS = {
    VersionKind.ORIGINAL: SignOffMeaning.SIGNED_OUT,
    VersionKind.ADDENDUM: SignOffMeaning.ADDENDUM_SIGNED,
    VersionKind.AMENDMENT: SignOffMeaning.AMENDMENT_SIGNED,
}


@dataclass(frozen=True)
class Sources:
    """The rows outside the case tree that a case's content names, by id."""

    patient_id: int
    client_id: int
    site_id: int | None
    clinician_id: int | None
    affiliation_id: int | None
    # The patient's active identifiers and their schemes, read under the identifier lock.
    identifier_ids: tuple
    scheme_ids: tuple
    copy_rows: tuple

    def same_case_rows(self, other):
        """Whether the case and all its copies still name the rows that were locked."""
        return self == other


def _case_rows(case_id, *extra):
    return (
        Case.objects.filter(pk=case_id)
        .values_list(
            "patient_id",
            "client_id",
            "site_id",
            "ordering_clinician_id",
            reporting.affiliation(),
            *extra,
        )
        .first()
    )


def _identifiers(patient_id):
    """(id, scheme id) of the patient's active identifiers, by id."""
    return list(
        PatientIdentifier.objects.filter(patient_id=patient_id, is_active=True)
        .order_by("pk")
        .values_list("pk", "scheme_id")
    )


def sources_of(case_id):
    """The Sources of case `case_id` as they stand now (no lock), or None for no such case."""
    row = _case_rows(case_id)
    if row is None:
        return None
    patient_id, client_id, site_id, clinician_id, affiliation_id = row
    held = _identifiers(patient_id)
    return Sources(
        patient_id=patient_id,
        client_id=client_id,
        site_id=site_id,
        clinician_id=clinician_id,
        affiliation_id=affiliation_id,
        identifier_ids=tuple(pk for pk, _ in held),
        scheme_ids=tuple(sorted({scheme for _, scheme in held})),
        copy_rows=copies.references(case_id),
    )


def _hold_identifier_lock():
    """The patients' identifier lock (patients' services take it exclusively to change who holds
    an identifier), in shared mode, until the transaction ends."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", list(IDENTIFIERS_LOCK))


def hold_sources(case_id, *, conversations=()):
    """Inside the sign-out's transaction, before the case lock: hold, in the lock order of case
    work, the rows outside the case tree that the content of case `case_id` names (the module
    docstring). The identifier lock is taken first and the patient's active identifiers are read
    under it, so the set the report chooses from is the one committed and none changes until the
    sign-out commits; a correction of the patient or a change of the organization, site,
    clinician, scheme or laboratory waits for the sign-out too. Returns the Sources read, or None
    for no such case. The caller reads the case's references again under the case lock and refuses
    when the case names other rows by then."""
    if not connection.in_atomic_block:
        raise RuntimeError("A sign-out holds its sources within its transaction.")
    row = _case_rows(case_id)
    if row is None:
        return None
    patient_id, client_id, site_id, clinician_id, affiliation_id = row
    _hold_identifier_lock()
    held = _identifiers(patient_id)  # a new statement, after the lock: what is committed
    found = Sources(
        patient_id=patient_id,
        client_id=client_id,
        site_id=site_id,
        clinician_id=clinician_id,
        affiliation_id=affiliation_id,
        identifier_ids=tuple(pk for pk, _ in held),
        scheme_ids=tuple(sorted({scheme for _, scheme in held})),
        copy_rows=copies.references(case_id),
    )
    share_lock(IdentifierScheme, found.scheme_ids)
    share_lock(Patient, [found.patient_id])
    share_lock(PatientIdentifier, found.identifier_ids)
    copies.hold_directory(row[1:], (*found.copy_rows, *conversations))
    share_lock(SpecimenType, clinical_release.specimen_types(case_id))
    share_lock(Lab, [1])
    return found


def hold_copy_sources(case_id, choice):
    """For an addition or withdrawal: hold the patient and directory ahead of Case.
    Return the rows to recheck once the case itself has been locked."""
    row = _case_rows(case_id)
    if row is None:
        raise Case.DoesNotExist
    selections = copies.references(case_id)
    share_lock(Patient, [row[0]])
    copies.hold_directory(row[1:], selections, choice)
    return row, selections


def copy_sources(case_id):
    return _case_rows(case_id), copies.references(case_id)


def _revision(model, pk):
    if pk is None:
        return None
    found = model.objects.filter(pk=pk).values_list("revision", flat=True).first()
    return [pk, found]


def laboratory_version():
    """The laboratory profile row's version (PostgreSQL's xmin, as a number), or None for no
    profile: every write of the row makes a new one, so a change undone is still a change."""
    return (
        Lab.objects.filter(pk=1)
        .annotate(row_version=RawSQL('("core_lab"."xmin")::text::bigint', ()))
        .values_list("row_version", flat=True)
        .first()
    )


def directory_revisions(case_id, *, calls=None, markers=None, reader=None):
    """The revisions of every row outside the case tree that case `case_id`'s report prints from
    (the module docstring), read now: under the sign-out's locks, or in the sign page's reading.
    None for no such case."""
    row = _case_rows(case_id, operative.has_history())
    if row is None:
        return None
    patient_id, client_id, site_id, clinician_id, affiliation_id, intraoperative = row
    # Every identifier the patient has, active or not, with its revision: one added and then
    # deactivated, or reactivated and deactivated again, is a change, though the active ones read
    # the same again.
    identifiers = list(
        PatientIdentifier.objects.filter(patient_id=patient_id)
        .order_by("pk")
        .values_list("pk", "revision", "scheme_id")
    )
    schemes = sorted({scheme for _, _, scheme in identifiers})
    if markers is None:
        markers = marker_projection.project(case_id)
    return {
        "patient": _revision(Patient, patient_id),
        "identifiers": [[pk, revision] for pk, revision, _ in identifiers],
        "schemes": [
            list(pair)
            for pair in IdentifierScheme.objects.filter(pk__in=schemes)
            .order_by("pk")
            .values_list("pk", "revision")
        ],
        "client": _revision(Client, client_id),
        "site": _revision(ClientSite, site_id),
        "clinician": _revision(Clinician, clinician_id),
        "laboratory": laboratory_version(),
        **({"marker_revision": markers.revision} if markers.revision else {}),
        **({"call_log": calls.evidence} if calls is not None else {}),
        **(
            {"specimen_types": types} if (types := clinical_release.type_revisions(case_id)) else {}
        ),
        "copies": copies.revisions(case_id),
        **cytology.material_history(case_id),
        **({"consultation": reporting.evidence(reader, case_id)} if affiliation_id else {}),
        **({"intraoperative": operative.evidence(case_id)} if intraoperative else {}),
    }


# --- Dates --------------------------------------------------------------------------------------


def iso_instant(moment):
    """An aware instant in UTC, with microseconds: as an audit event records it."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


# The one form of an instant the document stores: exactly what local_instant writes (an aware
# datetime's isoformat with microseconds). The date (month 01-12, day 01-31), T, the time with hour
# 00-23, minute and second 00-59 and six decimals, then the offset +HH:MM or -HH:MM (hour 00-23,
# minute 00-59) with :SS after it only where the zone's history has seconds (Africa/Monrovia until
# 1972: -00:44:30). Never a space, a lower-case t, Z, no offset, an offset without a colon,
# another precision, 24:00 or a leap second. Reports migration 0004 checks the same text (its own
# copy: a migration imports no application code; reports/tests hold the two to the same text).
INSTANT_FORM = (
    "^(?!0000)[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
    "T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9][.][0-9]{6}"
    "[+-]([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?$"
)


def local_instant(moment):
    """An aware instant as the document stores it: in the laboratory's time zone now
    (settings.TIME_ZONE, cases.days), with its offset and microseconds, in INSTANT_FORM."""
    text = moment.astimezone(laboratory_zone()).isoformat(timespec="microseconds")
    if not re.fullmatch(INSTANT_FORM, text):
        raise ValueError("An instant the document cannot store in its one form.")
    return text


def _offset_text(offset):
    """An offset from UTC as recorded: +05:45, -03:30, and its seconds where it has them
    (-00:44:30)."""
    seconds = int(offset.total_seconds())
    sign = "-" if seconds < 0 else "+"
    hours, rest = divmod(abs(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    shown = f"{sign}{hours:02d}:{minutes:02d}"
    return f"{shown}:{seconds:02d}" if seconds else shown


def laboratory_display(value):
    """A date, time or instant of the document (ISO text) as a report shows it, as the document
    recorded it: a day as 2026-12-10, a time of day as 14:05, an instant as 2026-12-10 09:05
    (UTC-05:00) in the offset it was recorded with (local_instant, seconds included where it has
    them: UTC-00:44:30), read from the parsed offset, never converted to the zone in force when it
    is shown. The offset is shown, so two instants in a repeated hour never read the same. "" for
    none."""
    if not value:
        return ""
    if "T" in value:
        recorded = datetime.fromisoformat(value)
        return f"{recorded:%Y-%m-%d %H:%M} (UTC{_offset_text(recorded.utcoffset())})"
    if ":" in value:
        return time.fromisoformat(value).strftime("%H:%M")
    return date.fromisoformat(value).isoformat()


# --- Each issue's own call log ------------------------------------------------------------------


@dataclass(frozen=True, repr=False)
class CallLog:
    """The section to sign and, separately, the history markers behind this review."""

    section: dict | None
    evidence: tuple
    recorded_at: datetime | None


@one_reading()
@sensitive_variables()
def call_log_for(case_id, *, readable=True):
    """Inside an authorized report reading or under the laboratory and case locks.

    An assistant may see diagnosis drafts without access to the case log. Such a
    preview contains neither the conversations nor evidence a signer could use.
    Even when printing is off, an eligible signer's review binds the ledger head.
    """
    if not readable:
        return CallLog(None, (), None)
    placement, revision = Lab.objects.values_list("call_log_placement", "call_log_revision").get(
        pk=1
    )
    if placement == CallLogPlacement.OFF:
        sequence, recorded = call_selectors._head(case_id)
        return CallLog(None, (placement, revision, sequence), recorded)
    calls = call_selectors.printable_calls(case_id)
    entries = [
        {**entry, "occurred_at": local_instant(entry["occurred_at"])} for entry in calls.entries
    ]
    section = {"placement": placement, "entries": entries} if entries else None
    return CallLog(section, (placement, revision, calls.sequence), calls.recorded_at)


def call_log_html_time(instant):
    """Give HTML a millisecond timestamp with a whole-minute offset."""
    if instant.utcoffset() % timedelta(minutes=1):
        instant = instant.astimezone(UTC)
    return instant.isoformat(timespec="milliseconds")


@sensitive_variables()
def display_call_log(section):
    """Give reviewers and document readers the same names, wording and recorded offset."""
    if not section:
        return None
    entries = []
    for entry in section["entries"]:
        at = datetime.fromisoformat(entry["occurred_at"])
        reading = at.replace(tzinfo=None).isoformat(sep=" ")
        entries.append(
            {
                **entry,
                "occurred_display": f"{reading} (UTC{_offset_text(at.utcoffset())})",
                "occurred_datetime": call_log_html_time(at),
                "method_label": CallMethod(entry["method"]).label,
                "read_back_label": "Yes" if entry["read_back"] else "No",
            }
        )
    return {
        "placement": section["placement"],
        "placement_label": CallLogPlacement(section["placement"]).label,
        "entries": entries,
    }


@sensitive_variables()
def shared_fields(source):
    return {key: value for key, value in source.items() if key not in ISSUE_FIELDS}


def _remote_reviews(*documents):
    """The remote reviews these earlier issues list, once each, oldest first."""
    found = {
        entry["sequence"]: entry
        for document in documents
        for entry in document.get("remote_reviews", ())
    }
    return {"remote_reviews": [found[key] for key in sorted(found)]} if found else {}


# --- The document -------------------------------------------------------------------------------


def canonical(document):
    """The document as the exact text that is signed and stored."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checksum(text):
    return hashlib.sha256(text.encode()).hexdigest()


SEEN_SALT = "reports.sign_out.seen"


@sensitive_variables()
def seen_claim(document):
    """The sign page's claim of what it showed (`seen`): a keyed digest (the deployment's
    SECRET_KEY, Django's salted_hmac with SHA-256) of the document without its signature, built
    here for the page and again under the sign-out's locks. Not the bare checksum: the document
    holds the patient's name, identifier and age, and a plain SHA-256 of it lets someone who
    already knows a patient confirm a guess; without the key nobody can."""
    body = {key: value for key, value in document.items() if key != "signature"}
    if "signature" in document and body["version"]["kind"] == VersionKind.ORIGINAL:
        # Original review is part of this signature. A later preview includes
        # that already signed review in the body its signer confirms.
        for key in ("cytology", "gynecology"):
            if key in body:
                section = body[key].copy()
                section.pop("review", None)
                body[key] = section
    return salted_hmac(SEEN_SALT, canonical(body), algorithm="sha256").hexdigest()


@sensitive_variables()
def sources_claim(revisions, destinations):
    """Bind the exact recipients shown on the page along with their directory revisions."""
    shown = {**revisions, "destinations": [asdict(row) for row in destinations]}
    return salted_hmac(f"{SEEN_SALT}.sources", canonical(shown), algorithm="sha256").hexdigest()


# The account history entries that can change the name a report prints for its signer: the
# account made (by setup or the demonstration seed) or changed (account administration).
NAME_HISTORY = ("account.created", "account.updated", "setup.account_created")


def signer_marker(account_id):
    """How many history entries the signer's account has that can change their printed name: the
    history is never changed or deleted, so every such change makes it one more, and a sign-in
    records none."""
    from core.models import AuditEvent

    return AuditEvent.objects.filter(
        object_type="accounts.user", object_id=str(account_id), action__in=NAME_HISTORY
    ).count()


@sensitive_variables()
def signer_claim(account_id, name):
    """The claim of the signer as the report will print them: how many history entries of their
    account can have changed the name (signer_marker), so a name changed and changed back is a
    change, and the name itself (core.signoffs.name_of), for a change no history entry records.
    A keyed digest, so the page's claim carries no name."""
    marked = canonical({"marker": signer_marker(account_id), "name": name})
    return salted_hmac(f"{SEEN_SALT}.signer", marked, algorithm="sha256").hexdigest()


def _address(lab):
    return list(lab.address_lines)


@sensitive_variables()
def _patient(case):
    patient = (
        Patient.objects.filter(pk=case.patient_id)
        .values("number", "family_name", "given_names", "is_demonstration")
        .get()
    )
    # The first active identifier by id: in a sign-out, read under the identifier lock it holds
    # (hold_sources), so the set chosen from is the one committed.
    identifier = (
        PatientIdentifier.objects.filter(patient_id=case.patient_id, is_active=True)
        .order_by("pk")
        .values("scheme__name", "issuer", "value")
        .first()
    )
    age = None
    if case.age_value is not None:
        age = {"value": case.age_value, "unit": case.age_unit, "estimated": case.age_estimated}
    return {
        "number": patient["number"],
        "family_name": patient["family_name"],
        "given_names": patient["given_names"],
        "identifier": (
            {
                "scheme": identifier["scheme__name"],
                "issuer": identifier["issuer"],
                "value": identifier["value"],
            }
            if identifier
            else None
        ),
        "sex": case.sex_label,
        "age": age,
        "demonstration": patient["is_demonstration"],
    }


def part_dispositions(case_id):
    """The decisions and report wording for an already authorized case, keyed by part letter.

    Entries are optional in pl.report/1. Existing reports and parts without failures keep
    their exact shape. A case decision names the letters it covered at the time.
    """
    by_letter = {}
    decisions = (
        Decision.objects.filter(deficiency__case_id=case_id)
        .exclude(condition="")
        .order_by("decided_at", "pk")
        .values("parts", "outcome", "condition", "disposition")
    )
    for decision in decisions:
        for letter in decision["parts"]:
            part = by_letter.setdefault(letter, {"dispositions": []})
            part["dispositions"].append(
                {
                    "outcome": Outcome(decision["outcome"]).label,
                    "condition": decision["condition"],
                    "disposition": decision["disposition"],
                }
            )
            if decision["outcome"] == Outcome.REJECT:
                part["rejected"] = True
    return by_letter


def _parts_and_diagnoses(case_id, gynecology):
    dispositions = part_dispositions(case_id)
    parts = list(
        Part.objects.filter(case_id=case_id)
        .order_by("sequence")
        .values("pk", "sequence", "designator", "site_text", "laterality")
    )
    gross = dict(
        Grossing.objects.filter(part__case_id=case_id).values_list("part_id", "description")
    )
    sides = dict(Laterality.choices)
    roster = [
        {
            "designator": part["designator"],
            "site": part["site_text"],
            "laterality": sides.get(part["laterality"], ""),
            "gross": gross.get(part["pk"], ""),
            **dispositions.get(part["designator"], {}),
        }
        for part in parts
    ]
    if gynecology is not None:
        return roster, gynecologic.diagnoses(gynecology)
    letters = {part["pk"]: (part["sequence"], part["designator"]) for part in parts}
    covered = {}
    for diagnosis_id, part_id in DiagnosisPart.objects.filter(
        diagnosis__case_id=case_id, diagnosis__removed_at__isnull=True, released_at__isnull=True
    ).values_list("diagnosis_id", "part_id"):
        covered.setdefault(diagnosis_id, []).append(letters[part_id])
    drafts = Diagnosis.objects.filter(pk__in=list(covered)).values(
        "pk", "text", "microscopic", "comment"
    )
    diagnoses = sorted(
        (
            (
                min(covered[draft["pk"]]),
                draft["pk"],
                {
                    "parts": [letter for _, letter in sorted(covered[draft["pk"]])],
                    "diagnosis": draft["text"],
                    "microscopic": draft["microscopic"],
                    "comment": draft["comment"],
                },
            )
            for draft in drafts
        ),
        key=lambda item: item[:2],
    )
    return roster, [entry for _, _, entry in diagnoses]


def _version(case_number, sequence, kind):
    return {"number": version_number(case_number, sequence), "sequence": sequence, "kind": kind}


@one_reading()
@sensitive_variables()
def build(
    case_id, *, sequence=1, kind=VersionKind.ORIGINAL, calls=None, markers=None, gynecology=None
):
    """The body of version `sequence` (`kind`) of case `case_id`'s report, read now: in a
    sign-out, from the rows it holds (hold_sources, then the case tree's locks); in a preview,
    from one reading. None for no such case. Raises Lab.DoesNotExist when the laboratory's
    profile is not recorded. A gynecologic release supplies the reviewed primary
    screening projection instead of diagnosis drafts."""
    case = (
        Case.objects.filter(pk=case_id)
        .annotate(
            consultation_workflow=material.workflow(),
            has_intraoperative_history=operative.has_history(),
            case_kind=F("case_type__kind"),
        )
        .only(
            "number",
            "is_demonstration",
            "patient_id",
            "client_id",
            "site_id",
            "ordering_clinician_id",
            "sex_label",
            "age_value",
            "age_unit",
            "age_estimated",
            "collected_on",
            "collected_time",
            "received_at",
            "clinical_history",
        )
        .first()
    )
    if case is None:
        return None
    lab = Lab.objects.get(pk=1)
    if calls is None:
        calls = call_log_for(case.pk)
    if markers is None:
        markers = marker_projection.project(case.pk)
    client = Client.objects.filter(pk=case.client_id).values_list("name", flat=True).get()
    site = (
        ClientSite.objects.filter(pk=case.site_id).values_list("name", flat=True).first()
        if case.site_id
        else None
    )
    clinician = (
        Clinician.objects.filter(pk=case.ordering_clinician_id)
        .only("family_name", "given_names", "credentials")
        .first()
        if case.ordering_clinician_id
        else None
    )
    parts, diagnoses = _parts_and_diagnoses(case.pk, gynecology)
    review = cytology.project(case.pk) if gynecology is None else None
    consultations = operative.project(case.pk) if case.has_intraoperative_history else None
    return {
        "format": FORMAT,
        "version": _version(case.number, sequence, kind),
        "laboratory": {"name": lab.name, "address": _address(lab)},
        "case": {
            "number": case.number,
            "demonstration": case.is_demonstration,
            "collected_on": case.collected_on.isoformat(),
            "collected_time": (
                case.collected_time.isoformat() if case.collected_time is not None else None
            ),
            "received_at": local_instant(case.received_at),
            "clinical_history": case.clinical_history,
        },
        "patient": _patient(case),
        "client": {"name": client, "site": site},
        "clinician": clinician.display_name if clinician is not None else None,
        "parts": parts,
        "diagnoses": diagnoses,
        **(
            {"clinical": clinical_release.project(case.pk)}
            if case.case_kind == CaseKind.CLINICAL
            else {}
        ),
        **({"gynecology": gynecology} if gynecology is not None else {}),
        **({"cytology": review} if review else {}),
        **({"consultation": reporting.project(case.pk)} if case.consultation_workflow else {}),
        **({"intraoperative": consultations} if consultations else {}),
        **({"markers": markers.markers} if markers.markers else {}),
        **({"call_log": calls.section} if calls.section else {}),
    }


@sensitive_variables()
def addendum(
    target, *, sequence, text, results="", source=None, call_log=None, markers=None, referral=None
):
    """Supplement the checked target. Older callers use the context already on that target."""
    if source is None:
        source = target
    if source["version"]["kind"] == VersionKind.ADDENDUM:
        original = source["addition"]["original"]
    else:
        original = {"version": source["version"], "signature": source["signature"]}
    changes = [REFERRAL_SUMMARY if referral else "Addendum text"]
    if results:
        changes.append("Further-work results")
    if markers:
        changes.append("Marker results")
    return {
        **shared_fields(source),
        **_remote_reviews(source),
        **({"call_log": call_log} if call_log else {}),
        "version": _version(source["case"]["number"], sequence, VersionKind.ADDENDUM),
        "addition": {
            "target": target["version"]["number"],
            "original": original,
            "text": text,
            "results": results,
            **({"markers": markers} if markers else {}),
            **({"referral": referral} if referral else {}),
            "changes": changes,
        },
    }


@sensitive_variables()
def amendment(target, *, source, sequence, corrected, category, reason, changes, call_log=None):
    """Replace the checked target with the validated shared fields corrected from source."""
    preserved = None
    if target["version"]["kind"] == VersionKind.ADDENDUM:
        addition = target["addition"]
        preserved = {
            "version": target["version"],
            "signature": target["signature"],
            "target": addition["target"],
            "text": addition["text"],
            "results": addition["results"],
            **({"markers": addition["markers"]} if "markers" in addition else {}),
            **({"referral": addition["referral"]} if "referral" in addition else {}),
        }
    elif target["version"]["kind"] == VersionKind.AMENDMENT:
        preserved = target["amendment"]["preserved"]
    corrections = corrected.get("amendment", {}).get("markers")
    referral = corrected.get("amendment", {}).get("referral") or target.get("amendment", {}).get(
        "referral"
    )
    return {
        **shared_fields(corrected),
        **_remote_reviews(source, target),
        **({"call_log": call_log} if call_log else {}),
        "version": _version(corrected["case"]["number"], sequence, VersionKind.AMENDMENT),
        "amendment": {
            "target": target["version"]["number"],
            "source": source["version"]["number"],
            "category": category,
            "reason": reason,
            "changes": changes,
            "preserved": preserved,
            **({"markers": corrections} if corrections else {}),
            **({"referral": referral} if referral else {}),
        },
    }


@sensitive_variables()
def signed(
    body, *, signer_id, signer_name, signed_at, signer_has_name=False, remote_site_code=None
):
    """The body with this version's signature, as its sign-off records it, and the code of the
    remote site its signer reviewed it at, if any."""
    kind = body["version"]["kind"]
    signature = {
        "meaning": SIGNATURE_MEANINGS[kind].label,
        "signer": {"id": signer_id, "name": signer_name},
        "signed_at": local_instant(signed_at),
    }
    if kind == VersionKind.ORIGINAL:
        for key in ("cytology", "gynecology"):
            if key in body:
                review = cytology.review(body["version"]["number"], signature)
                body = {**body, key: body[key] | {"review": review}}
    if kind == VersionKind.AMENDMENT:
        from . import clinical_fields, intraoperative_fields

        # Each new correction gets its own signer. Unchanged corrections keep theirs.
        attribution = {
            "recorder": signer_name,
            "recorded_at": iso_instant(signed_at),
            "corrected_in": body["version"]["number"],
        }

        @sensitive_variables()
        def attributed(section):
            if "referral" in section and "recorder" not in section["referral"]:
                section = {**section, "referral": section["referral"] | attribution}
            if "markers" not in section:
                return section
            return {
                **section,
                "markers": [
                    row if "recorder" in row else row | attribution for row in section["markers"]
                ],
            }

        body = {**attributed(body), "amendment": attributed(body["amendment"])}
        if "cytology" in body:
            body["cytology"] = cytology.attribute(
                body["cytology"], body["amendment"]["changes"], attribution
            )
        if "gynecology" in body:
            body["gynecology"] = gynecologic.attribute(
                body["gynecology"], body["amendment"]["changes"], attribution
            )
        if "clinical" in body:
            body["clinical"] = clinical_fields.attribute(
                body["clinical"], body["version"]["number"]
            )
        if "intraoperative" in body:
            # Keep the exact laboratory clock and offset printed on this signature.
            # As for the speaker, never repeat a login or email in a consultation.
            recorder = (
                signer_name
                if signer_has_name and "@" not in signer_name
                else "Laboratory staff member"
            )
            body["intraoperative"] = intraoperative_fields.attribute(
                body["intraoperative"],
                body["amendment"]["changes"],
                attribution | {"recorder": recorder, "recorded_at": signature["signed_at"]},
            )
    if remote_site_code is not None:
        own = {
            "version": body["version"]["number"],
            "sequence": body["version"]["sequence"],
            "code": remote_site_code,
        }
        body = {**body, "remote_reviews": [*body.get("remote_reviews", ()), own]}
    return {**body, "signature": signature}


@sensitive_variables()
def withheld(body):
    """The body as a reader without the patient-information capability may see it: the patient's
    names, identifier value and clinical age left out (None), everything else kept."""
    patient = dict(body["patient"])
    patient["family_name"] = patient["given_names"] = None
    patient["age"] = None
    if patient["identifier"] is not None:
        patient["identifier"] = {**patient["identifier"], "value": None}
    return {**body, "patient": patient}
