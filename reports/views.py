"""The downloads of a signed report version: its PDF (`download`) and its machine-readable copy
(`download_data`, reports.data_copy), under the same rules.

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

The sign page (`sign`, reached from the case's Pathologist page, or from a clinical case's own page)
and a version's page (`version`).

A case signed out already has no sign page: its address, asked for or posted (an earlier tab),
leads to the issued version's page, with a message naming it, so nothing live is shown under the
number it issued and no password is asked. The same holds after a refused post when the case was
signed meanwhile.

The sign page is drawn from one reading (core.concurrency.one_reading): the account, the case and
the preview of what a sign-out would sign now (reports.selectors.preview_content: its blockers,
the version number it would issue, whether a code is asked, and the claim `seen` of what the page
shows, reports.seen). The patient's names, identifier value and age are withheld; holders of Can
view patient information reveal the name and the clinical age one at a time through the existing
Reveal (patients:reveal, cases:collection-age), which checks and notes each. Opening it is a case
access (core.access, "Opened the record"), noted once for each page drawn. A post calls
reports.services.sign_out, which decides everything: on success the version's page, with a message
naming the case and the version.

A refused post is drawn again from one reading taken after the attempt, and from nothing else:
a new preview, a new claim, and every message about the case said from that reading, since what
refused the attempt may have changed back by then. The posted claim is compared with that reading
(reports.seen.Seen.differences) and each difference named under Changed (reassigned, a diagnosis
saved or removed, sent back or ready again, the histology work, the case's record, a record the
report names, the signer's printed name, the content);
the reading's own blockers say why it cannot be signed now. Only what the attempt itself was told
and no reading can see is kept: a password or code not accepted (under its field), the failed
sign-in limit, the factors changed while signing, a PDF that could not be made (or a character in
a field the PDF cannot print, named by its field), and a refusal by the database's own rules
(reports.services.REFUSED). A refusal that none of these explains (a permission removed and given
back, say) is said as such: nothing was signed, sign again. The page has no other typed field; the
password and the code are never drawn back, kept or put in a message.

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
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from accounts.acting import holding
from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY, effective_roles, has_capability, has_role
from attachments.downloads import file_response
from cases.models import Case
from cases.permissions import can_accession
from cases.selectors import case_facts, readable_cases
from clinical.permissions import require_result_reader
from core import access, reveal_confirmation, reveal_confirmation_views
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.signoffs import name_of
from cytology.permissions import require_reviewer
from further_work import selectors as work
from histology.status import READY_FOR_REVIEW
from patients.permissions import reading_may_see
from signout.permissions import LIST_ROLES, can_read_drafts
from signout.selectors import consultation_review, cytology_review

from . import data_copy, referrals
from . import seen as claims
from .amendment_queues import has_saved_gynecology_correction, has_saved_send_out_correction
from .amendments import can_amend
from .call_selectors import can_log
from .clinical_release import is_clinical
from .forms import REMOTE_SITE_FIELD, SIGN_FIELDS, SignForm
from .gynecology_release import NEEDS_SCREEN, NOT_AUTHORIZED
from .models import ReportVersion
from .remote_sites import NOT_OFFERED
from .render import presentation
from .rules import ALREADY, HELD
from .selectors import (
    Damaged,
    may_read_content,
    preview_content,
    preview_gynecology,
    readable_version,
    version_additions,
    version_content,
    version_data,
    version_facts,
    version_orders,
    version_pdf,
    version_summary_correction,
)
from .services import CHANGED, can_add_addendum, sign_gynecology, sign_out

logger = logging.getLogger(__name__)

DAMAGED = (
    "This report version's PDF does not match the checksum it was signed with, so it is not sent. "
    "Tell your administrator."
)
DAMAGED_DATA = (
    "This report version's content does not match the checksum it was signed with, so no copy is "
    "sent. Tell your administrator."
)


def _patient_id(reader, facts):
    """The closed case keeps its original patient, including after a patient merge."""
    return readable_cases(reader).values_list("patient_id", flat=True).get(pk=facts.case_pk)


def _send(request, number, read, content_type, damaged):
    """One stored form of a version (`read`: version_pdf or version_data), as a download."""
    with transaction.atomic(), holding(request.user) as current:
        if current is None:
            raise Http404
        try:
            # Who may read it, from the account as held; then the reveal; then the bytes.
            readable_version(current, number)
            if not reveal_confirmation.may_reveal(request):
                return reveal_confirmation_views.ask(request)
            facts, data = read(current, number)
            patient_id = _patient_id(current, facts)
        except ObjectDoesNotExist as error:
            raise Http404 from error
        except Damaged:
            stored = "PDF" if read is version_pdf else "content"
            logger.error("Report version %s does not match its checksum.", stored)
            return HttpResponse(damaged, status=500, content_type="text/plain; charset=utf-8")
    access.note(request, AccessKind.FILE, target=ReportVersion(pk=facts.pk), patient_id=patient_id)
    filename = facts.filename if read is version_pdf else facts.data_filename
    return file_response(data, content_type=content_type, size=len(data), filename=filename)


@never_cache
@handles_patient_information
@login_required
@require_GET
def download(request, number):
    return _send(request, number, version_pdf, "application/pdf", DAMAGED)


@never_cache
@handles_patient_information
@login_required
@require_GET
def download_data(request, number):
    return _send(request, number, version_data, data_copy.CONTENT_TYPE, DAMAGED_DATA)


# --- The sign page ------------------------------------------------------------------------------

NOT_A_DRAFT_READER = "Your role does not permit this action."


def _section(reader):
    """The list a case's pages lead back to (as signout.views): the Worklist for those who read
    it, Cases for the other staff roles."""
    if has_role(reader, *LIST_ROLES):
        return ("Worklist", reverse("signout:worklist"))
    return ("Cases", reverse("cases:list"))


def _case_url(pk):
    return reverse("signout:case", kwargs={"pk": pk})


def _case_crumbs(reader, pk, number):
    """The list and the case page a report's pages lead back to. A clinical case has no Pathologist
    page and is on no worklist."""
    if is_clinical(pk):
        return [("Cases", reverse("cases:list")), (number, reverse("cases:detail", args=[pk]))]
    return [_section(reader), (number, _case_url(pk))]


def _call_log_url(reader, case_id):
    if can_log(reader, clinical=is_clinical(case_id)):
        return reverse("reports:call_log", args=[case_id])
    return None


def _case_reading(request, pk):
    """The reader and the case's facts, read now; a case the reader may not open answers 404,
    a role that does not read diagnosis drafts, or a clinical case's results, 403."""
    reader = reading_account(request)
    facts = case_facts(reader, pk, clinical=True)
    if facts is None or facts.gynecology_workflow:
        raise Http404("No such case.")
    if facts.clinical_workflow:
        require_result_reader(reader)
    elif not can_read_drafts(effective_roles(reader)):
        raise PermissionDenied(NOT_A_DRAFT_READER)
    return reader, facts


def _issued(pk):
    """The number of case `pk`'s issued version (its original), or None: read inside a reading."""
    return (
        ReportVersion.objects.filter(report__case_id=pk)
        .order_by("sequence")
        .values_list("number", flat=True)
        .first()
    )


def _to_issued(request, number):
    """A signed case's sign page leads to its issued version: nothing live is shown under the
    number it issued."""
    messages.info(request, ALREADY.format(number=number))
    return redirect("reports:version", number=number)


@sensitive_variables()
def _sign_context(request, pk):
    """Return the issued number or the sign page, never a live review of a signed case."""
    reader, facts = _case_reading(request, pk)
    if issued := _issued(pk):
        return issued, None
    roles = menu_reading(request, reader)
    try:
        preview = preview_content(reader, pk)
    except Case.DoesNotExist as exc:
        raise Http404("No such case.") from exc
    has_intraoperative_history = bool(facts.intraoperative_count)
    crumbs = _case_crumbs(reader, pk, facts.number)
    return None, {
        "page_title": f"Sign out {facts.number}",
        "crumbs": [*crumbs, ("Sign out", None)],
        "case": facts,
        "ready": facts.status == READY_FOR_REVIEW,
        "preview": preview,
        "can_manage_copies": can_accession(reader),
        "call_log_url": _call_log_url(reader, pk),
        "has_intraoperative_history": has_intraoperative_history,
        "holding": HELD in preview.blockers,
        "cytology_review": cytology_review(reader, facts),
        "consultation_review": consultation_review(request, reader, facts),
        "reviewed_material": (
            facts.cytology_workflow or facts.consultation_workflow or has_intraoperative_history
        ),
        "doc": presentation(preview.content, cytology_workflow=facts.cytology_workflow)
        if preview.content is not None
        else None,
        "viewer": reading_may_see(roles["user_roles"], roles["user_capabilities"]),
        "signer": name_of(reader),
        "cancel_url": crumbs[-1][1],
        **roles,
    }


# What changed since the page was drawn, by reports.seen aspect, as the redrawn page names it.
CHANGES = {
    "revision": "The case's record was corrected.",
    "assignment": "The case was reassigned.",
    "history": "A diagnosis was saved or removed.",
    "issues": "A requisition deficiency was raised or resolved.",
    "handoffs": "The case was sent back to histology, or marked ready again.",
    "work": "The case's grossing, blocks, slides or further work changed.",
    "sources": (
        "A record the report names changed, even if it was changed back, or the copy "
        "recipients or their directory records changed. Check the patient, identifier, client, "
        "site, ordering clinician, laboratory profile, copy recipients, marker results and "
        "call log."
    ),
    "signer": "Your name as the report prints it was changed, even if it was changed back.",
    "content": "The report's details changed.",
}
CYTOLOGY_CHANGES = CHANGES | {
    "work": "Part details, preparations, screening, histology or further work changed.",
    "sources": (
        "Check the report's source records, copy recipients, marker results, call log "
        "and any dispatches or returns of cytology material. A change still counts if undone."
    ),
}
CONSULTATION_CHANGES = CHANGES | {
    "sources": (
        "Check the outside source, receipt revisions, referring party, other report details "
        "and copy recipients. A change still counts if undone."
    ),
}
CLINICAL_CHANGES = CHANGES | {
    "work": "A test was ordered or cancelled, or a result was recorded, corrected or reviewed.",
    "sources": (
        "A record the report names changed, even if it was changed back, or the copy recipients "
        "or their directory records changed. Check the patient, identifier, client, site, "
        "ordering clinician, specimen types, laboratory profile, copy recipients and call log."
    ),
}
OUT_OF_DATE = "This page is out of date. Nothing was signed: read the report again, then sign."
CHANGED_BACK = (
    "Nothing was signed: the case or your permissions changed while you were signing. Read the "
    "report again, then sign."
)
# Refusals no reading can see again: said as the attempt was told them.
ATTEMPT_CODES = {"limit", "factors", "not_rendered", "unprintable", "refused", "clock"}


def _changes(posted, preview, *, cytology_workflow, has_intraoperative_history):
    """What differs between the claim the refused post carried and this reading's preview, in
    words: [] when nothing, [OUT_OF_DATE] when the post carried no claim this page issued for this
    reader and case."""
    shown, now = claims.read(posted), claims.read(preview.seen)
    if now is None:
        return []  # nothing to sign in this reading (no content): its blockers say why
    if shown is None or shown.reader != now.reader or shown.case != now.case:
        return [OUT_OF_DATE]
    found = shown.differences(now)
    messages = CYTOLOGY_CHANGES if cytology_workflow else CHANGES
    if preview.content and "consultation" in preview.content:
        messages = CONSULTATION_CHANGES
    if preview.content and "clinical" in preview.content:
        messages = CLINICAL_CHANGES
    if has_intraoperative_history:
        messages = {
            **messages,
            "sources": f"{messages['sources']} Review the history in Intraoperative consultations.",
        }
    named = [messages[name] for name in found if name != "content"]
    if not named and "content" in found:
        named.append(CHANGES["content"])
    return named


def _redrawn_form(context, refusal, remote_site):
    """A new form for the page drawn after a refusal: the claim of this reading's preview, the
    remote site chosen (`remote_site`), no password and no code, and what the attempt itself was
    told that no reading sees again (what the signer filled in, under its field; the limit, a
    changed factor, a PDF not made, a refusal by the database). Returns (form, those other
    messages)."""
    preview = context["preview"]
    form = SignForm(
        {"seen": preview.seen, REMOTE_SITE_FIELD: remote_site}, asks_code=preview.asks_code
    )
    form.is_valid()
    form._errors = ErrorDict()
    kept = []
    if isinstance(refusal, ValidationError):
        if hasattr(refusal, "error_dict"):
            for name, errors in refusal.message_dict.items():
                field = SIGN_FIELDS.get(name)
                for error in errors:
                    if field in form.fields:
                        form.add_error(field, error)
                    else:
                        kept.append(error)
        else:
            kept.extend(
                error.message % (error.params or {})
                for error in refusal.error_list
                if error.code in ATTEMPT_CODES
            )
    if NOT_OFFERED not in kept:
        form.keep_remote_site(remote_site)
    return form, kept


def _sign_refusal(context, refusal, posted, *, remote_site, cytology_workflow):
    """Use the fresh review's claim and blockers, plus errors specific to this attempt."""
    form, said = _redrawn_form(context, refusal, remote_site)
    preview = context["preview"]
    changes = _changes(
        posted,
        preview,
        cytology_workflow=cytology_workflow,
        has_intraoperative_history=context.get("has_intraoperative_history", False),
    )
    stale = changes == [OUT_OF_DATE]
    if changes:
        said.insert(0, OUT_OF_DATE if stale else CHANGED)
    if preview.blockers:
        # The form is hidden while blocked, so show any rejected factors in the notice.
        for field in SIGN_FIELDS.values():
            said.extend(form.errors.get(field, []))
    if not (said or form.errors or preview.blockers):
        said.append(CHANGED_BACK)
    return {
        "form": form,
        "refusal": said,
        "changed": bool(changes),
        "changes": [] if stale else changes,
    }


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests  # one_reading opens its own transaction; sign_out its own
@login_required
def sign(request, pk):
    """Sign out case `pk`: the report as it would be issued, and the signer's password."""
    if request.method == "POST":
        with one_reading():
            _case_reading(request, pk)  # who may post here at all: 404 or 403 before the factors
            issued = _issued(pk)
        if issued is not None:
            return _to_issued(request, issued)  # an earlier tab: signed already, nothing asked
        try:
            made = sign_out(
                actor=request.user,
                case_id=pk,
                password=request.POST.get(PASSWORD_FIELD, ""),
                otp=request.POST.get(CODE_FIELD, "") or None,
                seen=request.POST.get("seen", ""),
                remote_site=request.POST.get(REMOTE_SITE_FIELD),
            )
        except (ValidationError, PermissionDenied) as exc:
            refusal = exc
        else:
            messages.success(
                request, f"Case {made.case_label} signed out. Report {made.number} is issued."
            )
            return redirect("reports:version", number=made.number)
        # Drawn again from one reading taken now, which says why (the module docstring).
        with one_reading():
            issued, context = _sign_context(request, pk)
        if issued is not None:
            return _to_issued(request, issued)  # signed meanwhile, by another attempt
        context |= _sign_refusal(
            context,
            refusal,
            request.POST.get("seen", ""),
            remote_site=request.POST.get(REMOTE_SITE_FIELD, ""),
            cytology_workflow=context["case"].cytology_workflow,
        )
    else:
        with one_reading():
            issued, context = _sign_context(request, pk)
        if issued is not None:
            return _to_issued(request, issued)
        preview = context["preview"]
        context["form"] = SignForm(initial={"seen": preview.seen}, asks_code=preview.asks_code)
    access.note(
        request, AccessKind.RECORD, target=Case(pk=pk), patient_id=context["case"].patient_pk
    )
    return render(request, "reports/sign.html", context)


GYNECOLOGY_TITLE = "Review gynecologic report"


def _gynecology_case_reading(request, pk):
    reader = reading_account(request)
    require_reviewer(reader)
    facts = case_facts(reader, pk)
    if facts is None or not facts.gynecology_workflow:
        raise Http404("No such case.")
    return reader, facts


@sensitive_variables()
def _gynecology_review(request, pk, refusal):
    with one_reading():
        reader, facts = _gynecology_case_reading(request, pk)
        if issued := _issued(pk):
            return _to_issued(request, issued)
        screening = reverse("cytology:gynecology", args=[pk])
        context = {
            "page_title": GYNECOLOGY_TITLE,
            "crumbs": [("Screening", screening), (GYNECOLOGY_TITLE, None)],
            "screening_url": screening,
            **menu_reading(request, reader),
        }
        try:
            preview = preview_gynecology(reader, pk)
        except Case.DoesNotExist as exc:
            raise Http404("No such case.") from exc
        except PermissionDenied:
            context["unavailable"] = NOT_AUTHORIZED
            status = 403
        except ValidationError:
            context["unavailable"] = NEEDS_SCREEN
            status = 409
        else:
            doc = presentation(preview.content) if preview.content is not None else None
            context |= {
                "case": facts,
                "preview": preview,
                "doc": doc,
                "direct": bool(
                    preview.content and preview.content["gynecology"]["route"] == "direct"
                ),
                "can_manage_copies": can_accession(reader),
                "call_log_url": _call_log_url(reader, pk),
                "signer": name_of(reader),
            }
            status = 200
    if status == 200:
        if refusal is None:
            context["form"] = SignForm.review(preview)
        else:
            context |= _sign_refusal(
                context,
                refusal,
                request.POST.get("seen", ""),
                remote_site=request.POST.get(REMOTE_SITE_FIELD, ""),
                cytology_workflow=True,
            )
            for field in context["form"].visible_fields():
                if field.errors:
                    field.field.widget.attrs["autofocus"] = True
                    break
        access.note(request, AccessKind.RECORD, target=Case(pk=pk), patient_id=facts.patient_pk)
    return render(request, "reports/gynecology_sign.html", context, status=status)


@handles_patient_information
@require_http_methods(["GET", "POST"])
@transaction.non_atomic_requests
@login_required
def gynecology_sign(request, pk):
    """Review the masked original and sign it on the route decided by the release service."""
    if request.method == "GET":
        return _gynecology_review(request, pk, None)
    with one_reading():
        _gynecology_case_reading(request, pk)
        issued = _issued(pk)
    if issued is not None:
        return _to_issued(request, issued)
    try:
        made = sign_gynecology(
            actor=request.user,
            case_id=pk,
            seen=request.POST.get("seen", ""),
            password=request.POST.get(PASSWORD_FIELD, ""),
            otp=request.POST.get(CODE_FIELD, "") or None,
            remote_site=request.POST.get(REMOTE_SITE_FIELD),
        )
    except Case.DoesNotExist as exc:
        raise Http404("No such case.") from exc
    except (ValidationError, PermissionDenied) as refusal:
        return _gynecology_review(request, pk, refusal)
    messages.success(request, f"Case {made.case_label} signed out. Report {made.number} is issued.")
    return redirect("reports:version", number=made.number)


# --- A version's page ---------------------------------------------------------------------------


def _confirm_url(request):
    return reverse("account-confirm-reveal") + "?" + urlencode({"next": request.path})


def _may_amend_version(reader, facts, referral_link, *, holder):
    return (
        reader is not None
        and not facts.replaced_by_number
        and can_amend(reader)
        and not (
            referral_link
            and not holder
            and (referral_link.review_required or has_saved_send_out_correction(reader, facts.pk))
        )
        and (
            has_capability(reader, SUPERVISE_CYTOLOGY_CAPABILITY)
            or not has_saved_gynecology_correction(reader, facts.pk)
        )
    )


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
            addition, separate_additions = version_additions(reader, facts)
            requested, reported = version_orders(reader, facts)
            referral_link = referrals.version_link(reader, facts.case_pk, facts.pk)
            referral_correction = (
                version_summary_correction(reader, facts) if referral_link else None
            )
            if requested or reported:
                work.note(request, reader, facts.case_pk)
            patient_id = _patient_id(reader, facts)
        except (ReportVersion.DoesNotExist, PermissionDenied) as exc:
            raise Http404("No such report version.") from exc
        roles = menu_reading(request, reader)
        holder = may_read_content(reader)
        can_manage_copies = can_accession(reader)
        may_add = not facts.replaced_by_number and can_add_addendum(reader)
        may_order = may_add and work.orderable_case(reader, facts.case_pk)
        # A content reader's amendment access follows the held authorization below.
        may_amend = False
        if not holder:
            may_amend = _may_amend_version(reader, facts, referral_link, holder=holder)
        crumbs = _case_crumbs(reader, facts.case_pk, facts.case_number)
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
                logger.error("Report version content does not match its checksum.")
                damaged = True
            may_amend = _may_amend_version(current, facts, referral_link, holder=holder)
    if not holder:
        facts = facts.restricted()
    target = ReportVersion(pk=facts.pk)
    access.note(request, AccessKind.RECORD, target=target, patient_id=patient_id)
    if referral_link:
        access.note(
            request, AccessKind.HISTORY, target=Case(pk=facts.case_pk), patient_id=patient_id
        )
    if content is not None:
        access.note(request, AccessKind.REVEALED, target=target, patient_id=patient_id)
    return render(
        request,
        "reports/version.html",
        {
            "page_title": facts.number,
            "crumbs": [*crumbs, (facts.number, None)],
            "case_url": crumbs[-1][1],
            "version": facts,
            "addition": addition,
            "separate_additions": separate_additions,
            "reader": holder,
            "can_manage_copies": can_manage_copies,
            "may_add": may_add,
            "may_order": may_order,
            "requested": requested,
            "reported": reported,
            "referral_link": referral_link,
            "referral_correction": referral_correction,
            "may_amend": may_amend,
            "doc": presentation(content) if content is not None else None,
            "confirm_url": confirm_url,
            "damaged": damaged,
            **roles,
        },
    )
