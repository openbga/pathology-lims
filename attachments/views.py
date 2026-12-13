"""Download a file, and withdraw one (supervisors).

The download is served as an attachment with a generated name, the type decided at upload, no
sniffing, no caching and a sandboxing content policy, so a browser never renders it in the
application's origin. Authorization is `services.readable_attachment`: out of scope is a 404 for
every audience, including a portal account guessing the id of a file of another organization. Each
download is recorded as an access record (core.access), never with the file's name or content.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.acting import holding
from accounts.roles import require_staff
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.models import AccessKind
from core.patient_information import handles_patient_information
from jobs.locks import share_lock

from .downloads import file_response
from .forms import WithdrawForm
from .owners import kind_of
from .services import (
    downloadable_attachment,
    file_bytes,
    file_read,
    may_withdraw,
    readable_attachment,
    withdraw_attachment,
)


@handles_patient_information
@never_cache
@login_required
@require_GET
def download(request, pk):
    try:
        # One reading, with the account read in it (its status, roles and grants as they stand
        # then): the access decision and the bytes agree.
        with one_reading():
            account = reading_account(request)
            attachment, grant = downloadable_attachment(account, pk)
            kind = kind_of(attachment.owner_type)
            protected = kind.patient_information
            if not protected:
                data = file_bytes(attachment)
                patient_id = None
        if protected:
            # Decide from current grants and the reveal rule under their locks before reading bytes
            # (an emergency access use is held and read again under its lock).
            with transaction.atomic(), holding(request.user) as current:
                if current is None:
                    raise Http404
                share_lock(type(attachment), [pk])
                attachment, grant = downloadable_attachment(current, pk, locked=True)
                if not reveal_confirmation.may_reveal(request):
                    return reveal_confirmation_views.ask(request)
                reader = kind.private_read or file_read
                data, patient_id = reader(attachment)
                if getattr(grant, "pk", None) is not None:
                    # A download a use gave is recorded while the use is held, dated by its
                    # decision, and answered in the same transaction: a failure producing the
                    # answer rolls the record back (core.access.record_now).
                    access.note_read(
                        request,
                        AccessKind.FILE,
                        target=attachment,
                        emergency_use=grant,
                        patient_id=patient_id,
                    )
                    return _answer(attachment, data)
    except ObjectDoesNotExist as error:
        raise Http404 from error
    access.note(request, AccessKind.FILE, target=attachment, patient_id=patient_id)
    return _answer(attachment, data)


def _answer(attachment, data):
    return file_response(
        data,
        content_type=attachment.content_type,
        size=attachment.size,
        filename=attachment.download_name,
    )


@login_required
def withdraw(request, pk):
    require_staff(request.user)
    if not may_withdraw(request.user):
        raise Http404
    try:
        attachment = readable_attachment(request.user, pk)
        kind = kind_of(attachment.owner_type)
        owner = kind.readable(request.user).get(pk=attachment.owner_id)
    except (ObjectDoesNotExist, LookupError) as error:
        raise Http404 from error
    back = kind.page_url(owner, request.user)
    form = WithdrawForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            withdraw_attachment(
                actor=request.user, attachment_id=attachment.pk, **form.cleaned_data
            )
        except ObjectDoesNotExist as error:  # left the actor's scope while the change waited
            raise Http404 from error
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "File withdrawn. Clients no longer reach it.")
            return redirect(back)
    return render(
        request,
        "attachments/withdraw.html",
        {
            "page_title": "Withdraw file",
            "form": form,
            "attachment": attachment,
            "crumbs": [(kind.display_name(owner), back), ("Withdraw file", None)],
            "cancel_url": back,
        },
    )
