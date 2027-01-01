"""Signing a report releases the case's original or a later version.

`sign_out(actor=, case_id=, password=, otp=None, seen=)` signs out case `case_id` as `actor`, who
types their password again (and a code from their authenticator app where the account has one).
The signature writes the report's original version (reports.models: `S26-000123-R1`), its frozen
content and PDF with their checksums, the sign-off that signed it (core.signoffs, meaning Signed
out), an audit event, the destinations, whether the ordering practice could open it in the portal
then (reports.opening), report-ready notices, a message for each export target
(outbound.outbox) and an entry for each list of reportable tumors it matches (reportable.queue) in
one transaction. Delivery begins after commit.
The version is the released report from its commit on (roadmap open decision 7:
no hold). The case is then Signed out (reports.stage), a closed stage.

An addendum releases another version of that report. A qualified colleague can sign it.
The case stays closed. Preview and signing use the exact chosen version, its checked
frozen content and the original destinations still in force. Neither rebuilds the
report from the live case. Confirmation also binds the latest issue, so another
signature or a withdrawal requires review again.

An amendment replaces the selected version and signs the author's final revision
(reports.amendments). Both kinds of later issue use the shared details of the last
amendment, or the original if there has been no correction. A surviving addendum
remains the source of its own added text only. Each issue signs the current printable
conversations. Its review also binds the call log sequence and placement revision.

A gynecologic accession uses `sign_gynecology` for its original. The current
screener can sign directly only with personal authority and both release flags.
Where confirmation is required, a different assigned pathologist with sign-out
and supervision grants confirms and signs. This path holds both accounts in gate
order, then the authority subject and choice parents before the report sources.
It checks the slides and primary screening under the case lock before signing.

A clinical case takes the ordinary sign-out too, with its own rules (reports.rules): any
pathologist with Can sign out cases signs it, and its report gives the reviewed results of its
tests (reports.clinical_release).

Ordinary sign-out (reports.rules) requires the assigned pathologist. All later
signatures also require direct Pathologist membership and Can sign out cases.
The signer must be the account signed in on the request (allauth's request
context). Ordinary sign-out requires Ready for review (histology.status: every slide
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
sequence and kind, the sign-off, the time and any remote site's code. Neither names the patient or
carries any of the content, and the audit event carries no checksum or size: an audit history page
may show its details to staff without Can view patient information, and a plain checksum of a
document that holds the patient's name would let them confirm a guess. The checksums stay with the
version, its file and its sign-off, which only reports.selectors hands out.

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

The database checks some rules at commit (reports migrations 0002 to 0004 and 0007 to 0008).
The writes run in a savepoint of their own and those deferred rules are checked before it ends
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
   sites, clinicians and affiliations by id, a clinical case's specimen types by id, then the
   laboratory;
3. the case row FOR UPDATE, then its parts in letter order (cases.services.lock_case_parts): every
   change of a case's slides, send-backs, assignments and drafts takes the case row first, so what
   the sign-out reads of them under it is what is committed. On the cytology workflow it
   holds the blocks, slides, current part records and screenings in that order, then the gross
   photographs as on any case, FOR SHARE by id (histology.checking.histology_work).
   An addendum reporting further work holds its order here. A send-out summary holds its
   dispatch, original and file here, before the report;
4. the case's assignments by sequence, its diagnosis drafts by id, then their part links in force
   by id, FOR SHARE;
5. the case's report row, FOR UPDATE, when it has one (none until it is signed out);
6. the remote site the signer chose, if any, FOR SHARE (reports.remote_sites.hold). A change of a
   site holds nothing a signature waits for after it.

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
import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from allauth.core import context
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import (
    PATIENT_CAPABILITY,
    SIGN_OUT_CAPABILITY,
    has_capability,
    require_capability,
)
from cases.models import DESIGNATOR_PATTERN, Case
from cases.selectors import readable_cases
from cases.services import lock_case_parts
from cases.status import with_status
from consultations import reporting
from core import signoffs
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from core.models import Lab
from core.pdf import RenderError
from core.request_logging import current_request_id
from cytology import gynecology
from further_work import links as further_work
from histology.checking import handoffs, histology_work
from intraoperative import reporting as operative
from jobs import report_notices
from jobs.locks import hold_group_names, share_lock
from outbound import outbox
from reportable import queue as reportable_queue
from requisitions.status import holds, issue_sequence, rejected_parts
from signout import marker_projection, second_review
from signout.models import Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.permissions import GYNECOLOGY_UNAVAILABLE, is_pathologist, own_roles

from . import (
    clinical_release,
    copies,
    cytology,
    gynecology_release,
    marker_fields,
    opening,
    referrals,
    remote_sites,
)
from . import content as document
from . import gynecology as gynecologic_findings
from . import seen as claims
from .models import (
    ADDENDUM_RESULTS_MAX,
    ADDENDUM_TEXT_MAX,
    Report,
    ReportFile,
    ReportVersion,
    VersionKind,
    version_number,
)
from .render import Unprintable, presentation, printed_fields, render_pdf
from .rules import (
    NO_CAPABILITY,
    NO_LABORATORY,
    NO_PASSWORD,
    NOT_ALLOWED,
    checked_text,
    laboratory_address,
    refusals,
)
from .selectors import Damaged, _checked_pdf, draft_history, facts_by_pk
from .stage import SIGNED_OUT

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
ADDENDUM_ACTION = "report.addendum_signed"
AMENDMENT_ACTION = "report.amendment_signed"
ADDENDUM_CHANGED = (
    "The addendum, report or recipients changed. Review the addendum again before signing."
)
DAMAGED_TARGET = (
    "The signed version could not be verified. Nothing was signed. Tell your administrator."
)
RECORD_TYPE = "reports.reportversion"

# Deferred checks for the original version, its PDF, sign-off and destinations.
REPORT_RULES = (
    "reports_report_has_its_original",
    "reports_reportversion_has_its_file",
    "reports_signoff_signs_its_version",
    "reports_version_has_destinations",
)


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
ADDENDUM_REQUIRED = {
    "password": "Enter your password to sign the addendum.",
    "otp": "Enter a code from your authenticator app or a recovery code to sign the addendum.",
}


@sensitive_variables()
def _typed(name, value, *, required, messages=REQUIRED):
    """A factor as typed: text, or None when none was typed and it is optional."""
    if value is None or value == "":
        if required:
            raise ValidationError({name: messages[name]})
        return None
    if not isinstance(value, str):
        raise ValidationError({name: messages[name]})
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
def _confirm_signer(request, actor_pk, password, otp, *, messages=REQUIRED):
    """Check the password, and the code where the account has an authenticator app, in a
    transaction of their own that commits whatever the answer. Returns confirmation.Verified."""
    account = User.objects.filter(pk=actor_pk).first()
    if account is None or not account.is_active or account.client_id is not None:
        raise PermissionDenied(NOT_ALLOWED)
    asked = confirmation.read(account)
    if not asked.password:
        raise ValidationError({"password": NO_PASSWORD})
    if asked.app and otp is None:
        raise ValidationError({"otp": messages["otp"]})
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
        not hmac.compare_digest(state.password_hash or "", verified.password_hash or "")
        or state.apps != verified.state.apps
        or (code_form is not None and code_form.authenticator.pk not in state.authenticators)
    ):
        raise ValidationError(FACTORS_CHANGED, code="factors")
    return state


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


def _moment(case_id, *, revision=None, call_recorded_at=None, cytology_recorded_at=None):
    """The one time of a sign-out of case `case_id`, read once under its locks: the database's
    clock, or the latest time of the case's history (its draft revisions, its report's versions, a
    clinical case's orders, results and reviews) where the clock reads earlier: a tie."""
    now = _database_clock()
    if cytology_recorded_at is not None and now < cytology_recorded_at:
        raise ValidationError(
            "The clock precedes the latest cytology work. Nothing was signed. Try again later.",
            code="clock",
        )
    if call_recorded_at is not None and now < call_recorded_at:
        raise ValidationError(
            "The clock precedes the latest call log entry. Nothing was signed. Try again later.",
            code="clock",
        )
    if revision is not None and now < revision.saved_at:
        raise ValidationError(
            "The clock precedes the saved amendment. Nothing was signed. Try again later.",
            code="clock",
        )
    times = [
        DiagnosisRevision.objects.filter(case_id=case_id).aggregate(at=Max("saved_at"))["at"],
        ReportVersion.objects.filter(report__case_id=case_id).aggregate(at=Max("signed_at"))["at"],
        clinical_release.recorded_at(case_id),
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
def _checked(rules=REPORT_RULES):
    """The writes of one sign-out, in a savepoint, with the database's deferred rules of a report
    (REPORT_RULES) checked one by one at its end (SET CONSTRAINTS <rule> IMMEDIATE), then deferred
    again. A rule the database refuses (SQLSTATE class 23, integrity), as a row is written or at
    that check, undoes the writes and is said as an ordinary refusal (REFUSED). The log names the
    rule by its SQLSTATE and name, never by the database's message."""
    checking = None
    defer = f"SET CONSTRAINTS {', '.join(rules)} DEFERRED"
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(defer)
            yield
            with connection.cursor() as cursor:
                for checking in rules:
                    cursor.execute(f"SET CONSTRAINTS {checking} IMMEDIATE")
                checking = None
                cursor.execute(defer)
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


@contextmanager
@sensitive_variables()
def _held_account(actor, verified, *, author_id=None):
    """Hold signer and any distinct screening author in access gate order."""
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    accounts = [actor]
    if author_id is not None and author_id != actor.pk:
        accounts.append(User(pk=author_id))
    readings = hold_actors(accounts)
    current = next((row for row in readings if row.pk == actor.pk), None)
    if current is None or not current.is_active or current.client_id is not None:
        raise PermissionDenied(NOT_ALLOWED)
    with scope(readings):
        _check_factors(current, verified)
        yield current


@contextmanager
@sensitive_variables()
def _held_signer(actor, verified):
    """Ordinary original issues and all later signatures require a pathologist."""
    with _held_account(actor, verified) as current:
        if not is_pathologist(hold_group_names(current.pk, mode="key share")):
            raise PermissionDenied(NOT_ALLOWED)
        yield current


@sensitive_variables()
def _sign(actor, case_id, seen, verified, remote_site_id):
    with _held_signer(actor, verified) as current:
        held = document.hold_sources(case_id)
        if held is None:
            raise ValidationError(NO_CASE)
        try:
            # The sign-out decides the stage itself (reports.rules: only Ready for review), so a
            # case signed out already is said as such, not as closed.
            case, parts = lock_case_parts(
                actor=current, case_id=case_id, open_only=False, clinical=True
            )
        except ValidationError as exc:
            raise ValidationError(NO_CASE) from exc
        if gynecology.is_gynecologic(case.pk):
            raise ValidationError(GYNECOLOGY_UNAVAILABLE, code="workflow")
        # Requisition history is append-only. Every append takes this case lock first.
        issues = issue_sequence(case.pk)
        holding = holds(case.pk).exists()
        rejected = set(rejected_parts(case.pk))
        clinical = clinical_release.is_clinical(case.pk)
        workflow = cytology.hold_material(case.pk)
        consultation = reporting.marked(case.pk)
        intraoperative = operative.marked(case.pk)
        if consultation or intraoperative:
            reporting.hold_material(case.pk)
        work = histology_work(case.pk, lock=True) + clinical_release.work(case.pk)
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
            consultation=consultation,
            # Asked, replied and closed under the case lock held here (signout.second_review).
            reviewing=second_review.open_count(case.pk),
            clinical=clinical_release.outstanding(case.pk) if clinical else None,
        )
        if problems:
            raise problems[0]
        if not held.same_case_rows(document.sources_of(case.pk)):
            raise ValidationError(CHANGED, code="changed")
        if consultation and not reporting.valid_party(case.pk):
            raise ValidationError(reporting.INVALID_PARTY, code="invalid_party")
        if intraoperative and not operative.ready(case.pk, current.pk):
            raise ValidationError(operative.PENDING, code="intraoperative")
        try:
            calls = document.call_log_for(case.pk)
            markers = marker_projection.project(case.pk)
            body = document.build(case.pk, calls=calls, markers=markers)
        except Lab.DoesNotExist as exc:
            raise ValidationError(NO_LABORATORY, code="no_laboratory") from exc
        if workflow != ("cytology" in body) or consultation != ("consultation" in body):
            raise ValidationError(CHANGED, code="changed")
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
                sources=document.sources_claim(
                    document.directory_revisions(
                        case.pk, calls=calls, markers=markers, reader=current
                    ),
                    destinations,
                ),
                signer=document.signer_claim(current.pk, signer_name),
                content=document.seen_claim(body),
            ),
        )
        copies.check_selections(destinations)
        return _write(
            current,
            case.pk,
            body,
            signer_name,
            destinations,
            call_recorded_at=calls.recorded_at,
            marker_recorded_at=markers.recorded_at,
            cytology_recorded_at=cytology.recorded_at(case.pk) if workflow else None,
            intraoperative_recorded_at=operative.recorded_at(case.pk) if intraoperative else None,
            remote_site_id=remote_site_id,
        )


@sensitive_variables()
def _write(
    current,
    case_pk,
    body,
    signer_name,
    destinations,
    *,
    call_recorded_at,
    marker_recorded_at=None,
    cytology_recorded_at=None,
    intraoperative_recorded_at=None,
    gynecology_link=None,
    report=None,
    supplements_id=None,
    completion=None,
    referral=None,
    replaces_id=None,
    amendment_revision=None,
    remote_site_id=None,
):
    """Sign `body` as `current` (named `signer_name`, as the page showed it) at the change's one
    time, render it, and write the report, the sign-off, the version, its file and the audit
    event. `remote_site_id` is the site they reviewed it at (reports.remote_sites), held here."""
    remote_site_code = remote_sites.hold(remote_site_id)
    signed_at = (
        _moment(
            case_pk,
            revision=amendment_revision,
            call_recorded_at=call_recorded_at,
            cytology_recorded_at=cytology_recorded_at,
        )
        if any((amendment_revision, call_recorded_at, cytology_recorded_at))
        else _moment(case_pk)
    )
    if report is None and "consultation" in body and signed_at < reporting.recorded_at(case_pk):
        raise ValidationError(
            "The clock precedes the latest consultation change. Nothing was signed. Try later.",
            code="clock",
        )
    if intraoperative_recorded_at and signed_at < intraoperative_recorded_at:
        raise ValidationError(
            "The clock precedes the latest intraoperative consultation change. Try later.",
            code="clock",
        )
    if marker_recorded_at is not None and signed_at < marker_recorded_at:
        raise ValidationError(
            "The clock precedes the latest marker result change. Nothing was signed. "
            "Try again later.",
            code="clock",
        )
    if completion is not None and signed_at < completion.recorded_at:
        raise ValidationError(
            "The clock precedes the completion of this order. Nothing was signed. Try again later.",
            code="clock",
        )
    if referral is not None and signed_at < referral.recorded_at:
        raise ValidationError(
            "The clock precedes the latest send-out change. Nothing was signed. Try again later.",
            code="clock",
        )
    content = document.signed(
        body,
        signer_id=current.pk,
        signer_name=signer_name,
        signer_has_name=bool(current.get_full_name()),
        signed_at=signed_at,
        remote_site_code=remote_site_code,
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
    rules = REPORT_RULES
    if gynecology_link is not None:
        rules += ("reports_gynecology_release_has_report",)
    with _checked(rules):
        if report is None:
            if gynecology_link is not None:
                gynecology_link.save(force_insert=True)
            report = Report.objects.create(case_id=case_pk)
        version_id = _reserve_version_id()
        # The sign-off first: the version keeps it and is never updated, and the sign-off names
        # the version by the id it is about to have.
        sign_off = signoffs.sign(
            signer=current,
            meaning=document.SIGNATURE_MEANINGS[body["version"]["kind"]],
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
            supplements_id=supplements_id,
            further_completion_id=completion.pk if completion else None,
            **(referral.fields() if referral else {}),
            replaces_id=replaces_id,
            amendment_revision=amendment_revision,
            content=text,
            content_sha256=content_sha256,
            signoff=sign_off,
            signed_by=current,
            signed_at=signed_at,
            remote_site_id=remote_site_id,
        )
        ReportFile.objects.create(version=version, pdf=pdf, pdf_sha256=pdf_sha256, size=len(pdf))
        frozen = copies.freeze(version, destinations)
        opening.record(version)
        links = {}
        action = AUDIT_ACTION
        if supplements_id is not None:
            action = ADDENDUM_ACTION
            links = {"supplements": supplements_id}
            if completion is not None:
                links["further_completion"] = completion.pk
            if referral is not None:
                links["referral_source"] = referral.pk
        if amendment_revision is not None:
            action = AMENDMENT_ACTION
            links = {
                "replaces": replaces_id,
                "source": amendment_revision.source_id,
                "draft": amendment_revision.draft_id,
                "amendment_revision": amendment_revision.pk,
                "category": amendment_revision.category_id,
            }
            if amendment_revision.referral_source_id:
                links["referral_source"] = amendment_revision.referral_source_id
        # No checksum or size: who reads an audit history need not hold Can view patient
        # information (the module docstring).
        record_event(
            actor=current,
            action=action,
            obj=version,
            after={
                "case": case_number,
                "number": number,
                "sequence": version.sequence,
                "kind": version.kind,
                "signoff": sign_off.pk,
                "signed_at": document.iso_instant(signed_at),
                **links,
                **({"remote_site": remote_site_code} if remote_site_code else {}),
                **({"destinations": [row.pk for row in frozen]} if frozen else {}),
            },
        )
        report_notices.record_notices(version.pk)
        outbox.record_messages(version.pk)
        reportable_queue.record_version(version, content, actor=current)
    return facts_by_pk(version.pk, current)


@sensitive_variables("password", "otp")
def sign_out(*, actor, case_id, password, otp=None, seen, remote_site=None):
    """Sign out case `case_id` as `actor`, the account signed in on the request, with `password`
    (and `otp`, an authenticator or recovery code, where the account has an authenticator app),
    signing what the sign page showed (`seen`, its reports.seen claim). `remote_site` is the site
    they reviewed it at, as posted or by id, or None for the laboratory. Returns the new version's
    reports.selectors.VersionFacts, as `actor` may read them (checksums only with Can view patient
    information); raises ValidationError (keyed "password" or "otp" for a factor, or "remote_site"
    for a site no longer offered; code "changed" when the case changed since the page was drawn,
    "refused" when the database refused it) or
    PermissionDenied, having signed nothing."""
    case_id = _pk(case_id, Case, "case")
    password = _typed("password", password, required=True)
    otp = _typed("otp", otp, required=False)
    seen = _seen(seen)
    request = _signer(actor)
    remote_site_id = remote_sites.chosen(remote_site)
    verified = _confirm_signer(request, actor.pk, password, otp)
    with transaction.atomic(durable=True):
        return _sign(actor, case_id, seen, verified, remote_site_id)


@sensitive_variables()
def _sign_gynecology(actor, case_id, seen, verified, expected, remote_site_id):
    with _held_account(actor, verified, author_id=expected.primary.recorded_by_id) as current:
        gynecology_release.hold_decision(expected)
        held = document.hold_sources(case_id)
        if held is None:
            raise Case.DoesNotExist
        case, _parts = lock_case_parts(actor=current, case_id=case_id)
        gynecology_release.hold_material(case.pk, expected)
        work = histology_work(case.pk, lock=True)
        assignment, _covered = _hold_tree(case)
        report = Report.objects.select_for_update().filter(case_id=case.pk).first()
        if report is not None or not held.same_case_rows(document.sources_of(case.pk)):
            raise ValidationError(CHANGED, code="changed")
        state = gynecology_release.authorize(current, case.pk, assignment)
        if state != expected:
            # A new review can change the choice parents. A late mark on
            # another case can also select this one under the same case lock.
            # Never expand the lock set after taking that lock.
            raise ValidationError(CHANGED, code="changed")
        review = gynecology_release.review(
            current,
            case,
            assignment,
            state,
            history=draft_history(case.pk),
            work=work,
            factors=_check_factors(current, verified),
        )
        if review.problems:
            raise review.problems[0]
        _compare(seen, review.claim)
        return _write(
            current,
            case.pk,
            review.body,
            signoffs.name_of(current),
            review.destinations,
            call_recorded_at=review.call_recorded_at,
            marker_recorded_at=review.marker_recorded_at,
            cytology_recorded_at=gynecology_release.recorded_at(state.primary.head_id),
            gynecology_link=gynecology_release.release_link(case.pk, state),
            remote_site_id=remote_site_id,
        )


@sensitive_variables("password", "otp")
def sign_gynecology(*, actor, case_id, seen, password, otp=None, remote_site=None):
    """Sign the reviewed screening or confirm and sign it in one action.

    Refuse an unauthorized signer before consuming a factor. Repeat the full
    decision on the held accounts and locked case before issuing the original.
    """
    request = _signer(actor)
    case_id = _pk(case_id, Case, "case")
    expected = gynecology_release.read(actor, case_id).state
    seen = _seen(seen)
    if seen is None or seen.reader != actor.pk or seen.case != case_id:
        raise ValidationError(CHANGED, code="changed")
    password = _typed("password", password, required=True)
    otp = _typed("otp", otp, required=False)
    remote_site_id = remote_sites.chosen(remote_site)
    verified = _confirm_signer(request, actor.pk, password, otp)
    with transaction.atomic(durable=True):
        return _sign_gynecology(actor, case_id, seen, verified, expected, remote_site_id)


# --- Additional findings on a closed case -------------------------------------------------------


@dataclass(frozen=True, repr=False)
class AddendumPreview:
    """Only the new information and signing instructions, never the frozen patient record."""

    number: str
    target_number: str
    source_id: int
    source_number: str
    signer: str
    text: str
    results: str
    entered_results: str
    markers: list[dict]
    destinations: tuple[copies.Selection, ...]
    asks_code: bool
    seen: str
    ordering_organization: str
    ordering_site: str | None
    call_log: dict | None
    referral: referrals.Choice | None = None


def can_add_addendum(user):
    """On the page's fresh account, or the signer's held one. Assignment applies only to R1."""
    return is_pathologist(own_roles(user)) and has_capability(user, SIGN_OUT_CAPABILITY)


def _changed_addendum():
    return ValidationError(ADDENDUM_CHANGED, code="changed")


@sensitive_variables()
def _check_part_groups(frozen):
    """Only unambiguous part letters may leave a protected document as editor choices."""
    letters = [part["designator"] for part in frozen["parts"]]
    if len(letters) != len(set(letters)) or any(
        not re.fullmatch(DESIGNATOR_PATTERN, letter) for letter in letters
    ):
        raise Damaged
    remaining = set(letters)
    for row in frozen["diagnoses"]:
        group = row["parts"]
        if not isinstance(group, list) or not group:
            raise Damaged
        for letter in group:
            if letter not in remaining:
                raise Damaged
            remaining.remove(letter)


@sensitive_variables()
def _target_content(target, *, case_id, workflow, gynecologic):
    """Verify the target internally, including any row written before the release triggers.

    A legacy document without its own findings and attributable signature cannot
    support a new signature. Never fill missing details from the current case.
    """
    try:
        signed = target.signoff
        file = target.file
        if (
            document.checksum(target.content) != target.content_sha256
            or not signoffs.intact(signed)
            or signed.meaning != document.SIGNATURE_MEANINGS[target.kind]
            or signed.record_type != RECORD_TYPE
            or signed.record_id != target.pk
            or signed.signed_at != target.signed_at
            or signed.signed_by_id != target.signed_by_id
        ):
            raise Damaged
        frozen = json.loads(target.content)
        at = frozen["signature"]["signed_at"]
        if (
            frozen["format"] != document.FORMAT
            or target.number != version_number(frozen["case"]["number"], target.sequence)
            or type(frozen["version"]["sequence"]) is not int
            or frozen["version"]
            != {"number": target.number, "sequence": target.sequence, "kind": target.kind}
            or type(frozen["signature"]["signer"]["id"]) is not int
            or not re.fullmatch(document.INSTANT_FORM, at)
            or datetime.fromisoformat(at) != target.signed_at
            or frozen["signature"]
            != {
                "meaning": signed.get_meaning_display(),
                "signer": {"id": signed.signed_by_id, "name": signed.signer_name},
                "signed_at": at,
            }
            or signoffs.signed(signed)["record"]
            != {
                "case": frozen["case"]["number"],
                "version": target.number,
                "content_sha256": target.content_sha256,
                "pdf_sha256": file.pdf_sha256,
            }
        ):
            raise Damaged
        # Exercise both readers of the frozen fields, without rendering or returning
        # the report. Early versions could omit fields the PDF needs to reproduce.
        _check_part_groups(frozen)
        reporting.check_document(frozen, case_id)
        operative.check_document(frozen, case_id)
        clinical_release.check_document(frozen, case_id)
        marker_fields.check_document(frozen)
        cytology.check_document(frozen, target, workflow=workflow)
        gynecologic_findings.check_document(frozen, target, workflow=gynecologic)
        presentation(frozen)
        if any(not isinstance(value, str) for _, value in printed_fields(frozen)):
            raise Damaged
        _checked_pdf(target.pk, target.number, file.size, file.pdf_sha256)
    except (
        Damaged,
        ObjectDoesNotExist,
        LookupError,
        AttributeError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        raise ValidationError(DAMAGED_TARGET, code="damaged") from None
    return frozen


@dataclass(frozen=True, repr=False)
class _FrozenVersions:
    target: ReportVersion
    source: ReportVersion
    target_content: dict
    source_content: dict
    latest: dict


@sensitive_variables()
def _frozen_versions(report, target_id, *, changed):
    """Read and verify both issues. Only a replacement can change the shared fields."""
    versions = (
        ReportVersion.objects.with_content()
        .select_related("signoff", "file")
        .defer("file__pdf")
        .filter(report=report)
    )
    target = versions.filter(pk=target_id, replaced_by__isnull=True).first()
    if target is None:
        raise changed()
    workflow = cytology.has_workflow(report.case_id)
    gynecologic = gynecology.is_gynecologic(report.case_id)
    target_content = _target_content(
        target, case_id=report.case_id, workflow=workflow, gynecologic=gynecologic
    )
    latest = report.versions.order_by("-sequence").values("pk", "sequence").first()
    source = (
        versions.filter(kind__in=[VersionKind.ORIGINAL, VersionKind.AMENDMENT])
        .order_by("-sequence")
        .first()
    )
    if source is None:
        raise ValidationError(DAMAGED_TARGET, code="damaged")
    source_content = (
        target_content
        if source.pk == target.pk
        else _target_content(
            source, case_id=report.case_id, workflow=workflow, gynecologic=gynecologic
        )
    )
    return _FrozenVersions(target, source, target_content, source_content, latest)


def _review_calls(case_id):
    """A later issue uses today's placement, even though its laboratory address is frozen."""
    try:
        return document.call_log_for(case_id)
    except Lab.DoesNotExist:
        raise ValidationError(NO_LABORATORY, code="no_laboratory") from None


def _completion(current, case_id, completion_id, *, lock=False):
    """Never fall back to an ordinary addition if selected work is no longer eligible."""
    if completion_id is None:
        return None
    selected = further_work.for_addendum(current, case_id, completion_id, lock=lock)
    if selected is None:
        raise _changed_addendum()
    return selected


def _referral(current, case_id, source_id, completion_id, *, lock=False):
    if source_id is None:
        return None
    if completion_id is not None:
        raise _changed_addendum()
    selected = referrals.for_addendum(current, case_id, source_id, lock=lock)
    if selected is None:
        raise _changed_addendum()
    return selected


@sensitive_variables()
def _proposal(
    current, case, report, target_id, text, results, *, completion, referral=None, verified=None
):
    """Construct the private body and the limited review from one reading or under the locks."""
    if case.status != SIGNED_OUT or report is None:
        raise _changed_addendum()
    entered_results = results
    projection = None
    if referral is not None:
        require_capability(current, PATIENT_CAPABILITY)
        if target_id != referral.current_target_id or completion is not None or results:
            raise _changed_addendum()
    if completion is not None:
        if target_id != completion.current_target_id:
            raise _changed_addendum()
        if results == completion.prefix.rstrip() or results.startswith(completion.prefix):
            raise ValidationError(
                {"results": "Enter only the results. The identifiers are added automatically."}
            )
        results = completion.prefix + checked_text(
            results, "results", ADDENDUM_RESULTS_MAX - len(completion.prefix)
        )
        projection = marker_projection.project(case.pk, completion_id=completion.pk)
    versions = _frozen_versions(report, target_id, changed=_changed_addendum)
    calls = _review_calls(case.pk)
    body = document.addendum(
        versions.target_content,
        source=versions.source_content,
        sequence=versions.latest["sequence"] + 1,
        text=text,
        results=results,
        markers=projection.markers if projection else None,
        referral=referral.projection if referral else None,
        call_log=calls.section,
    )
    signer = signoffs.name_of(current)
    destinations = copies.for_addendum(report.pk)
    factors = _check_factors(current, verified) if verified else confirmation.read(current)
    if not factors.password:
        raise ValidationError(NO_PASSWORD, code="no_password")
    # Include the entire history of selections, even withdrawn ones. Only this keyed
    # digest leaves the service as evidence. It contains no recoverable report values.
    evidence = {
        "actor": current.pk,
        "signer": document.signer_claim(current.pk, signer),
        "asks_code": factors.app,
        "case": case.pk,
        "revision": case.revision,
        "report": report.pk,
        "target": versions.target.pk,
        "source": versions.source.pk,
        "latest": versions.latest,
        "call_log": calls.evidence,
        "content": document.seen_claim(body),
        "copies": document.sources_claim({"copies": copies.revisions(case.pk)}, destinations),
    }
    if completion is not None:
        # The signed body already binds the identifiers and wording. Also bind the
        # exact event and original request, even after replacement of the target.
        evidence["further_work"] = {
            "order": completion.order_id,
            "target": completion.target_id,
            "completion": completion.pk,
            "recorded_at": document.iso_instant(completion.recorded_at),
            **({"marker_revision": projection.revision} if projection.revision else {}),
        }
    if referral:
        evidence["referral"] = referral.token
    seen = salted_hmac("reports.addendum.seen", document.canonical(evidence), algorithm="sha256")
    preview = AddendumPreview(
        number=body["version"]["number"],
        target_number=versions.target.number,
        source_id=versions.source.pk,
        source_number=versions.source.number,
        signer=signer,
        text=text,
        results=results,
        entered_results=entered_results,
        markers=body["addition"].get("markers", []),
        referral=referral,
        destinations=destinations,
        asks_code=factors.app,
        seen=seen.hexdigest(),
        ordering_organization=body["client"]["name"],
        ordering_site=body["client"]["site"],
        call_log=document.display_call_log(calls.section),
    )
    return preview, body, calls.recorded_at, projection.recorded_at if projection else None


@one_reading()
@sensitive_variables()
def preview_addendum(
    actor, case_id, target_id, *, text, results="", completion_id=None, referral_source_id=None
):
    """Review the proposed addition to a particular signed version. No patient reveal."""
    if not isinstance(actor, User) or type(actor.pk) is not int:
        raise PermissionDenied(NOT_ALLOWED)
    current = User.objects.filter(pk=actor.pk, is_active=True, client_id=None).first()
    if current is None or not is_pathologist(own_roles(current)):
        raise PermissionDenied(NOT_ALLOWED)
    if not has_capability(current, SIGN_OUT_CAPABILITY):
        raise PermissionDenied(NO_CAPABILITY)
    case_id = _pk(case_id, Case, "case")
    target_id = _pk(target_id, ReportVersion, "target")
    case = (
        with_status(Case.objects.filter(pk=case_id, pk__in=readable_cases(current)))
        .only("pk", "revision")
        .first()
    )
    if case is None:
        raise _changed_addendum()
    report = Report.objects.filter(case_id=case.pk).first()
    preview, _, _, _ = _proposal(
        current,
        case,
        report,
        target_id,
        checked_text(text, "text", ADDENDUM_TEXT_MAX),
        checked_text(results, "results", ADDENDUM_RESULTS_MAX, required=False),
        referral=_referral(current, case.pk, referral_source_id, completion_id),
        completion=_completion(current, case.pk, completion_id),
    )
    return preview


@sensitive_variables()
def sign_addendum(
    *,
    actor,
    case_id,
    target_id,
    text,
    results="",
    completion_id=None,
    referral_source_id=None,
    password,
    otp=None,
    seen,
    remote_site=None,
):
    """Confirm and issue the addition exactly as reviewed, without changing the case or R1."""
    request = _signer(actor)
    case_id = _pk(case_id, Case, "case")
    target_id = _pk(target_id, ReportVersion, "target")
    text = checked_text(text, "text", ADDENDUM_TEXT_MAX)
    results = checked_text(
        results, "results", ADDENDUM_RESULTS_MAX, required=completion_id is not None
    )
    if not isinstance(seen, str) or len(seen) != 64 or not seen.isascii():
        raise _changed_addendum()
    password = _typed("password", password, required=True, messages=ADDENDUM_REQUIRED)
    otp = _typed("otp", otp, required=False, messages=ADDENDUM_REQUIRED)
    remote_site_id = remote_sites.chosen(remote_site)
    verified = _confirm_signer(request, actor.pk, password, otp, messages=ADDENDUM_REQUIRED)
    with transaction.atomic(durable=True), _held_signer(actor, verified) as current:
        if not has_capability(current, SIGN_OUT_CAPABILITY):
            raise PermissionDenied(NO_CAPABILITY)
        if referral_source_id is not None:
            require_capability(current, PATIENT_CAPABILITY)
        held = document.hold_sources(case_id)
        if held is None:
            raise _changed_addendum()
        case, _ = lock_case_parts(actor=current, case_id=case_id, open_only=False, clinical=True)
        referral = _referral(current, case.pk, referral_source_id, completion_id, lock=True)
        completion = _completion(current, case.pk, completion_id, lock=True)
        report = (
            Report.objects.select_for_update()
            .filter(case_id=case.pk, case_id__in=readable_cases(current))
            .first()
        )
        # As for R1, decide under the case and report locks. Grant end dates use
        # the signing transaction's start throughout (accounts.grant_ends).
        if not has_capability(current, SIGN_OUT_CAPABILITY):
            raise PermissionDenied(NO_CAPABILITY)
        if not held.same_case_rows(document.sources_of(case.pk)):
            raise _changed_addendum()
        preview, body, call_recorded_at, marker_recorded_at = _proposal(
            current,
            case,
            report,
            target_id,
            text,
            results,
            completion=completion,
            referral=referral,
            verified=verified,
        )
        if not hmac.compare_digest(seen, preview.seen):
            raise _changed_addendum()
        return _write(
            current,
            case.pk,
            body,
            preview.signer,
            preview.destinations,
            call_recorded_at=call_recorded_at,
            marker_recorded_at=marker_recorded_at,
            report=report,
            supplements_id=target_id,
            completion=completion,
            referral=referral,
            remote_site_id=remote_site_id,
        )
