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

The sign page (`sign`, reached from the case's Pathologist page) and a version's page (`version`).

The sign page is drawn from one reading (core.concurrency.one_reading): the account, the case and
the preview of what a sign-out would sign now (reports.selectors.preview_content: its blockers,
the version number it would issue, whether a code is asked, and the claim `seen`). The patient's
names, identifier value and age are withheld; holders of Can view patient information reveal the
name and the clinical age one at a time through the existing Reveal (patients:reveal,
cases:collection-age), which checks and notes each. Opening it is a case access (core.access,
"Opened the record"). A post calls reports.services.sign_out, which decides everything: on success
the version's page, with a message naming the case and the version; on a refusal the page is drawn
again from one new reading with the refusal named, a new preview and a new claim (so "changed
since you opened it" shows what the case is now). The password and the code are never drawn back,
kept or put in a message.

A version's page shows its facts to every staff role that may open the case (no checksum values
without the capability: reports.selectors). A reader of the content also gets the frozen content as
signed, read on the account as held after the laboratory's first-reveal confirmation
(core.reveal_confirmation.may_reveal; without it the page says how to confirm and shows no
content), and the Download PDF link. Opening it is an access record of the version; showing its
content another ("Revealed patient information").
"""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.forms.utils import ErrorDict
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from accounts.acting import holding
from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD
from accounts.roles import effective_roles, has_role
from attachments.downloads import file_response
from cases.models import Case
from cases.selectors import case_facts
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from histology.status import READY_FOR_REVIEW
from patients.permissions import reading_may_see
from signout.permissions import LIST_ROLES, can_read_drafts

from .forms import SignForm
from .models import ReportVersion
from .render import presentation
from .rules import message_of
from .selectors import (
    Damaged,
    may_read_content,
    preview_content,
    readable_version,
    version_content,
    version_facts,
    version_pdf,
)
from .services import sign_out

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


# --- The sign page ------------------------------------------------------------------------------

NOT_A_DRAFT_READER = "Your role does not permit this action."
# A refusal's field (reports.services) and the form's field that shows it.
FACTOR_FIELDS = {"password": PASSWORD_FIELD, "otp": CODE_FIELD}


def _section(reader):
    """The list a case's pages lead back to (as signout.views): the Worklist for those who read
    it, Cases for the other staff roles."""
    if has_role(reader, *LIST_ROLES):
        return ("Worklist", reverse("signout:worklist"))
    return ("Cases", reverse("cases:list"))


def _case_url(pk):
    return reverse("signout:case", kwargs={"pk": pk})


def _case_reading(request, pk):
    """The reader and the case's facts, read now; a case the reader may not open answers 404,
    a role that does not read diagnosis drafts 403."""
    reader = reading_account(request)
    facts = case_facts(reader, pk)
    if facts is None:
        raise Http404("No such case.")
    if not can_read_drafts(effective_roles(reader)):
        raise PermissionDenied(NOT_A_DRAFT_READER)
    return reader, facts


def _sign_context(request, pk):
    """Everything the sign page shows, from one reading (call inside it)."""
    reader, facts = _case_reading(request, pk)
    roles = menu_reading(request, reader)
    try:
        preview = preview_content(reader, pk)
    except Case.DoesNotExist as exc:
        raise Http404("No such case.") from exc
    return {
        "page_title": f"Sign out {facts.number}",
        "crumbs": [_section(reader), (facts.number, _case_url(pk)), ("Sign out", None)],
        "case": facts,
        "ready": facts.status == READY_FOR_REVIEW,
        "preview": preview,
        "doc": presentation(preview.content) if preview.content is not None else None,
        "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
        "signer": reader.get_full_name() or reader.username,
        "cancel_url": _case_url(pk),
        **roles,
    }


def _refused_form(context, refusal):
    """A new form for the page drawn after a refusal: the claim of this reading's preview, no
    password and no code, and the refusal's factor errors under their fields. Returns (form, the
    refusal's other messages)."""
    preview = context["preview"]
    form = SignForm({"seen": preview.seen}, asks_code=preview.asks_code)
    form.is_valid()
    form._errors = ErrorDict()
    others = []
    if isinstance(refusal, ValidationError) and hasattr(refusal, "error_dict"):
        for name, errors in refusal.message_dict.items():
            field = FACTOR_FIELDS.get(name)
            for error in errors:
                if field in form.fields:
                    form.add_error(field, error)
                else:
                    others.append(error)
    else:
        others.extend(
            refusal.messages if isinstance(refusal, ValidationError) else [message_of(refusal)]
        )
    return form, others


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests  # one_reading opens its own transaction; sign_out its own
@login_required
def sign(request, pk):
    """Sign out case `pk`: the report as it would be issued, and the signer's password."""
    if request.method == "POST":
        with one_reading():
            _case_reading(request, pk)  # who may post here at all: 404 or 403 before the factors
        try:
            made = sign_out(
                actor=request.user,
                case_id=pk,
                password=request.POST.get(PASSWORD_FIELD, ""),
                otp=request.POST.get(CODE_FIELD, "") or None,
                seen=request.POST.get("seen", ""),
            )
        except (ValidationError, PermissionDenied) as exc:
            refusal = exc
        else:
            messages.success(
                request, f"Case {made.case_label} signed out. Report {made.number} is issued."
            )
            return redirect("reports:version", number=made.number)
        with one_reading():
            context = _sign_context(request, pk)
        form, others = _refused_form(context, refusal)
        changed = isinstance(refusal, ValidationError) and any(
            error.code == "changed" for error in getattr(refusal, "error_list", [])
        )
        context |= {"form": form, "refusal": others, "changed": changed}
    else:
        with one_reading():
            context = _sign_context(request, pk)
        preview = context["preview"]
        context["form"] = SignForm(initial={"seen": preview.seen}, asks_code=preview.asks_code)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk))
    return render(request, "reports/sign.html", context)


# --- A version's page ---------------------------------------------------------------------------


def _confirm_url(request):
    return reverse("account-confirm-reveal") + "?" + urlencode({"next": request.path})


@handles_patient_information
@require_GET
@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
def version(request, number):
    """A signed report version: its facts, and for a reader of the content the content as
    signed and its PDF."""
    with one_reading():
        reader = reading_account(request)
        try:
            facts = version_facts(reader, number)
        except (ReportVersion.DoesNotExist, PermissionDenied) as exc:
            raise Http404("No such report version.") from exc
        roles = menu_reading(request, reader)
        holder = may_read_content(reader)
        section = _section(reader)
    content = None
    confirm_url = None
    damaged = False
    if holder:
        # The content, as the download reads it: on the account as held, after the confirmation.
        with transaction.atomic(), holding(request.user) as current:
            try:
                if current is None:
                    raise PermissionDenied
                readable_version(current, number)
                if reveal_confirmation.may_reveal(request):
                    content = version_content(current, number)
                else:
                    confirm_url = _confirm_url(request)
            except ObjectDoesNotExist as error:
                raise Http404("No such report version.") from error
            except PermissionDenied:
                holder = False
            except Damaged:
                logger.error("report version %s: the content does not match its checksum", number)
                damaged = True
    if not holder:
        facts = facts.restricted()
    target = ReportVersion(pk=facts.pk)
    access.note(request, AccessKind.RECORD, target=target)
    if content is not None:
        access.note(request, AccessKind.REVEALED, target=target)
    return render(
        request,
        "reports/version.html",
        {
            "page_title": facts.number,
            "crumbs": [
                section,
                (facts.case_number, _case_url(facts.case_pk)),
                (facts.number, None),
            ],
            "version": facts,
            "reader": holder,
            "doc": presentation(content) if content is not None else None,
            "confirm_url": confirm_url,
            "damaged": damaged,
            **roles,
        },
    )
