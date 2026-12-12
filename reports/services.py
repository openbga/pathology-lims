"""Signing out a case: the pathologist's signature that releases the case's report.

`sign_out(actor=, case_id=, password=, otp=None, seen=)` signs out case `case_id` as `actor`, who
types their password again (and a code from their authenticator app where the account has one).
The signature writes the report's original version (reports.models: `S26-000123-R1`), its frozen
content and PDF with their checksums, the sign-off that signed it (core.signoffs, meaning Signed
out), an audit event, the destinations and report-ready notices in one transaction. Delivery
begins after commit.
The version is the released report from its commit on (roadmap open decision 7:
no hold). The case is then Signed out (reports.stage), a closed stage.

Who signs, and when (reports.rules). Only the case's pathologist, for themselves: the case's
current assignment (signout.models) is the signer; the signer holds the Pathologist role itself
and the capability Can sign out cases (accounts.roles, `sign_out_cases`) as the account is held;
the signer is the account signed in on the request (allauth's request context), so nobody signs
for another account. The case's status is exactly Ready for review (histology.status: every slide
checked, not sent back): a case at any other stage is refused, whether before it, Signed out, or a
stage another app registers, such as Cancelled (a closed stage tested before the others, pull
request #19), so a cancelled case is never signed out. All requisition holds have been resolved.
Every remaining part is covered by a diagnosis draft in force (signout.diagnosis), and the
case has no report version yet. Each is decided from
readings taken under the locks below, and refused with a message.

What was signed. `seen` is the sign page's claim of what it showed (reports.seen, signed by the
server: the reader, the case and its revision, its assignment, its draft history's latest case
sequence, its requisition issues and decisions, its histology handoffs and work, and a keyed
digest of the content,
reports.content.seen_claim; and the revisions of the rows outside the case tree the report prints
from and the signer's printed name, each as a keyed digest). Each is read again under the locks
and the content built again from the rows the sign-out holds. The sources include the history of
copy recipients and current directory revisions. If any differs, the case changed
since the page was drawn and nothing is signed (CHANGED). The signed content adds the signer and
the moment of signing; the PDF is rendered from it alone (reports.render). A character the PDF
cannot print refuses the sign-out with a message that names the field holding it, never the
character (UNPRINTABLE); any other failure of the PDF is NOT_RENDERED. Neither keeps the
renderer's error as its cause. The sign-off's signed facts name the case number, the version
number and the checksums of the content and the PDF; the audit event the version's number,
sequence and kind, the sign-off and the time. Neither names the patient or carries any of the
content, and the audit event carries no checksum or size: an audit history page may show its
details to staff without Can view patient information, and a plain checksum of a document that
holds the patient's name would let them confirm a guess. The checksums stay with the version, its
file and its sign-off, which only reports.selectors hands out.

One clock per change. The version's `signed_at`, the signed content (and so the PDF that prints
it), the sign-off and the audit event's `signed_at` carry one time, read once after the locks below
(_moment): the database's clock (statement_timestamp(), as signout.diagnosis and
emergency.access.decision_time read it), or, where that clock reads earlier than the latest time of
the case's history (its draft revisions' `saved_at`, its report's earlier versions), that time: a
tie, never a moment later made up. The audit event's own `occurred_at` is the server's clock when
it is written (core.audit), within the transaction. The order of the case's history is a sequence,
not a time: the version's place is its own sequence in the report (1 for the original), issued
under the case lock, after the whole draft history (signout's per-case `case_sequence`), which no
longer changes once the case has a version. The database checks both (migration 0003).

The database checks some rules at commit (reports migrations 0002 to 0004 and 0007). The writes
run in a savepoint of their own and those deferred rules are checked before it ends
(REPORT_RULES, by name); a refusal by any rule (SQLSTATE class 23) undoes the writes and is said as
an ordinary refusal (REFUSED), never a server error, and the log names the rule by its SQLSTATE and
name only, never the database's message, which may repeat a value.

Two transactions. The password and the code are checked first, in a transaction of their own that
commits whatever the answer (accounts.confirmation.verify, the checks Confirm it is you makes): a
password or code not accepted stays in the account's sign-in history and counts toward the failed
sign-in limit, and a code accepted is used up, whatever the signing does next. The signing
transaction then holds the account again and checks that it still has the password that was
checked and the authenticators it had. Both refuse to run inside another transaction (durable), so
a caller's rollback can neither undo the failed attempts nor half-sign a case. Nothing is recorded
in the browser's session: a signature asks for the factors each time.

Lock order (cases.services), each held until the signing commits:

1. the signer (accounts.acting.hold_actors: its access gate, the account, its roles and grants,
   its session);
2. the rows outside the case tree that the content names (reports.content.hold_sources): the
   patients' identifier lock in shared mode (a change of which identifiers a patient holds takes
   it exclusively), then FOR SHARE the patient's identifier schemes by id, the patient, its active
   identifiers by id (read after the identifier lock), the ordering and copy organizations,
   sites, clinicians and affiliations by id, then the laboratory;
3. the case row FOR UPDATE, then its parts in letter order (cases.services.lock_case_parts): every
   change of a case's slides, send-backs, assignments and drafts takes the case row first, so what
   the sign-out reads of them under it is what is committed; then the gross photographs of its
   parts FOR SHARE by id (histology.checking.histology_work: their withdrawal takes no case row);
4. the case's assignments by sequence, its diagnosis drafts by id, then their part links in force
   by id, FOR SHARE;
5. the case's report row, FOR UPDATE, when it has one (none until it is signed out).

It then reads the case's references again: a case that names another patient, organization, site
or clinician by then is refused as changed. Everything the report prints is read under these
locks: the content, the signer's name as it will be printed (the account as held), and the
revisions of the rows outside the case tree (reports.content.directory_revisions), which the
page's claim names too, so a change made and undone since the page was drawn refuses as CHANGED.

Patient information. The content and the PDF hold the patient's identity (a medical record, marked
as patient information, reports.apps). What leaves this module is the version's facts
(reports.selectors.VersionFacts): number, signer and time, never content, and the checksums only to
a signer who holds Can view patient information. Every function here that holds the password, the
code or the content keeps its variables out of error reports.
"""

import hashlib
import hmac
import logging
import re
from contextlib import contextmanager

from allauth.core import context
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY, has_capability
from cases.models import Case
from cases.services import lock_case_parts
from core import signoffs
from core.audit import record_event
from core.concurrency import at_read_committed
from core.models import Lab, SignOffMeaning
from core.pdf import RenderError
from core.request_logging import current_request_id
from histology.checking import handoffs, histology_work
from jobs import report_notices
from jobs.locks import hold_group_names, share_lock
from requisitions.status import holds, issue_sequence, rejected_parts
from signout.models import Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.permissions import is_pathologist

from . import content as document
from . import copies
from . import seen as claims
from .models import Report, ReportFile, ReportVersion, VersionKind
from .render import Unprintable, render_pdf
from .rules import NO_LABORATORY, NO_PASSWORD, NOT_ALLOWED, laboratory_address, refusals
from .selectors import draft_history, facts_by_pk

logger = logging.getLogger(__name__)

ISOLATION = "Reports are signed only at READ COMMITTED isolation."
NOT_A_RECORD = "Choose a record from the list."
NO_CASE = "Choose a case you may open."
NOT_SIGNED_IN = (
    "A case is signed out by its pathologist, signed in as themselves: nobody signs for another "
    "account."
)
PASSWORD_REQUIRED = "Enter your password to sign out this case."
CODE_REQUIRED = (
    "Enter a code from your authenticator app, or a recovery code, to sign out this case."
)
FACTORS_CHANGED = (
    "Your password or authenticator changed while you were signing. Nothing was signed; sign again."
)
CHANGED = (
    "This case changed since you opened it, so its report would not be what you read. Nothing "
    "was signed: read the report again, then sign."
)
NOT_RENDERED = (
    "The report's PDF could not be made, so nothing was signed. Try again; if it fails again, "
    "tell your administrator."
)
UNPRINTABLE = (
    "The report's PDF cannot print a character in {fields}: it prints Latin, Greek and Cyrillic "
    "writing with their digits, punctuation, symbols and accents, and nothing else; a letter "
    "typed with a separate accent prints only when the two form a single character. Nothing was "
    "signed. Correct it there; if it is written correctly, its script or symbol is not supported "
    "yet."
)
REFUSED = (
    "Nothing was signed: the report does not agree with the case's saved history, and the "
    "database refused it. Open the case again; if it is refused again, tell your administrator."
)
AUDIT_ACTION = "report.signed_out"
RECORD_TYPE = "reports.reportversion"

# Deferred checks for the original version, its PDF, sign-off and destinations.
REPORT_RULES = (
    "reports_report_has_its_original",
    "reports_reportversion_has_its_file",
    "reports_signoff_signs_its_version",
    "reports_version_has_destinations",
)
DEFER_REPORT_RULES = f"SET CONSTRAINTS {', '.join(REPORT_RULES)} DEFERRED"


# --- Boundaries ---------------------------------------------------------------------------------


def _pk(value, model, name):
    if hasattr(value, "_meta"):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


REQUIRED = {"password": PASSWORD_REQUIRED, "otp": CODE_REQUIRED}


@sensitive_variables()
def _typed(name, value, *, required):
    """A factor as typed: text, or None when none was typed and it is optional."""
    if value is None or value == "":
        if required:
            raise ValidationError({name: REQUIRED[name]})
        return None
    if not isinstance(value, str):
        raise ValidationError({name: REQUIRED[name]})
    return value


def _seen(value):
    """The claim the sign page carried (reports.seen), read: a Seen, or None for text the server
    did not issue, which cannot say what the signer read and is refused as a change under the
    locks, once the case's own refusals are said. Anything but text of a claim's length is
    refused here."""
    if not isinstance(value, str) or len(value) > claims.MAX_LENGTH:
        raise ValidationError(CHANGED, code="changed")
    return claims.read(value)


def _signer(actor):
    """The request the signer acts through (allauth's request context, set for every request): the
    actor must be the account signed in on it."""
    pk = getattr(actor, "pk", None)
    if not isinstance(actor, User) or type(pk) is not int:
        raise PermissionDenied(NOT_SIGNED_IN)
    request = context.request
    signed_in = getattr(getattr(request, "user", None), "pk", None)
    if request is None or signed_in != pk:
        raise PermissionDenied(NOT_SIGNED_IN)
    return request


# --- The factors --------------------------------------------------------------------------------


def _not_confirmed(refusal):
    kind = refusal.kind
    if kind == confirmation.NotConfirmed.LIMIT:
        return ValidationError(refusal.error, code="limit")
    if kind == confirmation.NotConfirmed.PASSWORD:
        return ValidationError({"password": refusal.error})
    if kind == confirmation.NotConfirmed.CODE:
        return ValidationError({"otp": refusal.error})
    return ValidationError(FACTORS_CHANGED, code="factors")


@sensitive_variables()
def _confirm_signer(request, actor_pk, password, otp):
    """Check the password, and the code where the account has an authenticator app, in a
    transaction of their own that commits whatever the answer. Returns confirmation.Verified."""
    account = User.objects.filter(pk=actor_pk).first()
    if account is None or not account.is_active or account.client_id is not None:
        raise PermissionDenied(NOT_ALLOWED)
    asked = confirmation.read(account)
    if not asked.password:
        raise ValidationError({"password": NO_PASSWORD})
    if asked.app and otp is None:
        raise ValidationError({"otp": CODE_REQUIRED})
    failure = None
    with transaction.atomic(durable=True):
        try:
            verified = confirmation.verify(
                request,
                account,
                password=password,
                code=otp if asked.app else None,
                asked=asked,
            )
        except confirmation.NotConfirmed as refusal:
            failure = refusal
        else:
            if verified.code_form is not None:
                verified.code_form.authenticator.record_usage()
    if failure is not None:
        raise _not_confirmed(failure)
    return verified


@sensitive_variables()
def _check_factors(current, verified):
    """The held account still has the password that was checked, the authenticator apps it had,
    and the authenticator the code came from."""
    state = confirmation.read(current)
    code_form = verified.code_form
    if (
        not hmac.compare_digest(current.password or "", verified.password_hash or "")
        or state.apps != verified.state.apps
        or (code_form is not None and code_form.authenticator.pk not in state.authenticators)
    ):
        raise ValidationError(FACTORS_CHANGED, code="factors")


# --- The signing --------------------------------------------------------------------------------


def _reserve_version_id():
    """The id the new version will have, taken from its table's sequence now, so that its sign-off
    can name it before it is written (the version keeps its sign-off and is never updated)."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [ReportVersion._meta.db_table]
        )
        return cursor.fetchone()[0]


def _hold_tree(case):
    """Under the case lock: the case's assignments by sequence, its drafts by id and their part
    links in force by id, FOR SHARE. Returns (current assignment or None, ids of the parts covered
    by a draft in force)."""
    chain = list(
        Assignment.objects.filter(case_id=case.pk)
        .select_related("pathologist")
        .order_by("sequence")
    )
    share_lock(Assignment, [row.pk for row in chain])
    drafts = list(
        Diagnosis.objects.filter(case_id=case.pk).order_by("pk").values_list("pk", flat=True)
    )
    share_lock(Diagnosis, drafts)
    links = list(
        DiagnosisPart.objects.filter(
            diagnosis__case_id=case.pk,
            diagnosis__removed_at__isnull=True,
            released_at__isnull=True,
        )
        .order_by("pk")
        .values_list("pk", "part_id")
    )
    share_lock(DiagnosisPart, [pk for pk, _ in links])
    return (chain[-1] if chain else None), {part_id for _, part_id in links}


def _database_clock():
    """The database's clock now: statement_timestamp() of its own statement."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def _moment(case_id):
    """The one time of a sign-out of case `case_id`, read once under its locks: the database's
    clock, or the latest time of the case's history (its draft revisions, its report's versions)
    where the clock reads earlier: a tie."""
    now = _database_clock()
    times = [
        DiagnosisRevision.objects.filter(case_id=case_id).aggregate(at=Max("saved_at"))["at"],
        ReportVersion.objects.filter(report__case_id=case_id).aggregate(at=Max("signed_at"))["at"],
    ]
    latest = max((at for at in times if at is not None), default=None)
    return latest if latest is not None and now < latest else now


def _sqlstate(exc):
    return getattr(exc.__cause__, "sqlstate", None) or ""


FUNCTION_IN_CONTEXT = re.compile(r"PL/pgSQL function (\w+)\(")


def _rule_of(exc, checking):
    """The rule that refused: the error's constraint (a constraint, or a trigger of 0003 or 0004
    that names itself), the trigger function the error came from, or the deferred rule being
    checked. Never the database's message."""
    diag = getattr(exc.__cause__, "diag", None)
    named = getattr(diag, "constraint_name", None)
    if named:
        return named
    found = FUNCTION_IN_CONTEXT.search(getattr(diag, "context", None) or "")
    return found.group(1) if found else checking


@contextmanager
def _checked():
    """The writes of one sign-out, in a savepoint, with the database's deferred rules of a report
    (REPORT_RULES) checked one by one at its end (SET CONSTRAINTS <rule> IMMEDIATE), then deferred
    again. A rule the database refuses (SQLSTATE class 23, integrity), as a row is written or at
    that check, undoes the writes and is said as an ordinary refusal (REFUSED). The log names the
    rule by its SQLSTATE and name, never by the database's message."""
    checking = None
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(DEFER_REPORT_RULES)
            yield
            with connection.cursor() as cursor:
                for checking in REPORT_RULES:
                    cursor.execute(f"SET CONSTRAINTS {checking} IMMEDIATE")
                checking = None
                cursor.execute(DEFER_REPORT_RULES)
    except IntegrityError as exc:
        sqlstate = _sqlstate(exc)
        if not sqlstate.startswith("23"):
            raise
        rule = _rule_of(exc, checking)
        logger.warning("report.refused_by_database sqlstate=%s rule=%s", sqlstate, rule)
        raise ValidationError(REFUSED, code="refused") from exc


def _compare(seen, now):
    """Refuse as changed when the page's claim `seen` (reports.seen.Seen, or None for one the
    server did not issue) differs from `now`, read under the locks."""
    if (
        seen is None
        or [name for name in seen.differences(now) if name != "content"]
        or not hmac.compare_digest(seen.content, now.content)
    ):
        raise ValidationError(CHANGED, code="changed")


@sensitive_variables()
def _sign(actor, case_id, seen, verified):
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    readings = hold_actors([actor])
    current = readings[0] if readings else None
    if current is None or not current.is_active or current.client_id is not None:
        raise PermissionDenied(NOT_ALLOWED)
    with scope(readings):
        _check_factors(current, verified)
        if not is_pathologist(hold_group_names(current.pk, mode="key share")):
            raise PermissionDenied(NOT_ALLOWED)
        held = document.hold_sources(case_id)
        if held is None:
            raise ValidationError(NO_CASE)
        try:
            # The sign-out decides the stage itself (reports.rules: only Ready for review), so a
            # case signed out already is said as such, not as closed.
            case, parts = lock_case_parts(actor=current, case_id=case_id, open_only=False)
        except ValidationError as exc:
            raise ValidationError(NO_CASE) from exc
        # Requisition history is append-only. Every append takes this case lock first.
        issues = issue_sequence(case.pk)
        holding = holds(case.pk).exists()
        rejected = set(rejected_parts(case.pk))
        work = histology_work(case.pk, lock=True)
        assignment, covered = _hold_tree(case)
        report = Report.objects.filter(case_id=case.pk).select_for_update().first()
        signed_number = (
            ReportVersion.objects.filter(report=report).values_list("number", flat=True).first()
            if report is not None
            else None
        )
        # The decision, from the readings under the locks: the roles and the grant as held now,
        # the laboratory's profile as held (hold_sources).
        problems = refusals(
            signer_pk=current.pk,
            roles=hold_group_names(current.pk, mode="key share"),
            capability=has_capability(current, SIGN_OUT_CAPABILITY),
            status=case.status,
            assignment=assignment,
            uncovered=[
                part.designator
                for part in parts
                if part.pk not in covered and part.pk not in rejected
            ],
            holding=holding,
            signed_number=signed_number,
            laboratory=laboratory_address(),
            password=confirmation.read(current).password,
        )
        if problems:
            raise problems[0]
        if not held.same_case_rows(document.sources_of(case.pk)):
            raise ValidationError(CHANGED, code="changed")
        try:
            body = document.build(case.pk, sequence=1, kind=VersionKind.ORIGINAL)
        except Lab.DoesNotExist as exc:
            raise ValidationError(NO_LABORATORY, code="no_laboratory") from exc
        signer_name = signoffs.name_of(current)
        destinations = copies.for_signing(case.pk)
        # What the page showed, against the same facts read under the locks (reports.seen).
        _compare(
            seen,
            claims.Seen(
                reader=current.pk,
                case=case.pk,
                revision=case.revision,
                assignment=assignment.pk if assignment is not None else None,
                history=draft_history(case.pk),
                issues=issues,
                handoffs=handoffs(case.pk),
                work=work,
                sources=document.sources_claim(document.directory_revisions(case.pk), destinations),
                signer=document.signer_claim(current.pk, signer_name),
                content=document.seen_claim(body),
            ),
        )
        copies.check_selections(destinations)
        return _write(current, case.pk, body, signer_name, destinations)


@sensitive_variables()
def _write(current, case_pk, body, signer_name, destinations):
    """Sign `body` as `current` (named `signer_name`, as the page showed it) at the change's one
    time, render it, and write the report, the sign-off, the version, its file and the audit
    event."""
    signed_at = _moment(case_pk)
    content = document.signed(
        body, signer_id=current.pk, signer_name=signer_name, signed_at=signed_at
    )
    text = document.canonical(content)
    content_sha256 = document.checksum(text)
    try:
        pdf = render_pdf(content)
    except Unprintable as exc:
        fields = list(exc.fields) or ["the report"]
        named = fields[0] if len(fields) == 1 else f"{', '.join(fields[:-1])} and {fields[-1]}"
        raise ValidationError(UNPRINTABLE.format(fields=named), code="unprintable") from None
    except RenderError:
        # The renderer's error says nothing of the document (core.pdf); its cause is not kept.
        raise ValidationError(NOT_RENDERED, code="not_rendered") from None
    pdf_sha256 = hashlib.sha256(pdf).hexdigest()
    number = body["version"]["number"]
    case_number = body["case"]["number"]
    with _checked():
        report = Report.objects.create(case_id=case_pk)
        version_id = _reserve_version_id()
        # The sign-off first: the version keeps it and is never updated, and the sign-off names
        # the version by the id it is about to have.
        sign_off = signoffs.sign(
            signer=current,
            meaning=SignOffMeaning.SIGNED_OUT,
            record_type=RECORD_TYPE,
            record_id=version_id,
            facts={
                "case": case_number,
                "version": number,
                "content_sha256": content_sha256,
                "pdf_sha256": pdf_sha256,
            },
            request_ref=current_request_id() or "",
            signed_at=signed_at,
        )
        version = ReportVersion.objects.create(
            id=version_id,
            report=report,
            sequence=body["version"]["sequence"],
            number=number,
            kind=body["version"]["kind"],
            content=text,
            content_sha256=content_sha256,
            signoff=sign_off,
            signed_by=current,
            signed_at=signed_at,
        )
        ReportFile.objects.create(version=version, pdf=pdf, pdf_sha256=pdf_sha256, size=len(pdf))
        frozen = copies.freeze(version, destinations)
        # No checksum or size: who reads an audit history need not hold Can view patient
        # information (the module docstring).
        record_event(
            actor=current,
            action=AUDIT_ACTION,
            obj=version,
            after={
                "case": case_number,
                "number": number,
                "sequence": version.sequence,
                "kind": version.kind,
                "signoff": sign_off.pk,
                "signed_at": document.iso_instant(signed_at),
                **({"destinations": [row.pk for row in frozen]} if frozen else {}),
            },
        )
        report_notices.record_notices(version.pk)
    return facts_by_pk(version.pk, current)


@sensitive_variables("password", "otp")
def sign_out(*, actor, case_id, password, otp=None, seen):
    """Sign out case `case_id` as `actor`, the account signed in on the request, with `password`
    (and `otp`, an authenticator or recovery code, where the account has an authenticator app),
    signing what the sign page showed (`seen`, its reports.seen claim). Returns the new version's
    reports.selectors.VersionFacts, as `actor` may read them (checksums only with Can view patient
    information); raises ValidationError (keyed "password" or "otp" for a factor; code "changed"
    when the case changed since the page was drawn, "refused" when the database refused it) or
    PermissionDenied, having signed nothing."""
    case_id = _pk(case_id, Case, "case")
    password = _typed("password", password, required=True)
    otp = _typed("otp", otp, required=False)
    seen = _seen(seen)
    request = _signer(actor)
    verified = _confirm_signer(request, actor.pk, password, otp)
    with transaction.atomic(durable=True):
        return _sign(actor, case_id, seen, verified)
