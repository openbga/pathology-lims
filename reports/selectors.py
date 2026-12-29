"""Reads of report versions, and the sign page's preview.

A version's frozen content and its PDF hold the patient's identity.

- in the staff workspace, only staff with a laboratory role and Can view patient information
  (core.patient_information.may_view) open a version's content (`version_content`) and download
  its PDF (`version_pdf`) or its JSON copy (`version_data`, reports.data_copy). Each is a read of
  patient information: the page or download calls it inside its transaction, on the account as
  held there (accounts.acting.holding), after the laboratory's first-reveal confirmation is
  decided (core.reveal_confirmation.may_reveal), and notes the read with the answer
  (core.access.note: a download as "Downloaded a file", the version as its target; reports.views);
- every other staff role sees that the version exists: its number, kind, signer and time, and
  that its checksums are recorded (`case_versions`, `version_facts`: VersionFacts, which holds no
  content). The checksum values and the PDF's size go only to readers who may read the content: a
  plain SHA-256 of a document that holds the patient's name, identifier and age lets someone who
  already knows a patient confirm a guess, so for everyone else the facts carry None in their
  place (VersionFacts.restricted). The audit event of a sign-out carries neither
  (reports.services);
- a client portal account can download a signed PDF only through portal_pdf, and the same version's
  JSON copy only through portal_data. Their one scope combines
  the ordering organization and unwithdrawn Portal destinations for that exact version,
  each subject to the account's current organization and site grant. The staff selectors
  above still start from cases.selectors.readable_cases, which refuses portal accounts;
- the outbox builds a version's JSON copy for the export targets an administrator set
  (`export_data`, outbound.outbox).

Emergency access (decided for this item). A use of emergency access on a case (the emergency app,
emergency.access.locked_grant and page_grant) gives its holder what Can view patient information
gives on that one case's own page, and nothing else: the patient's name, the clinical age at
collection, the parts' container labels and the requisition files. A report version is not one of
them. A person with a use in force on the case who does not hold Can view patient information sees
only the version's facts, as any other staff role does (no content, no checksum, no PDF), and is
refused the content and the download: `may_read_content` asks for the capability alone and never
for a use, so no read here goes through emergency.access or writes an access record marked with a
use. Downloading a version's PDF under a use would be a deliberate later change, routed through
emergency.access with its record (reports/tests/test_emergency.py checks the decision).

Each read of the stored bytes checks them against their checksum first and refuses (Damaged) on a
mismatch, so a version whose content or PDF changed outside the application is never shown as
signed. A version is named by its number alone (S26-000123-R1): it is the file's name and the
download's address.

The preview (`preview_content`) is the content a sign-out of the case would sign now, built by the
same builder from one reading (reports.content.build), with the page's claim (`seen`: reports.seen,
signed by the server: the reader, the case's revision, its assignment, its draft history's latest
case sequence, its histology handoffs and work, the revisions of the rows outside the case tree
the report prints from, the signer's printed name and the content, the last three as keyed
digests, which a sign-out reads again under its locks and compares) and the refusals a
sign-out would make now (reports.rules). It shows the patient's names, identifier value and
clinical age only when asked to reveal them, to a reader who may (the caller decides the reveal
and notes it); the claim always covers them, and without the deployment's key it confirms nothing
about them.
"""

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime

from django.contrib.postgres.expressions import ArraySubquery
from django.core.exceptions import PermissionDenied
from django.db.models import Max, OuterRef, Q, Subquery
from django.db.models.expressions import RawSQL
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.roles import SIGN_OUT_CAPABILITY, effective_roles, has_capability
from cases.models import Case, Part, case_label
from cases.selectors import readable_cases
from cases.status import with_status
from catalog.models import CaseKind
from clinical.permissions import can_read_results
from consultations import material, reporting
from core.concurrency import one_reading
from core.models import Lab
from core.patient_information import may_view
from core.signoffs import name_of
from cytology import gynecology
from further_work.links import issued_orders
from further_work.models import Order, order_number
from further_work.selectors import Reference
from histology.checking import handoffs, histology_work
from intraoperative import reporting as operative
from requisitions.status import holds, issue_sequence
from signout import marker_projection, second_review
from signout.models import Assignment, DiagnosisPart, DiagnosisRevision
from signout.permissions import GYNECOLOGY_UNAVAILABLE, can_read_drafts, own_roles

from . import call_selectors, clinical_release, copies, data_copy, gynecology_release
from . import content as document
from . import seen as claims
from .models import ReportFile, ReportVersion, VersionKind, version_number
from .rules import laboratory_address, message_of, refusals

NOT_A_READER = "Reading a report version's content needs Can view patient information."
NO_DRAFTS = "Your role does not read a case's diagnosis drafts."
NO_RESULTS = "Your role does not read a case's clinical results."


class Damaged(Exception):
    """A version's stored content or PDF does not match its checksum: it is not shown or sent.
    The message names the version's number only."""


@dataclass(frozen=True)
class VersionFacts:
    """That a version exists, as every staff role may see it: never its content. The checksums
    are None for a reader who may not read the content (`restricted`)."""

    pk: int
    number: str
    sequence: int
    kind: str
    case_pk: int
    case_number: str
    case_is_demonstration: bool
    # The signer as the sign-off names them, and the account.
    signer: str
    signed_by_pk: int
    signed_at: datetime
    content_sha256: str | None
    pdf_sha256: str | None
    size: int | None
    # The signing time as the frozen content recorded it, in the laboratory's offset when it was
    # signed (reports.content.local_instant): what the version's pages show, never re-localized.
    recorded_signed_at: str
    supplements_number: str | None = None
    # These describe the surrounding versions and can change without changing this version.
    addenda_numbers: tuple[str, ...] = field(default=(), compare=False)
    is_latest: bool = field(default=True, compare=False)
    replaces_number: str | None = None
    replaced_by_number: str | None = field(default=None, compare=False)
    source_number: str | None = None
    latest_number: str | None = field(default=None, compare=False)
    latest_source_number: str | None = field(default=None, compare=False)
    # The full case history identifies an addendum even through repeated amendments.
    addition_number: str | None = field(default=None, compare=False)
    addition_withdrawn: bool = field(default=False, compare=False)

    @property
    def earlier_findings(self):
        """The report whose findings this issue carries has since been corrected."""
        shared = self.source_number if self.kind == VersionKind.ADDENDUM else self.number
        return shared != self.latest_source_number

    @property
    def kind_label(self):
        return VersionKind(self.kind).label

    @property
    def meaning(self):
        return document.SIGNATURE_MEANINGS[self.kind].label

    @property
    def signed_display(self):
        """The signing time as the version's PDF printed it (reports.content.laboratory_display)."""
        return document.laboratory_display(self.recorded_signed_at)

    @property
    def case_label(self):
        return case_label(self.case_number, self.case_is_demonstration)

    @property
    def filename(self):
        """The PDF's file name: the version's number only."""
        return f"{self.number}.pdf"

    @property
    def data_filename(self):
        """The data copy's file name (reports.data_copy): the version's number only."""
        return f"{self.number}.json"

    @property
    def checksums_shown(self):
        """Whether these facts carry the checksum values (a reader of the content)."""
        return self.content_sha256 is not None

    def restricted(self):
        """These facts without the checksum values and the PDF's size: that the checksums are
        recorded (every version's are, the database checks it) is all a reader without the
        capability is told."""
        return replace(self, content_sha256=None, pdf_sha256=None, size=None)


_COLUMNS = (
    "pk",
    "number",
    "sequence",
    "kind",
    "report__case_id",
    "report__case__number",
    "report__case__is_demonstration",
    "signoff__signer_name",
    "signed_by_id",
    "signed_at",
    "content_sha256",
    "file__pdf_sha256",
    "file__size",
    "recorded_signed_at",
    "supplements__number",
    "addenda_numbers",
    "replaces__number",
    "replaced_by__number",
    "source_number",
    "latest_number",
    "latest_source_number",
)
# The content's own signing time, read in SQL: the one value of the content every reader of the
# facts sees, since it holds nothing of the patient.
RECORDED_SIGNED_AT = RawSQL(
    """("reports_reportversion"."content"::jsonb -> 'signature' ->> 'signed_at')""", ()
)


def with_signed_summary_flags(queryset):
    """Relational facts of this issue's own correction, independent of the live original."""
    return queryset.annotate(
        summary_corrected=Q(amendment_revision__referral_source_id__isnull=False),
        summary_withdrawn=Q(amendment_revision__referral_withdrawal_id__isnull=False),
    )


def _rows(queryset, *fields):
    siblings = ReportVersion.objects.filter(report_id=OuterRef("report_id"))
    # An addendum copies the shared findings in force when it was signed. An amendment
    # corrects those findings. Both name the exact version the pathologist chose separately.
    newest = siblings.order_by("-sequence")
    shared = newest.filter(kind__in=[VersionKind.ORIGINAL, VersionKind.AMENDMENT])
    return queryset.annotate(
        recorded_signed_at=RECORDED_SIGNED_AT,
        addenda_numbers=ArraySubquery(
            siblings.filter(supplements_id=OuterRef("pk")).order_by("sequence").values("number")
        ),
        source_number=Subquery(
            shared.filter(sequence__lt=OuterRef("sequence")).values("number")[:1]
        ),
        latest_number=Subquery(newest.values("number")[:1]),
        latest_source_number=Subquery(shared.values("number")[:1]),
    ).values_list(*_COLUMNS, *fields)


def _facts(row, shown):
    """VersionFacts of a row, with the checksums when `shown` (the reader may read the content)."""
    pk, number, *version, addenda, replaces, replaced_by, source, latest, current = row
    facts = VersionFacts(
        pk,
        number,
        *version,
        addenda_numbers=tuple(addenda),
        is_latest=latest == number,
        replaces_number=replaces,
        replaced_by_number=replaced_by,
        source_number=source,
        latest_number=latest,
        latest_source_number=current,
    )
    return facts if shown else facts.restricted()


def facts_by_pk(pk, reader):
    """The facts of version `pk` of a case `reader` may open, as they may see them
    (reports.services returns them to the signer). Raises ReportVersion.DoesNotExist for a
    version outside the reader's cases, PermissionDenied for an account that is not laboratory
    staff, as version_facts does."""
    row = _rows(_versions(reader).filter(pk=pk)).get()
    return _facts(row, may_read_content(reader))


def _versions(user):
    """Versions of the cases `user` may open (staff only: readable_cases refuses others)."""
    return ReportVersion.objects.filter(report__case__in=readable_cases(user))


def _case_id(value):
    """A case's id as a page passes it: a whole number, or no such case."""
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise Case.DoesNotExist
    return value


def case_versions(user, case_id):
    """The versions of case `case_id` (one `user` may open), first first: VersionFacts. Raises
    Case.DoesNotExist for an id that names no case, PermissionDenied for an account that is not
    laboratory staff."""
    rows = with_signed_summary_flags(
        _versions(user).filter(report__case_id=_case_id(case_id)).order_by("sequence")
    )
    shown = may_read_content(user)
    versions = {}
    for *row, corrected, withdrawn in _rows(rows, "summary_corrected", "summary_withdrawn"):
        issue = _facts(row, shown)
        # An amendment keeps the addition from the issue it replaces. Its source
        # supplies only shared findings and may carry a different addition.
        if issue.replaces_number:
            earlier = versions[issue.replaces_number]
            issue = replace(
                issue,
                addition_number=earlier.addition_number,
                addition_withdrawn=withdrawn if corrected else earlier.addition_withdrawn,
            )
        elif issue.kind == VersionKind.ADDENDUM:
            issue = replace(issue, addition_number=issue.number)
        versions[issue.number] = issue
    return list(versions.values())


def version_additions(user, target):
    """The addendum kept with this issue and any separate current additions to consult.

    Use only issue links visible to staff. Earlier signed text stays behind its own gate.
    """
    if target.replaced_by_number or target.kind == VersionKind.ORIGINAL:
        return None, ()
    if target.kind == VersionKind.ADDENDUM and (
        target.earlier_findings
        or target.latest_source_number == version_number(target.case_number, 1)
    ):
        return target.number, ()
    versions = case_versions(user, target.case_pk)
    kept = next(issue.addition_number for issue in versions if issue.pk == target.pk)
    if target.earlier_findings:
        return kept, ()
    separate = tuple(
        issue.number
        for issue in versions
        if issue.addition_number
        and not issue.replaced_by_number
        and issue.pk != target.pk
        and issue.supplements_number != target.number
    )
    return kept, separate


def version_summary_correction(user, target):
    """Safe attribution for the last send-out correction on this exact replacement chain."""
    versions = {
        row.pk: row
        for row in _versions(user)
        .filter(report__case_id=target.case_pk, sequence__lte=target.sequence)
        .values_list(
            "pk",
            "replaces_id",
            "number",
            "signoff__signer_name",
            "amendment_revision__referral_source_id",
            "amendment_revision__referral_withdrawal_id",
            named=True,
        )
    }
    row = versions.get(target.pk)
    while row is not None:
        if row.amendment_revision__referral_source_id:
            return {
                "number": row.number,
                "signer": row.signoff__signer_name,
                "withdrawn": row.amendment_revision__referral_withdrawal_id is not None,
            }
        row = versions.get(row.replaces_id)
    return None


def version_facts(user, number):
    """The facts of version `number` of a case `user` may open. Raises ReportVersion.DoesNotExist
    for none (a view answers 404), PermissionDenied for an account that is not laboratory
    staff."""
    if not isinstance(number, str):
        raise ReportVersion.DoesNotExist
    row = _rows(_versions(user).filter(number=number)).first()
    if row is None:
        raise ReportVersion.DoesNotExist
    return _facts(row, may_read_content(user))


def version_orders(user, target):
    """Only links for this issue and its predecessors, never another addition's orders.

    A replacement carries the original request or reported results forward.
    Avoid loading reasons, step history, action tokens or signed content here.
    """
    chain = {target.pk}
    if target.replaces_number:
        previous = dict(
            _versions(user)
            .filter(report__case_id=target.case_pk, replaces__isnull=False)
            .values_list("pk", "replaces_id")
        )
        key = target.pk
        while key in previous:
            key = previous[key]
            chain.add(key)
    issued = issued_orders(user, target.case_pk)
    reported_id = next((issued[key] for key in chain if key in issued), None)
    selected = (
        Order.objects.filter(case_id=target.case_pk, case_id__in=readable_cases(user))
        .filter(Q(target_id__in=chain) | Q(pk=reported_id))
        .order_by("-sequence")
        .values_list("pk", "sequence")
    )
    requested, reported = [], None
    for pk, sequence in selected:
        ref = Reference(pk, order_number(target.case_number, sequence))
        if pk == reported_id:
            reported = ref
        else:
            requested.append(ref)
    return requested, reported


def may_read_content(user):
    """Whether `user` may open a version's content and download its PDF: a laboratory role and
    Can view patient information, as the account stands (core.patient_information.may_view). Never
    a use of emergency access (the module docstring)."""
    return may_view(user)


def readable_version(user, number):
    """The facts of version `number` for a reader of its content and PDF (see the module
    docstring), or a refusal: ReportVersion.DoesNotExist for none, also for an account that is not
    laboratory staff; PermissionDenied for staff without the capability. A page or download calls
    it first, then decides the reveal (may_reveal), then reads."""
    try:
        facts = version_facts(user, number)
    except PermissionDenied as exc:  # not laboratory staff: no such version for them
        raise ReportVersion.DoesNotExist from exc
    if not may_read_content(user):
        raise PermissionDenied(NOT_A_READER)
    return facts


@sensitive_variables()
def version_content(user, number):
    """The frozen content of version `number` (a dict), for a reader who may read it (see the
    module docstring), checked against its checksum. Raises ObjectDoesNotExist, PermissionDenied
    or Damaged."""
    facts = readable_version(user, number)
    return _checked_content(facts.pk, facts.number, facts.case_pk, facts.content_sha256)


@sensitive_variables()
def _checked_content(pk, number, case_pk, checksum):
    """Read the stored content only after staff or portal authorization of this version."""
    text = (
        ReportVersion.objects.with_content().filter(pk=pk).values_list("content", flat=True).get()
    )
    if document.checksum(text) != checksum:
        raise Damaged(f"Report version {number}'s content does not match its checksum.")
    try:
        body = json.loads(text)
        reporting.check_document(body, case_pk)
    except LookupError, AttributeError, TypeError, ValueError:
        raise Damaged from None
    return body


@sensitive_variables()
def _data_copy(pk, content):
    return data_copy.encode(data_copy.build(content, data_copy.codes_for(pk)))


@sensitive_variables()
def version_data(user, number):
    """(VersionFacts, the bytes of the JSON copy) of version `number` (reports.data_copy), for a
    reader of its content and PDF. Built from the checked content. Raises as version_content
    does."""
    facts = readable_version(user, number)
    content = _checked_content(facts.pk, facts.number, facts.case_pk, facts.content_sha256)
    return facts, _data_copy(facts.pk, content)


@sensitive_variables()
def export_data(pk):
    """The bytes of the JSON copy (reports.data_copy) of version `pk` for the laboratory's export
    targets, built from the checked content. Only outbound.outbox calls it, and no person reads
    the answer: an administrator chose the targets, and the message records the delivery."""
    number, case_pk, checksum = (
        ReportVersion.objects.filter(pk=pk)
        .values_list("number", "report__case_id", "content_sha256")
        .get()
    )
    return _data_copy(pk, _checked_content(pk, number, case_pk, checksum))


@sensitive_variables()
def version_pdf(user, number):
    """(VersionFacts, the PDF's bytes) of version `number`, for a reader who may read it (see the
    module docstring), checked against the stored checksum and size. Raises ObjectDoesNotExist,
    PermissionDenied or Damaged."""
    facts = readable_version(user, number)
    return facts, _checked_pdf(facts.pk, facts.number, facts.size, facts.pdf_sha256)


@sensitive_variables()
def portal_pdf(user, number):
    """The signed version's key and checked bytes in the portal's current reading.
    Missing and outside the account's scope both raise ReportVersion.DoesNotExist."""
    from clients.portal_cases import portal_versions

    pk, size, checksum = (
        portal_versions(user).values_list("pk", "file__size", "file__pdf_sha256").get(number=number)
    )
    return pk, _checked_pdf(pk, number, size, checksum)


@sensitive_variables()
def portal_data(user, number):
    """The signed version's key and its JSON copy (reports.data_copy), for the portal accounts that
    can download its PDF. Missing and outside the account's scope both raise
    ReportVersion.DoesNotExist."""
    from clients.portal_cases import portal_versions

    pk, case_pk, checksum = (
        portal_versions(user)
        .values_list("pk", "report__case_id", "content_sha256")
        .get(number=number)
    )
    return pk, _data_copy(pk, _checked_content(pk, number, case_pk, checksum))


@sensitive_variables()
def _checked_pdf(pk, number, size, checksum):
    """Read the stored PDF only after staff or portal authorization of this version."""
    data = ReportFile.objects.with_pdf().filter(pk=pk).values_list("pdf", flat=True).first()
    if data is None:
        raise Damaged(f"Report version {number} has no PDF.")
    data = bytes(data)
    if len(data) != size or hashlib.sha256(data).hexdigest() != checksum:
        raise Damaged(f"Report version {number}'s PDF does not match its checksum.")
    return data


# --- The sign page's preview --------------------------------------------------------------------


@dataclass(frozen=True, repr=False)
class Preview:
    """What a sign-out of a case would sign now, for the sign page."""

    # The version it would be (S26-000123-R1).
    number: str
    # The page's claim of what it shows (reports.seen: signed by the server, with the keyed digest
    # of the content, never the bare checksum): what the sign page posts back as `seen`. "" with
    # no content.
    seen: str
    # The content (reports.content), the patient's names, identifier value and clinical age left
    # out (None) unless `revealed`. None when the laboratory's profile is not recorded.
    content: dict | None
    revealed: bool
    # Why this reader cannot sign it now, in words (empty: they may).
    blockers: tuple
    # Whether signing asks this reader for an authenticator code as well as the password.
    asks_code: bool
    # Shared with sign-out, but not printed in the signed report.
    destinations: tuple[copies.Selection, ...]


def draft_history(case_id):
    """The case sequence of the latest revision of case `case_id`'s draft history (0 for none):
    every draft added, changed or removed takes the next (signout.diagnosis), so a change undone
    is a later number still."""
    found = DiagnosisRevision.objects.filter(case_id=case_id).aggregate(at=Max("case_sequence"))
    return found["at"] or 0


def _reading(user, case_id):
    """The facts the rules decide from, for case `case_id`, read now."""
    case_id = _case_id(case_id)
    case = (
        with_status(Case.objects.filter(pk__in=readable_cases(user), pk=case_id))
        .values(
            "pk",
            "number",
            "status",
            "revision",
            "case_type__kind",
            gynecology=gynecology.workflow(),
            consultation_workflow=material.workflow(),
            intraoperative_ready=operative.ready_for(user.pk),
        )
        .first()
    )
    if case is None:
        raise Case.DoesNotExist
    assignment = (
        Assignment.objects.filter(case_id=case_id, replaced_by__isnull=True)
        .select_related("pathologist")
        .first()
    )
    covered = set(
        DiagnosisPart.objects.filter(
            diagnosis__case_id=case_id,
            diagnosis__removed_at__isnull=True,
            released_at__isnull=True,
        ).values_list("part_id", flat=True)
    )
    uncovered = [
        letter
        for pk, letter in Part.objects.filter(case_id=case_id, rejection__isnull=True)
        .order_by("sequence")
        .values_list("pk", "designator")
        if pk not in covered
    ]
    signed_number = (
        ReportVersion.objects.filter(report__case_id=case_id)
        .order_by("sequence")
        .values_list("number", flat=True)
        .first()
    )
    return case, assignment, uncovered, signed_number


def _blockers(user, case, assignment, uncovered, signed_number, destinations):
    """The refusals a sign-out of `case` by `user` would make now, in words."""
    problems = refusals(
        signer_pk=user.pk,
        roles=own_roles(user),
        capability=has_capability(user, SIGN_OUT_CAPABILITY),
        status=case["status"],
        assignment=assignment,
        uncovered=uncovered,
        holding=holds(case["pk"]).exists(),
        signed_number=signed_number,
        laboratory=laboratory_address(),
        password=confirmation.read(user).password,
        consultation=case["consultation_workflow"],
        reviewing=second_review.open_count(case["pk"]),
        clinical=clinical_release.outstanding(case["pk"])
        if case["case_type__kind"] == CaseKind.CLINICAL
        else None,
    )
    messages = [message_of(problem) for problem in problems]
    if (
        case["consultation_workflow"]
        and not signed_number
        and not reporting.valid_party(case["pk"])
    ):
        messages.append(reporting.INVALID_PARTY)
    if any(not row.valid for row in destinations):
        messages.append(copies.INVALID_COPY)
    if not signed_number and not case["intraoperative_ready"]:
        messages.append(operative.PENDING)
    return messages


def signing_blockers(user, case_id):
    """Why `user` may not sign out case `case_id` (one `user` may open) now, in words: empty when
    they may. The rules of a sign-out (reports.rules) without building the content, for a page that
    offers Sign out or says why not; call it inside the page's reading. Raises Case.DoesNotExist
    for a case the reader may not open."""
    case, assignment, uncovered, number = _reading(user, case_id)
    if case["gynecology"]:
        return (GYNECOLOGY_UNAVAILABLE,)
    return tuple(_blockers(user, case, assignment, uncovered, number, copies.for_signing(case_id)))


@sensitive_variables()
def preview_content(user, case_id, *, reveal=False):
    """The Preview of a sign-out of case `case_id` (one `user` may open) by `user` now, read in one
    reading. Staff who read diagnosis drafts only (signout.permissions.DRAFT_READERS), or for a
    clinical case those who read its results (clinical.permissions.can_read_results). With
    `reveal`, for a reader who may see patient information, the content holds the patient's
    names, identifier value and clinical age: the caller has decided the reveal (may_reveal) and
    notes it. Raises Case.DoesNotExist for a case the reader may not open, PermissionDenied for a
    reader without the role (or, revealing, the capability)."""
    if type(reveal) is not bool:
        raise TypeError("reveal is True or False.")
    with one_reading():
        case, assignment, uncovered, signed_number = _reading(user, case_id)
        if case["gynecology"]:
            raise Case.DoesNotExist
        if case["case_type__kind"] == CaseKind.CLINICAL:
            if not can_read_results(user):
                raise PermissionDenied(NO_RESULTS)
        elif not can_read_drafts(effective_roles(user)):
            raise PermissionDenied(NO_DRAFTS)
        if reveal and not may_view(user):
            raise PermissionDenied(NOT_A_READER)
        destinations = copies.for_signing(case_id)
        problems = _blockers(user, case, assignment, uncovered, signed_number, destinations)
        try:
            readable = call_selectors.can_log(
                user, clinical=case["case_type__kind"] == CaseKind.CLINICAL
            )
            calls = document.call_log_for(case["pk"], readable=readable)
            markers = marker_projection.project(case["pk"])
            body = document.build(case["pk"], calls=calls, markers=markers)
        except Lab.DoesNotExist:
            body = None  # the blockers say so (rules.NO_LABORATORY)
        asks_code = confirmation.read(user).app
        shown = None
        if body is not None:
            shown = claims.Seen(
                reader=user.pk,
                case=case["pk"],
                revision=case["revision"],
                assignment=assignment.pk if assignment is not None else None,
                history=draft_history(case["pk"]),
                issues=issue_sequence(case["pk"]),
                handoffs=handoffs(case["pk"]),
                work=histology_work(case["pk"]) + clinical_release.work(case["pk"]),
                sources=document.sources_claim(
                    document.directory_revisions(
                        case["pk"], calls=calls, markers=markers, reader=user
                    ),
                    destinations,
                ),
                signer=document.signer_claim(user.pk, name_of(user)),
                content=document.seen_claim(body),
            )
    blockers = tuple(problems)
    if body is None:
        return Preview(
            number=version_number(case["number"], 1),
            seen="",
            content=None,
            revealed=False,
            blockers=blockers,
            asks_code=asks_code,
            destinations=destinations,
        )
    return Preview(
        number=body["version"]["number"],
        seen=claims.issue(shown),
        content=body if reveal else document.withheld(body),
        revealed=reveal,
        blockers=blockers,
        asks_code=asks_code,
        destinations=destinations,
    )


@one_reading()
@sensitive_variables()
def preview_gynecology(user, case_id):
    """An eligible signer's masked review. The page notes this case access."""
    case_id = _case_id(case_id)
    reading = gynecology_release.read(user, case_id)
    review = gynecology_release.review(
        reading.user,
        reading.case,
        reading.assignment,
        reading.state,
        history=draft_history(case_id),
        work=histology_work(case_id),
    )
    return Preview(
        number=version_number(reading.case.number, 1),
        seen=claims.issue(review.claim) if review.claim else "",
        content=document.withheld(review.body) if review.body else None,
        revealed=False,
        blockers=tuple(message_of(problem) for problem in review.problems),
        asks_code=review.asks_code,
        destinations=review.destinations,
    )
