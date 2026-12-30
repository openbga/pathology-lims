"""A review signs the exact bounded selection the reviewer saw.

A later insert (including the reviewer opening the report) is outside that selection. A
different status, attribution or read count on a selected row invalidates it. The service
issues the selection itself, binds it to its reviewer and filters, and consumes its random
submission key once. The administrator's separate review of each emergency use is unchanged.
"""

import hashlib
import json
import uuid

from allauth.core import context
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from accounts import confirmation
from accounts.acting import hold_actor, share_access
from accounts.models import User
from cases.models import Case
from core import signoffs
from core.audit import record_event
from core.concurrency import at_read_committed
from core.models import SignOffMeaning
from core.request_logging import current_request_id
from emergency import access as emergency_access
from emergency.models import EmergencyUse
from jobs.locks import share_lock
from patients.models import Patient

from .models import MAX_EVIDENCE, MAX_TEXT, Finding
from .permissions import require_reviewer
from .selectors import instant, selection

SALT = "access_review.findings"
MAX_AGE = 8 * 60 * 60
STALE = (
    "The selection changed or its eight hours ran out. Nothing was signed. "
    "Read the entries shown now before signing again."
)
DUPLICATE = "You already signed these findings. Check Signed findings for the saved review."
CHANGED = "Your password or authenticator changed. Check the entries and sign again."
SIGNED = "access_review.signed"


def _digest(facts):
    content = json.dumps(facts, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def _dependencies(rows):
    """Lock only the subjects of this page, in the order used by a case move."""
    return {
        "people": sorted({row["person_id"] for row in rows}),
        "patients": sorted(
            {
                row[key]["pk"]
                for row in rows
                for key in ("patient", "previous", "also_held", "peer_case_patient")
                if row.get(key)
            }
        ),
        "cases": sorted(
            {row[key] for row in rows for key in ("case_id", "peer_case_id") if row.get(key)}
            | {case["id"] for row in rows for case in row.get("cases", ())}
        ),
        "uses": sorted({row["use_id"] for row in rows if row["use_id"]}),
    }


def review_page(reader, scope):
    """Issue a claim only on the selection authorized for this reader in this reading."""
    facts = selection(reader, scope)
    if not facts["rows"]:
        return facts, None
    claim = {
        "reviewer": reader.pk,
        "submission": str(uuid.uuid4()),
        "scope": scope,
        "shown": instant(timezone.now()),
        "keys": [f"{row['source']}:{row['id']}" for row in facts["rows"]],
        "digest": _digest(facts),
        "hold": _dependencies(facts["rows"]),
    }
    facts["shown"] = claim["shown"]
    return facts, signing.dumps(claim, salt=SALT, compress=True)


def _verify_claim(value, actor, scope):
    if not isinstance(value, str) or len(value) > MAX_EVIDENCE:
        raise ValidationError(STALE)
    try:
        claim = signing.loads(value, salt=SALT, max_age=MAX_AGE)
    except signing.BadSignature:
        raise ValidationError(STALE) from None
    if (
        claim["reviewer"] != actor.pk
        or claim["scope"] != scope
        or not 1 <= len(claim["keys"]) <= 100
    ):
        raise ValidationError(STALE)
    return claim


@sensitive_variables()
def _confirm(request, actor, password, code):
    """A signature always needs fresh factors. Commit failures to the sign-in history even
    when the signing is refused. Never cache this proof as a session confirmation."""
    state = confirmation.read(actor)
    if not state.password:
        raise ValidationError(confirmation.NO_METHOD)
    if not isinstance(password, str) or not password:
        raise ValidationError({confirmation.PASSWORD_FIELD: "Enter your password to sign."})
    if state.app and (not isinstance(code, str) or not code):
        raise ValidationError({confirmation.CODE_FIELD: "Enter a code to sign."})
    failure = None
    with transaction.atomic(durable=True):
        try:
            verified = confirmation.verify(
                request, actor, password=password, code=code if state.app else None, asked=state
            )
        except confirmation.NotConfirmed as refusal:
            failure = refusal
        else:
            if verified.code_form is not None:
                verified.code_form.authenticator.record_usage()
    if failure is not None:
        if failure.kind == confirmation.NotConfirmed.PASSWORD:
            raise ValidationError({confirmation.PASSWORD_FIELD: failure.error})
        if failure.kind == confirmation.NotConfirmed.CODE:
            raise ValidationError({confirmation.CODE_FIELD: failure.error})
        raise ValidationError(failure.error)
    return verified


@sensitive_variables()
def _held_reviewer(actor, claim, verified):
    if not at_read_committed():
        raise ValidationError("Signing needs READ COMMITTED isolation. Nothing was signed.")
    dependencies = claim["hold"]
    people = [actor.pk, *dependencies["people"]]
    share_access(people)
    current = hold_actor(actor)
    require_reviewer(current)
    share_lock(User, people)
    share_lock(Patient, dependencies["patients"])
    share_lock(Case, dependencies["cases"])
    # An emergency read takes FOR SHARE. Wait for it and exclude new decisions until commit.
    list(
        EmergencyUse.objects.select_for_update()
        .filter(pk__in=dependencies["uses"])
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    current.refresh_from_db()
    require_reviewer(current)
    state = confirmation.read(current)
    if (
        not constant_time_compare(state.password_hash or "", verified.password_hash or "")
        or state.apps != verified.state.apps
        or (
            verified.code_form is not None
            and verified.code_form.authenticator.pk not in state.authenticators
        )
    ):
        raise ValidationError(CHANGED)
    return current


@sensitive_variables()
def _write(current, facts, at):
    # The signature names the finding and the immutable finding names that signature. Reserve
    # the key without a mutable, unsigned intermediate row (as for a signed report version).
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [Finding._meta.db_table])
        pk = cursor.fetchone()[0]
    signature = signoffs.sign(
        signer=current,
        meaning=SignOffMeaning.REVIEWED,
        record_type=Finding._meta.label_lower,
        record_id=pk,
        facts=facts,
        signed_at=at,
        request_ref=current_request_id(),
    )
    finding = Finding.objects.create(
        pk=pk, submission=facts["submission"], signature=signature, rows=len(facts["rows"])
    )
    record_event(
        actor=current,
        action=SIGNED,
        obj=finding,
        after={"number": finding.number, "signature": signature.pk, "entries": finding.rows},
    )
    return finding


@sensitive_variables()
def sign_findings(*, actor, scope, evidence, findings, password, code=None):
    request = context.request
    if (
        not isinstance(actor, User)
        or not actor.pk
        or getattr(getattr(request, "user", None), "pk", None) != actor.pk
    ):
        raise PermissionDenied
    current = User.objects.filter(pk=actor.pk).first()
    require_reviewer(current)
    claim = _verify_claim(evidence, current, scope)
    if (
        not isinstance(findings, str)
        or not findings.strip()
        or len(findings) > MAX_TEXT
        or "\x00" in findings
    ):
        raise ValidationError({"findings": f"Enter your findings in up to {MAX_TEXT} characters."})
    if Finding.objects.filter(submission=claim["submission"]).exists():
        raise ValidationError(DUPLICATE)
    verified = _confirm(request, current, password, code)
    with transaction.atomic(durable=True):
        current = _held_reviewer(current, claim, verified)
        claim = _verify_claim(evidence, current, scope)
        # Lock waits can outlast an emergency use. Its status and the signature must
        # describe the same decision, after the wait, on the database clock.
        at = emergency_access.decision_time()
        facts = selection(current, scope, keys=claim["keys"], at=at)
        if not constant_time_compare(_digest(facts), claim["digest"]):
            raise ValidationError(STALE)
        facts.update(
            shown=claim["shown"], submission=claim["submission"], findings=findings.strip()
        )
        try:
            with transaction.atomic():
                return _write(current, facts, at)
        except IntegrityError:
            if Finding.objects.filter(submission=claim["submission"]).exists():
                raise ValidationError(DUPLICATE) from None
            raise
