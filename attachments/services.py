"""Attachments are added with a change to their record and withdrawn by a supervisor; nothing else
changes them.

A host feature stores the files of a change with `attach`, inside the transaction that saves the
change, so the change and its files commit together or not at all. An attachment audit
names the owner. Outside reports omit file details that could identify a patient.

Who may read a file is decided here once (`readable_attachment`, from the owner's registered
selector, attachments.owners) and used by the download view.
"""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import BigIntegerField, Subquery, Value
from django.utils import timezone

from accounts.acting import hold_actor
from accounts.roles import has_role, require_staff
from core.audit import record_event
from core.patient_information import may_view

from .inspection import Inspected, inspect_bytes
from .limits import human_size, max_entry_bytes, max_files
from .models import Attachment, AttachmentBlob
from .owners import kind_of, label_of

# Staff who withdraw files, and who still download a withdrawn one.
WITHDRAW_ROLES = ("supervisor",)


def is_portal_account(user):
    return user.is_authenticated and user.client_id is not None


def may_withdraw(user):
    return not is_portal_account(user) and has_role(user, *WITHDRAW_ROLES)


def check_batch(files):
    """Count, type and size of the files of one change, worked out again from their bytes.

    The service never trusts an inspected object's recorded size, checksum or type, nor the
    limits in force when it was inspected: each file is inspected again under the current
    limits, and the result is what is stored."""
    files = list(files or ())
    if len(files) > max_files():
        raise ValidationError(f"Attach at most {max_files()} files at a time.", code="count")
    for item in files:
        if not isinstance(item, Inspected):
            raise TypeError("Pass files through attachments.inspection first.")
    total = sum(len(item.data) for item in files)
    if total > max_entry_bytes():
        raise ValidationError(
            f"The files add up to {human_size(total)}; the limit is {human_size(max_entry_bytes())}"
            " at a time.",
            code="total",
        )
    return [inspect_bytes(item.name, bytes(item.data)) for item in files]


def _audit_payload(attachment):
    owner = {"owner_type": attachment.owner_type, "owner_id": attachment.owner_id}
    if kind_of(attachment.owner_type).private_read is not None:
        return owner
    return {
        **owner,
        "size": attachment.size,
        "content_type": attachment.content_type,
        "sha256": attachment.sha256,
    }


def attach(*, actor, owner, files):
    """Store `files` (from attachments.inspection) on `owner`, a saved record of a registered kind,
    in the caller's transaction: the change that the files come with. Refused outside a
    transaction, for a kind not registered, when its `changeable` refuses the record (a closed
    case: ValidationError, said first), and when the kind's `attachable` refuses `actor`."""
    if not connection.in_atomic_block:
        raise RuntimeError("Files are attached in the transaction of the change they come with.")
    kind = kind_of(label_of(owner))
    if kind.changeable is not None:
        # The record first: one whose files no longer change (a closed case) is refused before
        # any file is read.
        kind.changeable(owner.pk)
    files = check_batch(files)
    if not files:
        return []
    if not kind.attachable(actor, owner):
        raise PermissionDenied("You cannot add files to this record.")
    stored = []
    for item in files:
        attachment = Attachment.objects.create(
            owner_type=kind.label,
            owner_id=str(owner.pk),
            original_name=item.name,
            extension=item.extension,
            content_type=item.content_type,
            size=item.size,
            sha256=item.sha256,
            uploaded_by=actor,
        )
        AttachmentBlob.objects.create(attachment=attachment, data=item.data)
        record_event(
            actor=actor, action="attachment.added", obj=attachment, after=_audit_payload(attachment)
        )
        stored.append(attachment)
    return stored


def patient_grant(user, attachment, *, locked=False):
    """What lets `user` see the patient information of `attachment`'s record: True for the
    capability (may_view), else the kind's own `patient_grant` (attachments.owners), else None.
    With `locked`, decided inside the download's transaction with the account held."""
    kind = kind_of(attachment.owner_type)
    if may_view(user):
        return True
    if kind.patient_grant is None:
        return None
    return kind.patient_grant(user, attachment.owner_id, locked) or None


def _owner_readable(user, attachment, *, download=False, locked=False):
    """What lets `user` reach `attachment`'s record: None when nothing does. A kind holding
    patient information also needs the capability or, for a download, the kind's own grant
    (patient_grant); withdrawing a file needs the capability."""
    kind = kind_of(attachment.owner_type)
    grant = True
    if kind.patient_information:
        if download:
            grant = patient_grant(user, attachment, locked=locked)
        elif not may_view(user):
            grant = None
        if not grant:
            return None
    return grant if kind.readable(user).filter(pk=attachment.owner_id).exists() else None


@transaction.atomic
def withdraw_attachment(*, actor, attachment_id, reason, shown=None):
    """A supervisor withdraws a file with a reason. Clients no longer reach it; staff see it
    labelled; only supervisors can still download it. A record whose files no longer change (its
    kind's `changeable`: a closed case) refuses it with a ValidationError."""
    # A caller may still have the instance it read before an account change.
    actor = hold_actor(actor)
    if actor is None:
        raise PermissionDenied("Only a supervisor can withdraw a file.")
    require_staff(actor)
    if not may_withdraw(actor):
        raise PermissionDenied("Only a supervisor can withdraw a file.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    # The owner's own rule first, under the lock it decides with (a closed case takes no file and
    # gives none up, its share lock taken before the file's: cases.apps), then the file itself.
    owned = Attachment.objects.filter(pk=attachment_id).values("owner_type", "owner_id").first()
    if owned is None:
        raise Attachment.DoesNotExist
    try:
        kind = kind_of(owned["owner_type"])
    except LookupError as error:
        raise Attachment.DoesNotExist from error
    if kind.private_read is not None and not may_view(actor):
        raise Attachment.DoesNotExist
    if kind.changeable is not None:
        kind.changeable(owned["owner_id"])
    attachment = Attachment.objects.select_for_update().get(pk=attachment_id)
    if not _owner_readable(actor, attachment):
        raise Attachment.DoesNotExist
    if attachment.withdrawn_at is not None:
        raise ValidationError("This file was already withdrawn.")
    if kind.check_withdrawal is not None:
        kind.check_withdrawal(actor, attachment, shown)
    elif shown is not None:
        raise ValidationError("This confirmation belongs to another kind of record.")
    attachment.withdrawn_at = timezone.now()
    attachment.withdrawn_by = actor
    attachment.withdrawal_reason = reason
    attachment.save(update_fields=["withdrawn_at", "withdrawn_by", "withdrawal_reason"])
    record_event(
        actor=actor,
        action="attachment.withdrawn",
        obj=attachment,
        before={"withdrawn": False},
        after={"withdrawn": True, **_audit_payload(attachment)},
        reason="" if kind.private_read is not None else reason,
    )
    return attachment


def readable_attachment(user, attachment_id):
    """The attachment `user` may download, or ObjectDoesNotExist (the view's 404).

    Its owner must be among the records the owner kind's `readable` gives `user`. A portal account
    never reaches a withdrawn file (indistinguishable from a missing one); other staff than
    supervisors are refused one (PermissionDenied: they can see that it exists). For a record
    holding patient information, only "Can view patient information" counts (the withdrawal page);
    a download also takes the kind's own grant (downloadable_attachment)."""
    return _readable(user, attachment_id, download=False, locked=False)[0]


def downloadable_attachment(user, attachment_id, *, locked=False):
    """(the attachment `user` may download, what lets it), or ObjectDoesNotExist: as
    readable_attachment, with a kind's own patient grant (attachments.owners) counting for a
    download. The grant is True for anything but a grant the kind gave (an emergency access use,
    which marks the download's access record). With `locked`, decided inside the download's
    transaction with the account held."""
    return _readable(user, attachment_id, download=True, locked=locked)


def _readable(user, attachment_id, *, download, locked):
    if not is_portal_account(user):
        # The role check comes before any lookup, so an account without a role learns nothing
        # about which files exist.
        require_staff(user)
    attachment = Attachment.objects.get(pk=attachment_id)
    try:
        if not download and kind_of(attachment.owner_type).private_read is not None:
            raise Attachment.DoesNotExist
        grant = _owner_readable(user, attachment, download=download, locked=locked)
    except LookupError as error:  # its kind is no longer registered
        raise Attachment.DoesNotExist from error
    if not grant:
        raise Attachment.DoesNotExist
    if attachment.withdrawn_at is not None:
        if is_portal_account(user):
            raise Attachment.DoesNotExist
        if not may_withdraw(user):
            raise PermissionDenied("This file was withdrawn; only a supervisor can download it.")
    return attachment, grant


def file_bytes(attachment):
    """The bytes of one attachment the caller has already authorized."""
    return file_read(attachment)[0]


def file_read(attachment):
    """Authorized bytes and, for a case file, the patient key in that same statement. A move
    may commit between statements even in the transaction deciding a protected download."""
    from django.apps import apps

    try:
        kind = kind_of(attachment.owner_type)
    except LookupError:
        raise Attachment.DoesNotExist from None
    if kind.private_read is not None:
        raise Attachment.DoesNotExist
    path = {
        "cases.case": "patient_id",
        "histology.grossing": "part__case__patient_id",
        "requisitions.oralrequest": "case__patient_id",
    }.get(attachment.owner_type)
    patient = Value(None, output_field=BigIntegerField())
    if path:
        owner = apps.get_model(attachment.owner_type)
        patient = Subquery(owner.objects.filter(pk=attachment.owner_id).values(path))
    try:
        # Bind the owner to the stored row, even for a caller holding a stale instance.
        return (
            AttachmentBlob.objects.filter(
                attachment__owner_type=kind.label, attachment__owner_id=attachment.owner_id
            )
            .values_list("data", patient)
            .get(attachment=attachment)
        )
    except ObjectDoesNotExist as error:
        raise Attachment.DoesNotExist from error
