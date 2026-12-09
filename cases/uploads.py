"""A requisition may arrive in a file named for the patient. Use neutral display names
and opaque retry keys so validation can ask for the same scans without echoing their names.
"""

import re

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.utils.crypto import salted_hmac

from attachments.forms import AttachmentsField, FilesInput
from attachments.inspection import ALLOWED_EXTENSIONS, extension_of

RETRY_KEY = re.compile(r"[0-9a-f]{64}\.([a-z0-9]+)")


def _alias(upload, name):
    return UploadedFile(file=upload.file, name=name, size=upload.size)


def _retry_key(name):
    digest = salted_hmac("cases.requisition-filename", name, algorithm="sha256").hexdigest()
    ext = extension_of(name)
    return f"{digest}.{ext if ext in ALLOWED_EXTENSIONS else 'unknown'}"


class RequisitionInput(FilesInput):
    def __init__(self, attrs=None):
        super().__init__({"data-vr-private-names": "", **(attrs or {})})

    def value_from_datadict(self, data, files, name):
        selection = super().value_from_datadict(data, files, name)
        selection.uploads = [
            _alias(upload, _retry_key(upload.name)) for upload in selection.uploads
        ]
        selection.previous = [
            key
            if (match := RETRY_KEY.fullmatch(key)) and match[1] in (*ALLOWED_EXTENSIONS, "unknown")
            else "missing"
            for key in selection.previous
        ]
        return selection

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        previous = context["widget"]["previous"]
        context["widget"]["previous_labels"] = [f"File {i}" for i in range(1, len(previous) + 1)]
        return context


class RequisitionFiles(AttachmentsField):
    widget = RequisitionInput

    def clean(self, data, initial=None):
        if data.missing_names():
            raise ValidationError("Choose each file again or confirm which files to leave out.")
        uploads = [
            _alias(upload, f"File {i}.{extension_of(upload.name)}")
            for i, upload in enumerate(data.uploads, 1)
        ]
        return super().clean(uploads, initial)
