"""Editing surface metadata for progressive enhancement, never authorization policy."""

import re
from dataclasses import dataclass
from functools import cache

from django.urls import URLResolver, get_resolver

# Dedicated editing pages only. Record pages with inline actions remain record pages. A page
# with reveal controls in it is not a plain editing form either, and stays a page: Move to
# another patient (cases:move) compares two patients whose names and dates of birth are revealed
# in place, after Confirm it is you when asked, and its comparison has an address of its own.
# Bill-to and coverage (billing:details) is opened as a reveal of the patient's coverage details
# when the reader may see them, as Correct details of a patient (patients:edit) is: a page.
FORM_SURFACES = {
    "clients:client-create": "lg",
    "clients:client-edit": "lg",
    "clients:contact-create": "lg",
    "clients:contact-edit": "lg",
    "clients:site-create": "lg",
    "clients:site-edit": "lg",
    "clients:portal-access-edit": "lg",
    "announcement-create": "lg",
    "announcement-edit": "lg",
    "lab-profile-edit": "lg",
    "lab-fixative-limit-edit": "lg",
    "lab-oral-limit-edit": "lg",
    "lab-case-delay-edit": "lg",
    "lab-intraoperative-limit-edit": "lg",
    "lab-portal-order-limit-edit": "lg",
    "lab-unopened-report-limit-edit": "lg",
    "lab-send-out-report-limit-edit": "lg",
    "lab-call-log-edit": "lg",
    "labels:layout-edit": "lg",
    "lab-logo-edit": "lg",
    "lab-certificate-create": "lg",
    "lab-certificate-edit": "lg",
    "lab-contact-edit": "lg",
    "session-limits-edit": "lg",
    "second-factor-edit": "lg",
    "reveal-confirmation-edit": "lg",
    "signout:assign": "lg",
    "signout:take": "lg",
    "further_work:order": "lg",
    "further_work:order-panel": "lg",
    "further_work:produce": "lg",
    "further_work:stain": "lg",
    "further_work:check": "lg",
    "further_work:start": "lg",
    "further_work:scan": "lg",
    "further_work:end": "lg",
    "further_work:cancel": "lg",
    "further_work:invalidate": "lg",
    "further_work:abandon": "lg",
    "emergency:settings": "lg",
    "emergency:start": "lg",
    # The draft editor keeps the case's clinical information and specimen parts beside the form.
    "signout:diagnosis-new": "xl",
    "signout:diagnosis-edit": "xl",
    "signout:marker-slide": "lg",
    "signout:marker-completion": "lg",
    "cases:correct": "lg",
    "cases:correct-part": "lg",
    "cases:cancel": "lg",
    "cytology:part-record": "lg",
    "cytology:gynecology-history": "lg",
    "cytology:gynecology-action": "lg",
    "cytology:rescreen-action": "lg",
    "cytology:correlation-action": "lg",
    "cytology:rescreen-policy": "lg",
    "histology:gynecology-slide": "lg",
    "cytology:direct": "lg",
    "cytology:cell-block": "lg",
    "cytology:screening-action": "lg",
    "cytology:workload-declaration": "lg",
    "cytology:workload-assessment": "lg",
    "cytology:workload-policy": "lg",
    "reports:section_codes_edit": "lg",
    "reports:copy_add": "lg",
    "reports:copy_withdraw": "lg",
    "reports:delivery_record": "lg",
    "reports:delivery_void": "lg",
    "reports:contact_record": "lg",
    "reports:contact_correct": "lg",
    "reports:contact_void": "lg",
    "reports:finding_raise": "lg",
    "reports:finding_flag_result": "lg",
    "reports:finding_retract": "lg",
    "reports:call_record": "lg",
    "reports:call_correct": "lg",
    "reports:call_void": "lg",
    "catalog:amendment-category-create": "lg",
    "catalog:amendment-category-edit": "lg",
    "catalog:remote-site-create": "lg",
    "catalog:remote-site-edit": "lg",
    "catalog:marker-choice-create": "lg",
    "catalog:marker-choice-edit": "lg",
    "catalog:marker-panel-create": "lg",
    "catalog:marker-panel-edit": "lg",
    "catalog:report-template-create": "xl",
    "catalog:report-template-edit": "xl",
    "catalog:report-template-retire": "lg",
    "catalog:clinical-section-create": "lg",
    "catalog:clinical-section-edit": "lg",
    "catalog:specimen-type-create": "lg",
    "catalog:specimen-type-edit": "lg",
    "catalog:unit-create": "lg",
    "catalog:unit-edit": "lg",
    "catalog:clinical-test-create": "lg",
    "catalog:clinical-test-edit": "lg",
    "catalog:result-field-create": "lg",
    "catalog:result-field-edit": "lg",
    "catalog:reference-interval-create": "lg",
    "catalog:reference-interval-retire": "lg",
    "catalog:gynecology-choice-create": "lg",
    "catalog:gynecology-choice-edit": "lg",
    "catalog:gynecology-authority-grant": "lg",
    "catalog:gynecology-authority-withdraw": "lg",
    "processing:start": "lg",
    "processing:end": "xl",
    "processing:embed": "lg",
    "stain_runs:start": "lg",
    "stain_runs:end": "xl",
    "stain_runs:abandon": "xl",
    "stain_runs:lot-record": "lg",
    "stain_runs:lot-correct": "lg",
    "stain_runs:lot-remove": "lg",
    "consultation_returns:select": "lg",
    "consultation_returns:review": "lg",
    "consultation_returns:correct": "lg",
    "consultation_returns:void": "lg",
    "intraoperative:receive": "lg",
    "intraoperative:correct": "lg",
    "intraoperative:result": "lg",
    "intraoperative:void": "lg",
    "intraoperative:correlate": "lg",
    "custody:handover": "lg",
    "custody:correct": "lg",
    "custody:location-create": "lg",
    "custody:location-edit": "lg",
    "retention:rule-create": "lg",
    "retention:rule-edit": "lg",
    "retention:hold-place": "lg",
    "retention:hold-release": "lg",
    "external_systems:create": "lg",
    "external_systems:edit": "lg",
    "external_systems:image-add": "lg",
    "external_systems:image-remove": "lg",
    "external_systems:identifier-add": "lg",
    "external_systems:identifier-remove": "lg",
    "clinical:order": "lg",
    "clinical:cancel": "lg",
    "clinical:result": "lg",
    "clinical:review": "lg",
    "clinical:return": "lg",
    "clinical:confirm": "lg",
    "outbound:target-create": "lg",
    "outbound:target-edit": "lg",
    "outbound:resend": "lg",
    "reportable:reported": "lg",
    "reportable:not-reportable": "lg",
    "reportable:return": "lg",
    "reportable:list-create": "lg",
    "reportable:list-edit": "lg",
    "reportable:rules-add": "lg",
    "reportable:rule-retire": "lg",
    # Linking an order to a case (portal_orders:link) compares two patients with reveals: a page.
    "portal_orders:unlink": "lg",
    "portal_orders:close": "lg",
    "portal_orders:reopen": "lg",
    "outages:open": "lg",
    "outages:correct": "lg",
    "outages:close": "lg",
    "outages:reopen": "lg",
    "outages:receipt-enter": "lg",
    "outages:receipt-correct": "lg",
    "outages:receipt-match": "lg",
    "outages:receipt-confirm": "lg",
    "outages:receipt-without-case": "lg",
    "archive:box-create": "lg",
    "archive:box-move": "lg",
    "archive:remove": "lg",
    "archive:loan-create": "lg",
    "archive:loan-authorize": "lg",
    "archive:loan-cancel": "lg",
    "archive:disposal-authorize": "lg",
    "archive:disposal-record": "lg",
    "archive:disposal-cancel": "lg",
    "referrals:laboratory-create": "lg",
    "referrals:laboratory-edit": "lg",
    "referrals:dispatch-create": "xl",
    "referrals:dispatch-correct": "lg",
    "referrals:dispatch-cancel": "lg",
    "referrals:dispatch-void": "lg",
    "referrals:dispatch-stop": "lg",
    "referrals:dispatch-return": "lg",
    "referrals:source-upload": "xl",
    "referrals:source-review": "lg",
    "referrals:source-withdraw": "lg",
    "snippets:create": "lg",
    "snippets:edit": "lg",
    "snippets:retire": "lg",
}


@dataclass(frozen=True)
class FormSurface:
    size: str


def surface_for_request(request):
    """Return presentation metadata for an already resolved request."""
    match = getattr(request, "resolver_match", None)
    size = FORM_SURFACES.get(match.view_name) if match is not None else None
    return FormSurface(size) if size else None


@cache
def form_route_patterns():
    """Return JavaScript-compatible path regexes from Django's canonical routes.

    The current application's converters use regex syntax shared by Python and JS.
    Remove Python's named-group spelling and end anchor before exposing the patterns.
    Callers match URL.pathname, without its query string or fragment.
    """
    result = []

    def visit(resolver, prefix="", namespaces=()):
        for route in resolver.url_patterns:
            regex = route.pattern.regex.pattern.removeprefix("^")
            if isinstance(route, URLResolver):
                child_namespaces = namespaces + ((route.namespace,) if route.namespace else ())
                visit(route, prefix + regex, child_namespaces)
                continue
            name = ":".join((*namespaces, route.name)) if route.name else ""
            if name not in FORM_SURFACES:
                continue
            pattern = re.sub(r"\(\?P<[^>]+>", "(?:", prefix + regex)
            pattern = pattern.replace(r"\Z", "$")
            if not pattern.endswith("$"):
                pattern += "$"
            result.append({"pattern": "^/" + pattern, "size": FORM_SURFACES[name]})

    visit(get_resolver())
    return result
