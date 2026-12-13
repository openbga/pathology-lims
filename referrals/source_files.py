"""One protected attachment per outside report. No intake filename is retained."""

import hashlib
from itertools import chain

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db.models import F, Subquery
from django.urls import reverse
from django.utils.datastructures import MultiValueDict
from django.views.decorators.debug import sensitive_variables

from attachments import owners
from attachments.inspection import extension_of, inspect_upload
from attachments.models import Attachment, AttachmentBlob
from attachments.services import check_batch
from cases.models import case_label
from cases.permissions import can_accession
from cases.selectors import case_records
from core.patient_information import mark, may_view

from .dispatch_selectors import _reader
from .models import Source, SourceWithdrawal

OWNER = Source._meta.label_lower
FILENAME = "original.pdf"
INVALID = "Choose one complete PDF within the upload limits."


def register_sources():
    mark(Source, "report_number")
    owners.register(
        OWNER,
        patient_information=True,
        private_read=_checked_file,
        readable=_readable,
        attachable=_attachable,
        changeable=_changeable,
        check_withdrawal=_check_withdrawal,
        page_url=lambda ref, user: reverse("cases:detail", kwargs={"pk": ref.case_id}),
        display_name=lambda ref: case_label(ref.number, ref.is_demonstration),
    )


def _readable(user):
    """History, including cancelled cases. Never expose a live Source or patient."""
    try:
        current = _reader(user)
        scope = case_records(current) if may_view(current) else ()
    except PermissionDenied:
        scope = ()
    return (
        Source.objects.filter(dispatch__case_id__in=scope)
        .annotate(
            case_id=F("dispatch__case_id"),
            number=F("dispatch__case__number"),
            is_demonstration=F("dispatch__case__is_demonstration"),
        )
        .values_list("pk", "case_id", "number", "is_demonstration", named=True)
    )


def files():
    return Attachment.objects.filter(owner_type=OWNER)


def _changeable(owner_id):
    """Only intake creates an empty owner. Only a pending reviewed decision opens withdrawal.

    The dedicated services already hold the actor, case, dispatch and source. The database
    requires both halves of each operation in a single transaction.
    """
    key = str(owner_id)
    if not key.isascii() or not key.isdecimal() or not 0 < int(key) <= 2**63 - 1:
        raise ValidationError("Choose the original on its send-out.")
    source = Source.objects.filter(pk=int(key), dispatch__case__cancelled_at=None)
    existing = files().filter(owner_id=key)
    if (
        key != str(int(key))
        or not source.exists()
        or (existing.exists() and not source.filter(withdrawal__isnull=False).exists())
        or existing.filter(withdrawn_at__isnull=False).exists()
    ):
        raise ValidationError("Make this change on the send-out with the current original.")


def _attachable(user, source):
    return (
        can_accession(user)
        and _readable(user).filter(pk=source.pk, actor_id=user.pk).exists()
        and not files().filter(owner_id=str(source.pk)).exists()
    )


def _check_withdrawal(actor, attachment, shown):
    if (
        not isinstance(shown, SourceWithdrawal)
        or str(shown.source_id) != attachment.owner_id
        or not SourceWithdrawal.objects.filter(
            pk=shown.pk, source_id=shown.source_id, actor=actor, submission_id=shown.submission_id
        ).exists()
    ):
        raise ValidationError("Review the original before withdrawing it.")


@sensitive_variables()
def discard_names(files):
    """Keep only whether each name was admissible, even for extra or refused parts.

    This touches metadata only. Running it again at the service boundary must leave
    a rejected extension rejected, including when the same upload is retried.
    """
    if isinstance(files, MultiValueDict):
        files = chain.from_iterable(parts for _, parts in files.lists())
    elif not isinstance(files, (tuple, list)):
        files = (files,)
    for upload in files:
        if not isinstance(upload, UploadedFile):
            continue
        name = upload.name
        valid = (
            isinstance(name, str)
            and extension_of(name) == "pdf"
            and all(ord(c) >= 32 for c in name)
        )
        upload.name = FILENAME if valid else "unaccepted"
        upload.content_type = "application/octet-stream"
        upload.charset = upload.content_type_extra = None


@sensitive_variables()
def inspect(upload):
    """Only after authorization. Determine the real type from the retained PDF bytes."""
    if not isinstance(upload, UploadedFile) or upload.name != FILENAME:
        raise ValidationError({"upload": INVALID})
    try:
        return check_batch([inspect_upload(upload)])[0]
    except AttributeError, OSError, TypeError, ValueError, ValidationError:
        raise ValidationError({"upload": INVALID}) from None


@sensitive_variables()
def _checked_file(attachment):
    """Called only after the download holds the file and grants and confirms the reveal."""
    owner = Source.objects.filter(pk=attachment.owner_id, actor_id=attachment.uploaded_by_id)
    try:
        data, patient_id = (
            AttachmentBlob.objects.filter(
                attachment_id=attachment.pk,
                attachment__owner_type=OWNER,
                attachment__owner_id=attachment.owner_id,
            )
            .values_list("data", Subquery(owner.values("patient_id")))
            .get()
        )
    except AttachmentBlob.DoesNotExist:
        raise Attachment.DoesNotExist from None
    if (
        patient_id is None
        or attachment.extension != "pdf"
        or attachment.content_type != "application/pdf"
        or len(data) != attachment.size
        or hashlib.sha256(data).hexdigest() != attachment.sha256
    ):
        raise Attachment.DoesNotExist
    return data, patient_id
