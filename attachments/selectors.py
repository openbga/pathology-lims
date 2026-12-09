"""Reads of attachment metadata for host pages. Bytes are never loaded here."""

from .models import Attachment
from .owners import label_of

LIST_FIELDS = (
    "id",
    "owner_type",
    "owner_id",
    "original_name",
    "extension",
    "content_type",
    "size",
    "scan_status",
    "uploaded_at",
    "withdrawn_at",
    "withdrawal_reason",
)


def metadata():
    """Attachments with only the columns a list shows (the bytes are in another table anyway)."""
    return Attachment.objects.only(*LIST_FIELDS).order_by("pk")


def files_of(owner):
    """The files of one record, oldest first. The caller has decided the reader may open it."""
    return metadata().filter(owner_type=label_of(owner), owner_id=str(owner.pk))
