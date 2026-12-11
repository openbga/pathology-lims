"""Signing out a case: the pathologist's signature that releases the case's report.

`sign_out(actor=, case_id=, password=, otp=None, seen=)` signs out case `case_id` as `actor`, who
types their password again (and a code from their authenticator app where the account has one).
The signature writes the report's original version (reports.models: `S26-000123-R1`), its frozen
content and PDF with their checksums, the sign-off that signed it (core.signoffs, meaning Signed
out) and an audit event, in one transaction: if any step fails, none of them is written. Release
is the signing: the version is the released report from its commit on (roadmap open decision 7:
no hold). The case is then Signed out (reports.stage), a closed stage.

Who signs, and when. Only the case's pathologist, for themselves: the case's current assignment
(signout.models) is the signer; the signer holds the Pathologist role itself and the capability
Can sign out cases (accounts.roles, `sign_out_cases`) as the account is held; the signer is the
account signed in on the request (allauth's request context), so nobody signs for another account.
The case is Ready for review (histology.status: every slide checked, not sent back), every part is
covered by a diagnosis draft in force (signout.diagnosis), and the case has no report version yet.
Each is decided from readings taken under the locks below, and refused with a message.

What was signed. `seen` is the sign page's claim of the content it previewed
(reports.selectors.preview_content: reports.content.seen_claim of the same builder, a keyed digest,
never the bare checksum, which would let someone who knows a patient confirm a guess). The content
is built again from the rows the sign-out holds; if its claim differs, the case changed since the
page was drawn and nothing is signed. The signed content adds the signer and the moment of
signing; the PDF is rendered from it alone (reports.render). The sign-off's signed facts name the
case number, the version number and the checksums of the content and the PDF; the audit event the
version's number, sequence and kind, the checksums, the PDF's size, the sign-off and the time.
Neither names the patient or carries any of the content.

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
2. the rows outside the case tree that the content names, FOR SHARE (reports.content.hold_sources):
   the patient's identifier schemes by id, the patient, its active identifiers by id, the client
   organization, its site, the ordering clinician, then the laboratory;
3. the case row FOR UPDATE, then its parts in letter order (cases.services.lock_case_parts): every
   change of a case's slides, assignments and drafts takes the case row first, so what the
   sign-out reads of them under it is what is committed;
4. the case's assignments by sequence, its diagnosis drafts by id, then their part links in force
   by id, FOR SHARE;
5. the case's report row, FOR UPDATE, when it has one (none until it is signed out).

It then reads the case's references again: a case that names another patient, organization, site
or clinician by then is refused as changed.

Patient information. The content and the PDF hold the patient's identity (a medical record, marked
as patient information, reports.apps). What leaves this module is the version's facts
(reports.selectors.VersionFacts): number, signer and time, never content, and the checksums only to
a signer who holds Can view patient information. Every function
here that holds the password, the code or the content keeps its variables out of error reports.
"""

import hashlib
import hmac
import re

from allauth.core import context
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone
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
from jobs.locks import hold_group_names, share_lock
from signout.models import Assignment, Diagnosis, DiagnosisPart
from signout.permissions import is_pathologist

from . import content as document
from .models import Report, ReportFile, ReportVersion, VersionKind
from .render import render_pdf
from .rules import NOT_ALLOWED, refusals
from .selectors import facts_by_pk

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
NO_PASSWORD = (
    "Your account has no password, so it cannot sign. Set a password on Change password first."
)
FACTORS_CHANGED = (
    "Your password or authenticator changed while you were signing. Nothing was signed; sign again."
)
CHANGED = (
    "This case changed since you opened it, so its report would not be what you read. Nothing "
    "was signed: read the report again, then sign."
)
NO_LABORATORY = (
    "The laboratory's profile is not recorded, so the report has no laboratory to name. Ask an "
    "administrator to record it."
)
NOT_RENDERED = (
    "The report's PDF could not be made, so nothing was signed. Try again; if it fails again, "
    "tell your administrator."
)
CHECKSUM = re.compile(r"[0-9a-f]{64}")
AUDIT_ACTION = "report.signed_out"
RECORD_TYPE = "reports.reportversion"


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
    """The claim the sign page carried: 64 lower-case hexadecimal digits. Anything else cannot
    say what the signer read, so it is refused as a change."""
    if not isinstance(value, str) or not CHECKSUM.fullmatch(value):
        raise ValidationError(CHANGED, code="changed")
    return value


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
            case, parts = lock_case_parts(actor=current, case_id=case_id)
        except ValidationError as exc:
            raise ValidationError(NO_CASE) from exc
        assignment, covered = _hold_tree(case)
        report = Report.objects.filter(case_id=case.pk).select_for_update().first()
        signed_number = (
            ReportVersion.objects.filter(report=report).values_list("number", flat=True).first()
            if report is not None
            else None
        )
        # The decision, from the readings under the locks: the roles and the grant as held now.
        problems = refusals(
            signer_pk=current.pk,
            roles=hold_group_names(current.pk, mode="key share"),
            capability=has_capability(current, SIGN_OUT_CAPABILITY),
            status=case.status,
            assignment=assignment,
            uncovered=[part.designator for part in parts if part.pk not in covered],
            signed_number=signed_number,
        )
        if problems:
            raise problems[0]
        if not held.same_case_rows(document.sources_of(case.pk)):
            raise ValidationError(CHANGED, code="changed")
        try:
            body = document.build(
                case.pk,
                sequence=1,
                kind=VersionKind.ORIGINAL,
                identifiers=held.identifier_ids,
            )
        except Lab.DoesNotExist as exc:
            raise ValidationError(NO_LABORATORY) from exc
        if not hmac.compare_digest(document.seen_claim(body), seen):
            raise ValidationError(CHANGED, code="changed")
        return _write(current, case.pk, body)


@sensitive_variables()
def _write(current, case_pk, body):
    """Sign `body` as `current` now, render it, and write the report, the sign-off, the version,
    its file and the audit event."""
    signed_at = timezone.now()
    content = document.signed(
        body, signer_id=current.pk, signer_name=signoffs.name_of(current), signed_at=signed_at
    )
    text = document.canonical(content)
    content_sha256 = document.checksum(text)
    try:
        pdf = render_pdf(content)
    except RenderError as exc:
        raise ValidationError(NOT_RENDERED, code="not_rendered") from exc
    pdf_sha256 = hashlib.sha256(pdf).hexdigest()
    number = body["version"]["number"]
    case_number = body["case"]["number"]
    report = Report.objects.create(case_id=case_pk)
    version_id = _reserve_version_id()
    # The sign-off first: the version keeps it and is never updated, and the sign-off names the
    # version by the id it is about to have.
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
    record_event(
        actor=current,
        action=AUDIT_ACTION,
        obj=version,
        after={
            "case": case_number,
            "number": number,
            "sequence": version.sequence,
            "kind": version.kind,
            "content_sha256": content_sha256,
            "pdf_sha256": pdf_sha256,
            "size": len(pdf),
            "signoff": sign_off.pk,
            "signed_at": document.iso_instant(signed_at),
        },
    )
    return facts_by_pk(version.pk, current)


@sensitive_variables("password", "otp")
def sign_out(*, actor, case_id, password, otp=None, seen):
    """Sign out case `case_id` as `actor`, the account signed in on the request, with `password`
    (and `otp`, an authenticator or recovery code, where the account has an authenticator app),
    signing the content the sign page showed (`seen`, its reports.content.seen_claim). Returns the
    new version's reports.selectors.VersionFacts, as `actor` may read them (checksums only with Can
    view patient information); raises ValidationError (keyed "password" or "otp" for a
    factor) or PermissionDenied, having signed nothing."""
    case_id = _pk(case_id, Case, "case")
    password = _typed("password", password, required=True)
    otp = _typed("otp", otp, required=False)
    seen = _seen(seen)
    request = _signer(actor)
    verified = _confirm_signer(request, actor.pk, password, otp)
    with transaction.atomic(durable=True):
        return _sign(actor, case_id, seen, verified)
