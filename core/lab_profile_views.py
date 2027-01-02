"""Laboratory profile pages: the profile every staff role reads, and the admin role's forms.

Who may change what, and every rule on a change, live in core.lab_profile; these views only
collect input, show the service's errors on the form and redirect to the profile.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.handlers.exception import response_for_exception
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.roles import require_role, require_staff, roles_and_capabilities
from cases.days import laboratory_date
from clients.permissions import MANAGE_ROLES as CLIENT_ROLES

from . import lab_profile as service
from .concurrency import one_reading, protect_form, reading_account, record_token
from .due import due_state
from .lab_profile_forms import (
    CallLogPlacementForm,
    CaseDelayForm,
    FixativeLimitForm,
    IntraoperativeReportLimitForm,
    LabCertificateForm,
    LabContactForm,
    LabIdentityForm,
    LabLogoForm,
    OralAuthorizationLimitForm,
    PortalOrderLimitForm,
    SendOutReportLimitForm,
    UnopenedReportLimitForm,
)
from .models import CallLogPlacement, Lab, LabCertificate, LabContact
from .templatetags.ui import action_label

CERTIFICATE_ACTIONS = (
    "lab.certificate_added",
    "lab.certificate_changed",
    "lab.certificate_removed",
)
CONTACT_ACTION = "lab.contact_changed"
# History titles that read better than the action code (core.templatetags.ui.action_label).
HISTORY_TITLES = {
    service.CALL_LOG_ACTION: "Call log on reports changed",
    service.CASE_DELAY_ACTION: "Case delay limit changed",
    service.FIXATIVE_LIMIT_ACTION: "Longest time in fixative changed",
    service.INTRAOPERATIVE_REPORT_ACTION: "Intraoperative report limit changed",
    service.ORAL_LIMIT_ACTION: "Oral authorization limit changed",
    service.PORTAL_ORDER_LIMIT_ACTION: "Portal order limit changed",
    service.UNOPENED_REPORT_LIMIT_ACTION: "Unopened report limit changed",
    service.SEND_OUT_REPORT_LIMIT_ACTION: "Send-out report limit changed",
}
HISTORY_LIMIT = 20
# A contact form opened from another page returns there: the fixed marker in ?from= names a
# route, so no address is ever taken from the request.
CONTACT_RETURNS = {"security": "security-settings"}
CALL_LOG_PRINT_HELP = (
    "When printing is enabled, all authorized recipients of future reports can see the "
    "speaker’s and recipient’s professional names, the time and method, what was communicated, "
    "and whether it was read back."
)


def _lab():
    return Lab.objects.filter(pk=1).first()


def _service_errors(form, exc):
    """Show a service ValidationError on the form, under the field it names where it names one."""
    if hasattr(exc, "error_dict"):
        for name, errors in exc.error_dict.items():
            for error in errors:
                form.add_error(name if name in form.fields else None, error)
    else:
        for message in exc.messages:
            form.add_error(None, message)


def _saved(request, changed, message):
    if changed:
        messages.success(request, message)
    else:
        messages.info(request, "No changes to save.")
    return redirect("lab-profile")


def _history():
    """The newest profile changes, newest first."""
    events = list(service.history(HISTORY_LIMIT))
    for event in events:
        if event.action in CERTIFICATE_ACTIONS:
            values = event.after or event.before or {}
            event.detail = " ".join(
                str(values[key]) for key in ("authority", "number") if values.get(key)
            )
        elif event.action == CONTACT_ACTION:
            event.detail = contact_label(event)
        elif event.action == service.FIXATIVE_LIMIT_ACTION:
            event.detail = _limit_change(event, "fixative_limit_hours", "hour")
        elif event.action == service.ORAL_LIMIT_ACTION:
            event.detail = _limit_change(event, "oral_authorization_limit_days", "day")
        elif event.action == service.CASE_DELAY_ACTION:
            event.detail = _limit_change(event, "case_delay_days", "day")
        elif event.action == service.INTRAOPERATIVE_REPORT_ACTION:
            event.detail = _limit_change(event, "intraoperative_report_minutes", "minute")
        elif event.action == service.PORTAL_ORDER_LIMIT_ACTION:
            event.detail = _limit_change(event, "portal_order_limit_days", "day")
        elif event.action == service.UNOPENED_REPORT_LIMIT_ACTION:
            event.detail = _limit_change(event, "unopened_report_limit_days", "day")
        elif event.action == service.SEND_OUT_REPORT_LIMIT_ACTION:
            event.detail = _limit_change(event, "send_out_report_limit_days", "day")
        elif event.action == service.CALL_LOG_ACTION:
            old = CallLogPlacement(event.before["call_log_placement"]).label
            new = CallLogPlacement(event.after["call_log_placement"]).label
            event.detail = f"{old}, now {new}"
        event.title = HISTORY_TITLES.get(event.action) or action_label(event.action)
    return events


DEMONSTRATION_VALUE = "demonstration value"


def limit_text(lab):
    """Time in fixative as the dashboard, profile and grossing queue show it."""
    return _limit_text(lab, "fixative_limit_hours", "hour")


def oral_limit_text(lab):
    """Time for written authorization as the dashboard, profile and oral requests show it."""
    return _limit_text(lab, "oral_authorization_limit_days", "day")


def case_delay_text(lab):
    """The case delay limit as the laboratory profile and supervisor dashboard show it."""
    return _limit_text(lab, "case_delay_days", "day")


def portal_order_limit_text(lab):
    """Time for a portal order to get a case as the dashboard, profile and Portal orders show it."""
    return _limit_text(lab, "portal_order_limit_days", "day")


def unopened_report_limit_text(lab):
    """Time for a practice to open a report as the dashboard, profile and list show it."""
    return _limit_text(lab, "unopened_report_limit_days", "day")


def send_out_report_limit_text(lab):
    """Time for a send-out report to arrive as the dashboard, profile and Send-outs show it."""
    return _limit_text(lab, "send_out_report_limit_days", "day")


def _limit_text(lab, field, unit):
    from . import demo

    value = getattr(lab, field, None)
    if value is None:
        return ""
    text = _duration(value, unit)
    return f"{text} ({DEMONSTRATION_VALUE})" if demo.is_sealed(lab) else text


def _duration(value, unit):
    if value is None:
        return "Not set"
    return f"{value} {unit}" if value == 1 else f"{value} {unit}s"


def _limit_change(event, field, unit):
    old = _duration((event.before or {}).get(field), unit)
    new = (event.after or {}).get(field)
    return f"{old}, cleared" if new is None else f"{old}, now {_duration(new, unit)}"


def contact_label(event):
    """Which contact a lab.contact_changed event changed and who it names, from the event alone:
    "Privacy contact: Compliance Office", "...: Compliance Office, now Example Privacy Desk",
    "...: Compliance Office, cleared"."""
    before, after = event.before or {}, event.after or {}
    label = dict(LabContact.Kind.choices).get(after.get("kind") or before.get("kind", ""), "")
    old, new = before.get("name", ""), after.get("name", "")
    if old and not new:
        names = f"{old}, cleared"
    elif old and new and old != new:
        names = f"{old}, now {new}"
    else:
        names = new
    return ": ".join(part for part in (label, names) if part)


@transaction.non_atomic_requests  # one_reading opens its own transaction (ATOMIC_REQUESTS)
@login_required
def lab_profile(request):
    # One reading for the access check and the whole page: the panels and the history agree.
    # The page is drawn after the reading, so what drawing writes is not done inside it.
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        roles = menu_reading(request, reader)
        lab = _lab()
        can_manage = lab is not None and service.can_manage(reader)
        from .admin_dashboard import RENEW_WITHIN_DAYS, TO_RENEW

        # The laboratory's date, in its own zone, whatever zone is active (cases.days).
        today = laboratory_date(timezone.now())
        certificates = service.certificates_with_state(today) if lab else []
        for row in certificates:
            row.state_label, row.state_tone = service.CERTIFICATE_STATES[row.state]
            # Renew: past its valid-until date or within the window, as the Administrator's
            # dashboard counts it (core.admin_dashboard, core.due.due_state).
            row.renew = row.valid_until is not None and (
                due_state(row.valid_until, today=today, soon_days=RENEW_WITHIN_DAYS)[0] in TO_RENEW
            )
            row.label = f"{row.authority} {row.number}"
            row.token = record_token(row) if can_manage else ""
        context = {
            "today": today,
            "renew_within": RENEW_WITHIN_DAYS,
            "page_title": "Laboratory profile",
            "lab": lab,
            "logo": service.logo_facts(lab),
            "certificates": certificates,
            "can_manage": can_manage,
            "lab_token": record_token(lab) if can_manage else "",
            # Blank when not set: the page shows "Not set". Marked in the demonstration.
            "fixative_limit": limit_text(lab),
            "oral_limit": oral_limit_text(lab),
            "case_delay": case_delay_text(lab),
            "intraoperative_report_limit": _limit_text(
                lab, "intraoperative_report_minutes", "minute"
            ),
            "portal_order_limit": portal_order_limit_text(lab),
            "unopened_report_limit": unopened_report_limit_text(lab),
            "send_out_report_limit": send_out_report_limit_text(lab),
            "call_log_print_help": CALL_LOG_PRINT_HELP,
            "contacts": service.contacts() if lab else [],
            "directors": [service.director()] if lab else [],
            "history": _history() if lab else [],
            **roles,
        }
    return render(request, "core/lab_profile.html", context)


def menu_reading(request, reader):
    """The menu's reading of the reader's roles and capabilities, taken in the page's one reading so
    the menu agrees with the page (they override the context processor's)."""
    roles, capabilities = roles_and_capabilities(reader)
    return {
        "user_roles": roles,
        "user_capabilities": capabilities,
        "can_manage_clients": bool(roles & set(CLIENT_ROLES)),
    }


def _never_stored(view):
    """Every answer of the view, its refusals included (a 403, a 404, the sign-in redirect), is
    marked never to be stored by the browser or a proxy: a refused form shows what was typed."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except (Http404, PermissionDenied) as exc:
            response = response_for_exception(request, exc)
        add_never_cache_headers(response)
        return response

    return wrapped


@_never_stored
@login_required
def lab_contact_edit(request, kind):
    """Record, change or clear the security contact, the privacy contact or the laboratory director
    (the admin role), with a reason. The title, the initial values and the revision the form
    carries all come from one reading of the contact; a change saved in between is refused with
    the input kept."""
    require_role(request.user, *service.PROFILE_ROLES)
    if kind not in LabContact.Kind.values:
        raise Http404("No such contact.")
    origin = request.GET.get("from", "")
    back = CONTACT_RETURNS.get(origin, "lab-profile")
    contact = service.contact(kind)
    label = contact.get_kind_display()
    form = None
    if _lab() is not None:
        form = LabContactForm(
            request.POST if request.method == "POST" else None,
            initial={**service.contact_values(contact), "expected_revision": contact.revision},
        )
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_contact(
                    actor=request.user,
                    kind=kind,
                    values={name: form.cleaned_data[name] for name in service.CONTACT_FIELDS},
                    expected_revision=form.cleaned_data["expected_revision"],
                    reason=form.cleaned_data["reason"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                if changed:
                    messages.success(request, f"{label} saved.")
                else:
                    messages.info(request, "No changes to save.")
                return redirect(back)
    response = render(
        request,
        "core/lab_contact_form.html",
        {
            "page_title": f"Edit {label.lower()}",
            "form": form,
            "contact_label": label,
            "cancel_url": reverse(back),
        },
    )
    return response


def _form_page(request, form, *, title, submit_label, multipart=False, notes=()):
    return render(
        request,
        "core/lab_profile_form.html",
        {
            "page_title": title,
            "form": form,
            "submit_label": submit_label,
            "multipart": multipart,
            "notes": notes,
        },
    )


@login_required
def lab_profile_edit(request):
    require_role(request.user, *service.PROFILE_ROLES)
    lab = _lab()
    form = None
    if lab is not None:
        form = LabIdentityForm(request.POST if request.method == "POST" else None, instance=lab)
        protect_form(form, lab)
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_identity(
                    actor=request.user,
                    values={name: form.cleaned_data[name] for name in service.IDENTITY_FIELDS},
                    expected_state=form.cleaned_data.get("original_state"),
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(request, changed, "Laboratory profile saved.")
    return _form_page(
        request,
        form,
        title="Edit laboratory profile",
        submit_label="Save changes",
        notes=(
            "Staff see these details on the profile and client portal accounts on their portal "
            "home. The laboratory name is set when the application is installed and is not "
            "changed here.",
        ),
    )


@_never_stored
@login_required
def lab_fixative_limit_edit(request):
    return _edit_limit(
        request,
        form_class=FixativeLimitForm,
        field="fixative_limit_hours",
        unit="hour",
        save=service.save_fixative_limit,
        label="Longest time in fixative",
        note="Hours from when the tissue was placed in fixative to grossing. The dashboard and the "
        "grossing queue use it, and show nothing for it until it is set.",
    )


@_never_stored
@login_required
def lab_oral_limit_edit(request):
    return _edit_limit(
        request,
        form_class=OralAuthorizationLimitForm,
        field="oral_authorization_limit_days",
        unit="day",
        save=service.save_oral_authorization_limit,
        label="Oral authorization limit",
        note="This work target flags oral requests still awaiting written authorization once "
        "more than this many calendar days have passed since the laboratory received the case.",
    )


@_never_stored
@login_required
def lab_case_delay_edit(request):
    return _edit_limit(
        request,
        form_class=CaseDelayForm,
        field="case_delay_days",
        unit="day",
        save=service.save_case_delay,
        label="Case delay limit",
        note="The supervisor dashboard and Quality indicators use this limit for open cases "
        "and first sign-outs. A change applies to every month shown.",
    )


@_never_stored
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_intraoperative_limit_edit(request):
    return _edit_limit(
        request,
        form_class=IntraoperativeReportLimitForm,
        field="intraoperative_report_minutes",
        unit="minute",
        save=service.save_intraoperative_report_limit,
        label="Intraoperative report limit",
        note="The Quality indicators page applies this target to every month shown. It measures "
        "elapsed time from consultation receipt to reporting.",
    )


@_never_stored
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_portal_order_limit_edit(request):
    return _edit_limit(
        request,
        form_class=PortalOrderLimitForm,
        field="portal_order_limit_days",
        unit="day",
        save=service.save_portal_order_limit,
        label="Portal order limit",
        note="Calendar days from the collection date on the order. The Accessioning and client "
        "services dashboard counts the orders that wait longer for a case, and Portal orders "
        "marks them.",
    )


@_never_stored
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_unopened_report_limit_edit(request):
    return _edit_limit(
        request,
        form_class=UnopenedReportLimitForm,
        field="unopened_report_limit_days",
        unit="day",
        save=service.save_unopened_report_limit,
        label="Unopened report limit",
        note="Calendar days from signing. The Accessioning and client services dashboard counts "
        "the reports the ordering practice has not opened in the portal for longer, and Reports "
        "not opened marks them.",
    )


@_never_stored
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_send_out_report_limit_edit(request):
    return _edit_limit(
        request,
        form_class=SendOutReportLimitForm,
        field="send_out_report_limit_days",
        unit="day",
        save=service.save_send_out_report_limit,
        label="Send-out report limit",
        note="Calendar days from the date sent. The Accessioning and client services dashboard "
        "counts the send-outs that wait longer for a report, and Send-outs marks them.",
    )


@transaction.non_atomic_requests
@_never_stored
@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def lab_call_log_edit(request):
    with one_reading():
        require_role(reading_account(request), *service.PROFILE_ROLES)
        lab = _lab()
    form = None
    if lab is not None:
        form = CallLogPlacementForm(
            request.POST if request.method == "POST" else None,
            initial={"call_log_placement": lab.call_log_placement},
        )
        protect_form(form, lab)
        if request.method == "POST" and form.is_valid():
            try:
                service.save_call_log_placement(
                    actor=request.user,
                    placement=form.cleaned_data["call_log_placement"],
                    reason=form.cleaned_data["reason"],
                    expected_state=form.cleaned_data["original_state"],
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(request, True, "Call log on reports saved.")
    return _form_page(
        request,
        form,
        title="Edit call log on reports",
        submit_label="Save changes",
        notes=(CALL_LOG_PRINT_HELP,),
    )


def _edit_limit(request, *, form_class, field, unit, save, label, note):
    require_role(request.user, *service.PROFILE_ROLES)
    lab = _lab()
    form = None
    if lab is not None:
        form = form_class(
            request.POST if request.method == "POST" else None,
            initial={field: getattr(lab, field)},
        )
        protect_form(form, lab)
        if request.method == "POST" and form.is_valid():
            value = form.cleaned_data[field]
            try:
                save(
                    actor=request.user,
                    expected_state=form.cleaned_data["original_state"],
                    reason=form.cleaned_data["reason"],
                    **{f"{unit}s": value},
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                message = "cleared" if value is None else f"set to {_duration(value, unit)}"
                return _saved(request, True, f"{label} {message}.")
    return _form_page(
        request,
        form,
        title=f"Edit {label.lower()}",
        submit_label="Save changes",
        notes=(note,),
    )


@login_required
def lab_logo_edit(request):
    require_role(request.user, *service.PROFILE_ROLES)
    lab = _lab()
    form = None
    if lab is not None:
        posted = request.method == "POST"
        form = LabLogoForm(request.POST if posted else None, request.FILES if posted else None)
        protect_form(form, lab)
        if posted and form.is_valid():
            try:
                _, changed = service.set_logo(
                    actor=request.user,
                    uploaded=form.cleaned_data["logo"],
                    expected_state=form.cleaned_data.get("original_state"),
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(request, changed, "Logo saved.")
    replacing = lab is not None and lab.logo_id is not None
    return _form_page(
        request,
        form,
        title="Replace logo" if replacing else "Upload logo",
        submit_label="Replace logo" if replacing else "Upload logo",
        multipart=True,
        notes=(
            "The logo is shown on the profile and on the client portal home. Earlier logos stay "
            "stored, so the profile history can show them.",
        ),
    )


@login_required
@require_POST
def lab_logo_remove(request):
    require_role(request.user, *service.PROFILE_ROLES)
    try:
        # The page's confirmation always sends the token; a request without one is refused.
        _, changed = service.remove_logo(
            actor=request.user, expected_state=request.POST.get("original_state", "")
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("lab-profile")
    return _saved(request, changed, "Logo removed.")


@login_required
@require_GET
def lab_logo_image(request, sha256):
    """Staff may open any stored logo (the profile history shows earlier ones); a client portal
    account only the laboratory's current logo, which its portal home shows."""
    if request.user.client_id is not None:
        current = service.logo_facts(_lab())
        if not request.user.is_active or not current or current["sha256"] != sha256:
            raise Http404("No such logo.")
    else:
        require_staff(request.user)
    found = service.logo_image(sha256)
    if found is None:
        raise Http404("No such logo.")
    data, content_type = found
    response = HttpResponse(data, content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    # Content-addressed: the bytes behind a hash never change. An image, not a page: it keeps
    # this caching when the answers to a signed-in session are marked no-store (accounts.sessions).
    response["Cache-Control"] = "private, max-age=31536000, immutable"
    response.vr_cacheable = True
    return response


@login_required
def lab_certificate_edit(request, pk=None):
    require_role(request.user, *service.PROFILE_ROLES)
    instance = get_object_or_404(LabCertificate, pk=pk) if pk else None
    lab = _lab()
    form = None
    if lab is not None:
        form = LabCertificateForm(
            request.POST if request.method == "POST" else None, instance=instance
        )
        protect_form(form, instance)
        if request.method == "POST" and form.is_valid():
            try:
                _, changed = service.save_certificate(
                    actor=request.user,
                    instance=form.save(commit=False),
                    expected_state=form.cleaned_data.get("original_state"),
                )
            except ValidationError as exc:
                _service_errors(form, exc)
            else:
                return _saved(
                    request, changed, "Certificate saved." if instance else "Certificate added."
                )
    return _form_page(
        request,
        form,
        title=f"Edit {instance}" if instance else "Add certificate",
        submit_label="Save changes" if instance else "Add certificate",
        notes=(
            "Record the certificate as issued. It is listed as recorded and nothing is checked "
            "against it.",
        ),
    )


@login_required
@require_POST
def lab_certificate_remove(request, pk):
    require_role(request.user, *service.PROFILE_ROLES)
    try:
        removed = service.remove_certificate(
            actor=request.user, pk=pk, expected_state=request.POST.get("original_state", "")
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request,
            f"Removed certificate {removed['authority']} {removed['number']}.",
        )
    return redirect("lab-profile")
