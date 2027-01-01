"""Access records: a record of each sensitive read (core.models.AccessRecord).

Feature work decides which reads are sensitive and calls `note` for them: a page that shows a
record whose reads the laboratory must be able to trace (kind RECORD), its change history
(HISTORY) or who opened it (ACCESS), and every file download (FILE, attachments.views). Not
recorded: rows shown in a list, a search or its text, and a HEAD request, which answers without the
page.

Each record holds the account that made the request (as signed in when its view was called), the
capacity it read in (laboratory staff or client portal; an account's kind never changes), what was
read (the kind and the record, as its model label and primary key), for a portal account the
organization it belonged to then, the request ID (core.request_logging) and the time by the
database's clock. Never what was shown: no title, text,
file name or value, and nothing about the record is logged.

A view, or a template tag drawing part of a page, calls `note` once access has been decided and
what it shows has been read, so a refusal (404, 403) or a redirect to confirm it is you first
notes nothing. Two middlewares write the notes only with the answer they belong to:
AccessBindMiddleware, the innermost, moves what the view noted onto the answer the view returned,
and forgets it when the view raised instead (whatever answer the error then becomes);
AccessRecordMiddleware, outside the session middleware, writes in one statement the notes the
answer it is about to send still carries, after any reading the page was drawn in has ended (a page
drawn in core.concurrency.one_reading writes nothing inside it). An answer another layer put in the
view's place (the session ended in another tab, say, so Django answers 400 instead) carries no
notes and records nothing; so does an answer of 500 or more. When the write fails, the answer is
not sent: the request fails as a server error, so nothing is shown without its record. The record
is written after the page was drawn and before it is sent; a browser that drops the connection
meanwhile still leaves the record.

`keep` hands the same two middlewares a row of another append-only history table, written with the
answer on the same terms.

One exception: a read that a use of emergency access let a staff account make. Its record is the
record of the decision (record_now, note_read): written in the transaction that decided it, while
the use is held, so ending or reviewing the use waits for it and the review sees it; dated by the
decision's own clock (the one reading taken after the use's lock, emergency.access.locked_grant),
not by the insert; and the view produces its answer inside that same transaction, so a failure in
producing it rolls the record back with it. A write that fails still fails the answer. What remains:
a failure after the view has returned its answer (the session or the transport replacing it, an
HTTP 400 when the session cannot be saved, say) leaves the read recorded. The history may then show
a read the browser did not receive, never the reverse.

A second: a case an AI assistant opened as a staff account (assistants.case_lookups). Its record
is written in the transaction that authorized and records the call (record_assistant_read), marked
with the assistant's connection, before the answer is built from what was read.
"""

from datetime import datetime

from django.db import transaction

from core.models import AccessCapacity, AccessKind, AccessRecord

PENDING = "_vr_access_pending"
# The account the request was made by, as signed in when its view was called (AccessBindMiddleware):
# every record of the request names it. A page that signs the browser out while it is drawn
# (request.user then turns anonymous) is still recorded for it. Not covered: code that signs
# another account in during the request (nothing in this release does) is not followed.
ACCOUNT = "_vr_access_account"
# The notes moved onto the answer the view returned (AccessBindMiddleware).
CARRIED = "_vr_access_records"
# What to do once the records an answer carries are written (after_written).
AFTER = "_vr_access_after"


def carries(response):
    """Whether `response` carries records still to be written before it is sent."""
    return bool(getattr(response, CARRIED, None))


def after_written(response, action):
    """Run `action` once the records `response` carries are written (AccessRecordMiddleware) and
    only if the answer's status, as it then stands, is below 400 (a successful answer or a
    redirect): never for a HEAD request, an answer of 500 or more, a write that fails, or a client
    error whose records were written. A list's sort saved for an answer (core.preferences) is then
    saved only for an answer that is sent and succeeded."""
    actions = getattr(response, AFTER, None)
    if actions is None:
        actions = []
        setattr(response, AFTER, actions)
    actions.append(action)


def capacity_of(account):
    """The capacity `account` reads in: a client portal account reads as the client. An account's
    kind never changes (accounts.models), so the account as read for the page decides."""
    return AccessCapacity.CLIENT if account.client_id is not None else AccessCapacity.LABORATORY


def _patient(target, patient_id):
    """The internal key from the original reading. Never look up a movable record here or at
    insert time: either could already see the case on another patient."""
    if target._meta.label_lower == "patients.patient":
        return target.pk
    if patient_id is None and target._meta.label_lower == "cases.case":
        # A detached Case(pk=..., patient_id=...) can carry the original reading too.
        # getattr would issue a fresh query on a deferred Case and could see a later move.
        return vars(target).get("patient_id")
    return patient_id


def _client_at_read(request, account):
    """The organization a portal account read for, None for staff: as the page's own reading found
    the account (core.concurrency.reading_account), which decided what it could read."""
    user = getattr(request, "user", None)
    return (user if getattr(user, "pk", None) == account.pk else account).client_id


def note(request, kind, *, target, account=None, patient_id=None):
    """Note that the request read `kind` of `target`, a saved model instance (for a file, the
    Attachment). The record names the account that made the request (ACCOUNT), or `account`
    where a caller without the middleware gives one. Written with the answer the view returns (see
    the module's docstring). The same read noted twice in one request is recorded once. A read an
    emergency access use gave is never noted: it is recorded at once (record_now). Pass the
    internal `patient_id` the reading saw for a record that can move to another patient."""
    if kind not in AccessKind.values:
        raise ValueError(f"Unknown access kind {kind!r}.")
    if target is None or target.pk is None:
        raise ValueError("An access record names a saved record.")
    # The account captured when the view was called wins; `account` only stands in for it where
    # no middleware captured one (no shipped view passes it).
    account = request.__dict__.get(ACCOUNT) or account or getattr(request, "user", None)
    if getattr(account, "pk", None) is None:
        return  # nobody was signed in: nothing of the record was drawn
    object_type, object_id = target._meta.label_lower, str(target.pk)
    pending = request.__dict__.setdefault(PENDING, {})
    key = (account.pk, kind, object_type, object_id)
    if key in pending:
        return
    pending[key] = AccessRecord(
        account_id=account.pk,
        capacity=capacity_of(account),
        kind=kind,
        object_type=object_type,
        object_id=object_id,
        patient_at_read_id=_patient(target, patient_id),
        client_at_read_id=_client_at_read(request, account),
        request_ref=getattr(request, "request_id", "") or "",
    )


def record_now(request, kind, *, target, emergency_use, decided_at, patient_id=None):
    """Write the record of a read that an emergency access use let a staff account make: the
    record of the decision, written now, in the transaction that decided it, while the use is held
    FOR SHARE (emergency.access.locked_grant), instead of with the answer (note). Whatever waits
    for the use (ending it, reviewing it) then finds the record. Dated `decided_at`, the decision's
    own clock (read after the use's lock), never the insert's. The view produces its answer inside
    the same transaction, so a failure producing it rolls the record back; a write that fails fails
    the transaction, and with it the answer. A failure after the view returned leaves the record
    (see the module's docstring). Only a staff read, marked with its use (by id)."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Record the read in the transaction that decided it.")
    if kind not in AccessKind.values:
        raise ValueError(f"Unknown access kind {kind!r}.")
    if target is None or target.pk is None:
        raise ValueError("An access record names a saved record.")
    if isinstance(emergency_use, bool) or not isinstance(emergency_use, int):
        raise TypeError("An emergency access use is named by its id.")
    if not isinstance(decided_at, datetime) or decided_at.tzinfo is None:
        raise TypeError("A read is dated by its decision's own clock.")
    account = request_account(request)
    if account is None or account.client_id is not None:
        raise ValueError("Only a staff read is marked with an emergency access use.")
    AccessRecord.objects.create(
        account_id=account.pk,
        capacity=AccessCapacity.LABORATORY,
        kind=kind,
        object_type=target._meta.label_lower,
        object_id=str(target.pk),
        request_ref=getattr(request, "request_id", "") or "",
        emergency_use_id=emergency_use,
        patient_at_read_id=_patient(target, patient_id),
        occurred_at=decided_at,
    )


def record_assistant_read(kind, *, target, account, connection_id, patient_id=None):
    """Write the record of a read an assistant made as `account` (a staff account) through
    connection `connection_id` (assistants.registry), marked with that connection: written now, in
    the transaction that authorized the call and records it, so the answer is built only with its
    record and a failure rolls both back. Dated by the database's clock at insert. Emergency access
    never applies through an assistant."""
    from core.request_logging import current_request_id

    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Record an assistant's read in the transaction of its call.")
    if kind not in AccessKind.values:
        raise ValueError(f"Unknown access kind {kind!r}.")
    if target is None or target.pk is None:
        raise ValueError("An access record names a saved record.")
    if isinstance(connection_id, bool) or not isinstance(connection_id, int):
        raise TypeError("An assistant connection is named by its id.")
    if getattr(account, "pk", None) is None or account.client_id is not None:
        raise ValueError("Only a staff read is marked with an assistant connection.")
    AccessRecord.objects.create(
        account_id=account.pk,
        capacity=AccessCapacity.LABORATORY,
        kind=kind,
        object_type=target._meta.label_lower,
        object_id=str(target.pk),
        request_ref=current_request_id() or "",
        assistant_connection_id=connection_id,
        patient_at_read_id=_patient(target, patient_id),
    )


def note_read(request, kind, *, target, emergency_use=None, patient_id=None):
    """A sensitive read. `emergency_use` is the use as its locked decision gave it (emergency.
    access.locked_grant: its `pk`, and `decided_at`, the decision's clock) when one let the read:
    recorded now, in its transaction, dated by that decision (record_now). Otherwise noted to be
    written with the answer (note)."""
    if emergency_use is None:
        note(request, kind, target=target, patient_id=patient_id)
    else:
        record_now(
            request,
            kind,
            target=target,
            emergency_use=emergency_use.pk,
            decided_at=emergency_use.decided_at,
            patient_id=patient_id,
        )


def request_account(request):
    """The account the request was made by, as signed in when its view was called (ACCOUNT), or
    the request's user where no middleware captured one; None when nobody is signed in."""
    account = request.__dict__.get(ACCOUNT) or getattr(request, "user", None)
    return account if getattr(account, "pk", None) is not None else None


def keep(request, record):
    """Write `record`, an unsaved row of another append-only history table, with the answer the
    view returns, as the access records `note` adds are (see the module's docstring): bound to that
    answer, forgotten when the view raises, not written for a HEAD request or an answer of 500 or
    more, and written before the answer is sent, which fails if the write fails."""
    request.__dict__.setdefault(PENDING, {})[("kept", id(record))] = record


def noted(request):
    """What the request has noted so far and not yet bound to an answer (for tests)."""
    return list(request.__dict__.get(PENDING, {}).values())


def write(request, records=None):
    """Write `records` (by default what `request` has noted and kept and not yet bound to an
    answer): one statement for each table, in one transaction when there are several. Raises what
    the database raises: the caller must not send what was read without its record."""
    if records is None:
        records = list(request.__dict__.pop(PENDING, {}).values())
    by_model = {}
    for record in records:
        by_model.setdefault(type(record), []).append(record)
    if len(by_model) == 1:
        [(model, rows)] = by_model.items()
        model.objects.bulk_create(rows)
    elif by_model:
        with transaction.atomic():  # all of them or none
            for model, rows in by_model.items():
                model.objects.bulk_create(rows)


class AccessBindMiddleware:
    """The innermost middleware: binds what the view noted to the answer it returned, and forgets
    it when the view raised (process_exception runs before Django turns the exception into an
    error answer). Not covered: this release's views draw their pages at once; a deferred template
    response whose template-response hook or post-render callback (a deployment's own) replaces or
    rewrites the page binds the notes to the answer Django ends with, whatever it shows."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        pending = request.__dict__.pop(PENDING, None)
        if pending:
            setattr(response, CARRIED, list(pending.values()))
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            request.__dict__[ACCOUNT] = user
        return None

    def process_exception(self, request, exception):
        request.__dict__.pop(PENDING, None)


class AccessRecordMiddleware:
    """Writes the access records the answer about to be sent carries (see the module's
    docstring). Placed inside RequestLogMiddleware, so a failed write is logged with the request's
    ID, and outside the session middleware and everything else that can put another answer in the
    view's place."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        carried = getattr(response, CARRIED, None)
        if not carried:
            return response
        setattr(response, CARRIED, None)
        actions = getattr(response, AFTER, None) or []
        setattr(response, AFTER, None)
        if request.method == "HEAD" or response.status_code >= 500:
            return response  # nothing of the page is sent
        write(request, carried)
        if response.status_code < 400:  # as another layer may have left it
            for action in actions:
                action()
        return response
