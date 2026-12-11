"""The download of a signed report version's PDF.

Who may download it is reports.selectors (the module docstring): laboratory staff who hold Can
view patient information, decided on the account as held in the download's transaction
(accounts.acting.holding), after the laboratory's first-reveal confirmation
(core.reveal_confirmation.may_reveal) and before the bytes are read. Other staff are refused (403);
a version that does not exist, or any request of a client portal account, answers 404. The bytes
are checked against the stored checksum before they are sent; a mismatch sends nothing.

The answer is the frame's download (attachments.downloads.file_response): an attachment named
after the version's number only, never cached, never rendered in the application's origin. Each
download is an access record ("Downloaded a file", the version as its target) written with the
answer (core.access). The address carries the version's number only. The view handles patient
information: an error report of its request keeps nothing the request or the error carried.
"""

import logging

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.http import Http404, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.acting import holding
from attachments.downloads import file_response
from core import access, reveal_confirmation, reveal_confirmation_views
from core.models import AccessKind
from core.patient_information import handles_patient_information

from .models import ReportVersion
from .selectors import Damaged, readable_version, version_pdf

logger = logging.getLogger(__name__)

DAMAGED = (
    "This report version's PDF does not match the checksum it was signed with, so it is not sent. "
    "Tell your administrator."
)


@never_cache
@handles_patient_information
@login_required
@require_GET
def download(request, number):
    with transaction.atomic(), holding(request.user) as current:
        if current is None:
            raise Http404
        try:
            # Who may read it, from the account as held; then the reveal; then the bytes.
            readable_version(current, number)
            if not reveal_confirmation.may_reveal(request):
                return reveal_confirmation_views.ask(request)
            facts, data = version_pdf(current, number)
        except ObjectDoesNotExist as error:
            raise Http404 from error
        except Damaged:
            logger.error("report version %s: the PDF does not match its checksum", number)
            return HttpResponse(DAMAGED, status=500, content_type="text/plain; charset=utf-8")
    access.note(request, AccessKind.FILE, target=ReportVersion(pk=facts.pk))
    return file_response(
        data, content_type="application/pdf", size=facts.size, filename=facts.filename
    )
