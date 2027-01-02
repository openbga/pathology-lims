"""Application navigation: which sidebar or portal item each page marks, and the section tab sets.

This module is the one declaration of the route-to-item mapping (docs/ui-standards.md section 3,
rule 4). Every page beneath a list marks that list's item, so each item names the routes it owns
besides its own list. A route appears under one item at most; routes reached from the user menu
(account pages) mark none. tests/test_navigation.py checks that every HTML route is declared here
or in its own exemption lists, and that each item's label equals its list page's title.

Templates use:
  {% load navigation %}
  {% nav_item "clients" %}            one sidebar item (includes/nav_link.html)
  {% portal_nav_item "portal-home" %}  one client-portal item (same include, portal markup)
  {% section_tabs "<name>" %}          a declared tab set (includes/section_tabs.html)

Staff menu visibility follows work capabilities below; views still enforce record access.
"""

from dataclasses import dataclass

from django import template
from django.core.exceptions import ImproperlyConfigured
from django.urls import NoReverseMatch, reverse

from accounts.roles import (
    RECORD_RESULTS_CAPABILITY,
    RESCREEN_CYTOLOGY_CAPABILITY,
    REVIEW_ACCESS_CAPABILITY,
    REVIEW_RESULTS_CAPABILITY,
    ROLES,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    roles_and_capabilities,
)

register = template.Library()


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    url_name: str  # the list or overview the item opens; it marks the item too
    icon: str = ""
    routes: tuple[str, ...] = ()  # further view names (record, form, action pages) it marks


@dataclass(frozen=True)
class Tab:
    label: str
    url_name: str
    visible_if: str = ""


@dataclass(frozen=True)
class TabSet:
    label: str  # accessible name of the <nav>
    tabs: tuple[Tab, ...]


STAFF_NAV = (
    NavItem("dashboard", "Dashboard", "dashboard", "house"),
    NavItem(
        "quality",
        "Quality indicators",
        "quality-indicators",
        "calendar3",
        ("quality-records", "quality-turnaround"),
    ),
    # Clients
    NavItem(
        "clients",
        "Client organizations",
        "clients:client-list",
        "building",
        (
            "clients:client-create",
            "clients:client-detail",
            "clients:client-edit",
            "clients:contact-create",
            "clients:contact-edit",
            "clients:portal-access-edit",
            "clients:site-create",
            "clients:site-edit",
            "clients:client-timeline",
        ),
    ),
    NavItem(
        "clinicians",
        "Clinicians",
        "clinicians:list",
        "person-vcard",
        (
            "clinicians:create",
            "clinicians:detail",
            "clinicians:edit",
            "clinicians:identifier-add",
            "clinicians:identifier-edit",
            "clinicians:affiliation-add",
            "clinicians:affiliation-edit",
        ),
    ),
    # Records
    NavItem("scan", "Scan", "stations:scan", "upc", ("stations:check",)),
    NavItem(
        "cases",
        "Cases",
        "cases:list",
        "journal-text",
        (
            "cases:new",
            "cases-delayed",
            "cases:detail",
            "cases:files",
            "cases:collection-age",
            "cases:container-label",
            "cases:consultation-source",
            "cases:consultation-correct-source",
            "cases:consultation-receipt",
            "cases:consultation-correct-receipt",
            "cases:consultation-reveal-receipt",
            "consultation_returns:inventory",
            "consultation_returns:select",
            "consultation_returns:review",
            "consultation_returns:correct",
            "consultation_returns:void",
            "intraoperative:history",
            "intraoperative:receive",
            "intraoperative:correct",
            "intraoperative:result",
            "intraoperative:void",
            "intraoperative:correlate",
            "emergency:start",
            "cases:correct",
            "cases:correct-part",
            "cases:cancel",
            "cases:move",
            "cytology:case",
            "cytology:part",
            "cytology:part-record",
            "cytology:gynecology-history",
            "cytology:gynecology",
            "cytology:gynecology-action",
            "histology:gynecology-slide",
            "cytology:direct",
            "cytology:cell-block",
            "cytology:preparation",
            "cytology:screening-action",
            "requisitions:raise",
            "requisitions:contact",
            "requisitions:decide",
            "requisitions:oral",
            "requisitions:solicit",
            "requisitions:authorize",
            "requisitions:authorization-withdraw",
            "reports:gynecology-sign",
            "reports:copies",
            "reports:copy_add",
            "reports:copy_withdraw",
            "reports:outstanding_findings",
            "reports:call_log",
            "reports:finding_raise",
            "reports:finding_flag_result",
            "reports:finding_retract",
            "reports:call_record",
            "reports:call_correct",
            "reports:call_void",
            "further_work:detail",
            "further_work:order",
            "further_work:order-panel",
            "further_work:produce",
            "further_work:stain",
            "further_work:check",
            "further_work:start",
            "further_work:scan",
            "further_work:end",
            "further_work:cancel",
            "further_work:invalidate",
            "further_work:abandon",
            "custody:history",
            "custody:handover",
            "custody:correct",
            "referrals:dispatch-create",
            "referrals:dispatch-detail",
            "referrals:dispatch-correct",
            "referrals:dispatch-cancel",
            "referrals:dispatch-void",
            "referrals:dispatch-stop",
            "referrals:dispatch-return",
            "referrals:source-history",
            "referrals:source-upload",
            "referrals:source-review",
            "referrals:source-withdraw",
            "referrals:source-reveal",
            "coding:case",
            "coding:site-add",
            "coding:diagnosis-add",
            "coding:remove",
            "external_systems:images",
            "external_systems:image-add",
            "external_systems:image-remove",
            "external_systems:identifiers",
            "external_systems:identifier-add",
            "external_systems:identifier-remove",
            "clinical:order",
            "clinical:cancel",
            "clinical:result",
            "clinical:review",
            "clinical:return",
            "clinical:confirm",
            "retention:hold-place",
            "retention:hold-release",
            "billing:details",
        ),
    ),
    NavItem(
        "client-orders",
        "Portal orders",
        "portal_orders:list",
        "inbox",
        (
            "portal_orders:detail",
            "portal_orders:accession",
            "portal_orders:link",
            "portal_orders:unlink",
            "portal_orders:close",
            "portal_orders:reopen",
        ),
    ),
    NavItem(
        "outage-receipts",
        "Outage receipts",
        "outages:list",
        "clock-history",
        (
            "outages:open",
            "outages:outage",
            "outages:correct",
            "outages:close",
            "outages:reopen",
            "outages:receipt-enter",
            "outages:receipt",
            "outages:receipt-correct",
            "outages:receipt-match",
            "outages:receipt-confirm",
            "outages:receipt-without-case",
            "outages:receipt-accession",
        ),
    ),
    NavItem(
        "deficiencies",
        "Deficiencies",
        "requisitions:deficiencies",
        "file-earmark-text",
        ("requisitions:holds", "requisitions:oral-requests"),
    ),
    NavItem(
        "report-delivery",
        "Versions not yet delivered by hand",
        "reports:undelivered",
        "envelope",
        ("reports:delivery", "reports:delivery_record", "reports:delivery_void"),
    ),
    NavItem("unopened-reports", "Reports not opened", "reports:unopened", "eye-slash"),
    NavItem("send-outs", "Send-outs", "referrals:dispatch-list", "box-arrow-right"),
    NavItem(
        "amended-reports",
        "Amended reports",
        "reports:amended_reports",
        "file-earmark-text",
        (
            "reports:amendment_contacts",
            "reports:contact_record",
            "reports:contact_correct",
            "reports:contact_void",
        ),
    ),
    NavItem(
        "grossing",
        "Grossing",
        "histology:queue",
        "scissors",
        (
            "histology:case",
            "labels:print",
            "histology:gross",
            "histology:blocks",
            "histology:correct",
            "histology:photographs",
            "histology:withdraw",
        ),
    ),
    NavItem(
        "processing",
        "Processing runs",
        "processing:runs",
        "list-check",
        ("processing:start", "processing:workspace", "processing:end", "processing:embed"),
    ),
    NavItem(
        "microtomy",
        "Microtomy",
        "histology:microtomy",
        "layers",
        (
            "histology:slides",
            "histology:cut",
            "histology:cut-case",
            "histology:prepare",
            "histology:cut-again",
        ),
    ),
    NavItem(
        "staining",
        "Staining and checking",
        "histology:staining",
        "eyedropper",
        (
            "further_work:queue",
            "histology:staining-case",
            "histology:rejected",
            "histology:stained",
            "histology:checked",
            "histology:scan",
            "histology:reject",
            "histology:send-back",
            "histology:ready-again",
        ),
    ),
    NavItem(
        "screening",
        "Screening",
        "cytology:screening",
        "search",
    ),
    NavItem(
        "rescreening",
        "Rescreening",
        "cytology:rescreening",
        "search",
        ("cytology:rescreen", "cytology:rescreen-action"),
    ),
    NavItem(
        "correlation",
        "Correlations and look-back reviews",
        "cytology:correlation",
        "search",
        (
            "cytology:correlation-trigger",
            "cytology:correlation-review",
            "cytology:correlation-action",
        ),
    ),
    NavItem(
        "cytology-statistics",
        "Annual cytology statistics",
        "cytology:statistics",
        "calendar3",
    ),
    NavItem(
        "my-workload",
        "My workload",
        "cytology:workload",
        "calendar3",
        ("cytology:workload-declaration",),
    ),
    NavItem(
        "workload-limits",
        "Workload limits",
        "cytology:workload-limits",
        "calendar3",
        ("cytology:workload-person", "cytology:workload-assessment"),
    ),
    NavItem("rescreen-policy", "Rescreening policy", "cytology:rescreen-policy", "search"),
    NavItem("workload-policy", "Workload policy", "cytology:workload-policy", "calendar3"),
    NavItem(
        "charge-lines",
        "Charge lines",
        "billing:lines",
        "list-check",
        (
            "billing:case-lines",
            "billing:line-add",
            "billing:line-void",
            "billing:exports",
            "billing:export-create",
        ),
    ),
    NavItem(
        "archive",
        "Archive",
        "archive:boxes",
        "inbox",
        (
            "archive:find",
            "archive:box-create",
            "archive:box",
            "archive:box-move",
            "archive:remove",
            "archive:loans",
            "archive:loan-create",
            "archive:loan",
            "archive:loan-authorize",
            "archive:loan-cancel",
            "archive:loan-return",
            "archive:disposals",
            "archive:disposal-due",
            "archive:disposal-authorize",
            "archive:disposal",
            "archive:disposal-record",
            "archive:disposal-cancel",
        ),
    ),
    NavItem(
        "stain-runs",
        "Stain runs",
        "stain_runs:runs",
        "eyedropper",
        (
            "stain_runs:repeat",
            "stain_runs:start",
            "stain_runs:workspace",
            "stain_runs:end",
            "stain_runs:abandon",
            "stain_runs:lots",
            "stain_runs:lot",
            "stain_runs:lot-record",
            "stain_runs:lot-correct",
            "stain_runs:lot-remove",
        ),
    ),
    NavItem("clinical-work", "Clinical tests to perform", "clinical:work", "list-check"),
    NavItem("clinical-review", "Clinical results to review", "clinical:to-review", "check2"),
    NavItem(
        "worklist",
        "Worklist",
        "signout:worklist",
        "list-check",
        (
            "further_work:waiting",
            "further_work:awaiting",
            "signout:case",
            "signout:assign",
            "signout:take",
            "signout:diagnosis-new",
            "signout:diagnosis-edit",
            "signout:diagnosis-remove",
            "signout:marker-slide",
            "signout:marker-completion",
            "signout:previous-relation",
            "signout:preview",
            "signout:review-ask",
            "signout:review-reply",
            "signout:review-close",
            "reports:sign",
            "reports:version",
            "reports:add_addendum",
            "reports:amend",
            "reports:amendment_worklist",
            "reports:clinical_to_sign",
            "reports:corrected_results",
        ),
    ),
    NavItem("unassigned", "Unassigned cases", "signout:unassigned", "inbox", ("signout:take-now",)),
    NavItem("uncoded", "Uncoded diagnoses", "coding:uncoded", "tag"),
    NavItem(
        "reportable-cases",
        "Reportable cases",
        "reportable:queue",
        "list-check",
        (
            "reportable:entry",
            "reportable:reported",
            "reportable:not-reportable",
            "reportable:return",
        ),
    ),
    NavItem(
        "patients",
        "Patients",
        "patients:list",
        "person-badge",
        (
            "patients:find",
            "patients:create",
            "patients:detail",
            "patients:edit",
            "patients:status",
            "patients:identifier-add",
            "patients:identifier-status",
            "patients:identifier-correct",
            "patients:duplicates",
            "patients:merge",
            "patients:merges",
        ),
    ),
    # Setup: laboratory profile and the frame's own items
    NavItem(
        "lab-profile",
        "Laboratory profile",
        "lab-profile",
        "sliders",
        (
            "lab-profile-edit",
            "lab-logo-edit",
            "lab-certificate-create",
            "lab-certificate-edit",
            "lab-contact-edit",
            "lab-fixative-limit-edit",
            "lab-oral-limit-edit",
            "lab-case-delay-edit",
            "lab-intraoperative-limit-edit",
            "lab-portal-order-limit-edit",
            "lab-unopened-report-limit-edit",
            "lab-send-out-report-limit-edit",
            "lab-call-log-edit",
        ),
    ),
    NavItem(
        "security-settings",
        "Security settings",
        "security-settings",
        "shield-lock",
        (
            "session-limits-edit",
            "second-factor-edit",
            "reveal-confirmation-edit",
            "emergency:settings",
        ),
    ),
    NavItem(
        "emergency-access", "Emergency access", "emergency:list", "shield-lock", ("emergency:use",)
    ),
    NavItem(
        "assistant-access",
        "Assistant access",
        "assistants:settings",
        "key",
        (
            "assistants:edit",
            "assistants:client-add",
            "assistants:client-edit",
            "assistants:all-connections",
            "assistants:end",
        ),
    ),
    NavItem(
        "access-review",
        "Access review",
        "access_review:workspace",
        "list-check",
        (
            "access_review:person",
            "access_review:patient",
            "access_review:findings",
            "access_review:finding",
            "access_review:assistants",
        ),
    ),
    NavItem(
        "reference-data",
        "Reference data",
        "catalog:case-type-list",
        "list-check",
        tuple(
            f"catalog:{kind}-{page}"
            for kind in (
                "case-type",
                "procedure",
                "fixative",
                "priority",
                "sex-value",
                "stain",
                "marker-choice",
                "marker-panel",
                "gynecology-choice",
            )
            for page in ("list", "create", "detail", "edit")
            if (kind, page) != ("case-type", "list")
        )
        + (
            "catalog:stain-revision",
            "catalog:marker-choice-history",
            "catalog:marker-panel-history",
            "catalog:gynecology-choice-history",
            "catalog:gynecology-authority-list",
            "catalog:gynecology-authority-detail",
            "catalog:gynecology-authority-grant",
            "catalog:gynecology-authority-withdraw",
            "catalog:report-template-list",
            "catalog:report-template-create",
            "catalog:report-template-import",
            "catalog:report-template-detail",
            "catalog:report-template-edit",
            "catalog:report-template-retire",
            "catalog:report-template-history",
            "catalog:report-template-version",
            "catalog:report-template-file",
        ),
    ),
    NavItem(
        "clinical-tests",
        "Clinical tests",
        "catalog:clinical-test-list",
        "list-check",
        tuple(
            f"catalog:{kind}-{page}"
            for kind in ("clinical-test", "clinical-section", "specimen-type", "unit")
            for page in ("list", "create", "detail", "edit")
            if (kind, page) != ("clinical-test", "list")
        )
        + (
            "catalog:clinical-test-version",
            "catalog:result-field-create",
            "catalog:result-field-edit",
            "catalog:reference-interval-create",
            "catalog:reference-interval-retire",
        ),
    ),
    NavItem(
        "deficiency-reasons",
        "Deficiency reasons",
        "catalog:deficiency-reason-list",
        "list-check",
        (
            "catalog:deficiency-reason-create",
            "catalog:deficiency-reason-detail",
            "catalog:deficiency-reason-edit",
        ),
    ),
    NavItem(
        "amendment-categories",
        "Amendment categories",
        "catalog:amendment-category-list",
        "list-check",
        (
            "catalog:amendment-category-create",
            "catalog:amendment-category-detail",
            "catalog:amendment-category-edit",
        ),
    ),
    NavItem(
        "remote-sites",
        "Remote sites",
        "catalog:remote-site-list",
        "list-check",
        (
            "catalog:remote-site-create",
            "catalog:remote-site-detail",
            "catalog:remote-site-edit",
        ),
    ),
    NavItem(
        "report-section-codes",
        "Report section codes",
        "reports:section_codes",
        "tag",
        ("reports:section_codes_edit",),
    ),
    NavItem(
        "text-snippets",
        "Text snippets",
        "snippets:list",
        "journal-text",
        ("snippets:create", "snippets:detail", "snippets:edit", "snippets:retire"),
    ),
    NavItem(
        "turnaround",
        "Turnaround targets",
        "catalog:turnaround",
        "clock-history",
        (
            "catalog:working-days-edit",
            "catalog:turnaround-target-create",
            "catalog:turnaround-target-edit",
        ),
    ),
    NavItem(
        "code-systems",
        "Code systems",
        "codes:system-list",
        "tag",
        (
            "codes:system-create",
            "codes:system-detail",
            "codes:system-edit",
            "codes:concept-load",
            "codes:concept-list",
        ),
    ),
    NavItem(
        "identifier-schemes",
        "Identifier schemes",
        "clinicians:scheme-list",
        "upc",
        ("clinicians:scheme-create", "clinicians:scheme-edit"),
    ),
    NavItem(
        "label-layouts",
        "Label layouts",
        "labels:layout-list",
        "upc",
        ("labels:layout-detail", "labels:layout-edit"),
    ),
    NavItem(
        "locations",
        "Locations",
        "custody:location-list",
        "layers",
        ("custody:location-create", "custody:location-edit"),
    ),
    NavItem(
        "referral-laboratories",
        "Referral laboratories",
        "referrals:laboratory-list",
        "building",
        ("referrals:laboratory-detail", "referrals:laboratory-create", "referrals:laboratory-edit"),
    ),
    NavItem(
        "external-systems",
        "External systems",
        "external_systems:list",
        "building",
        ("external_systems:create", "external_systems:edit"),
    ),
    NavItem(
        "reportable-lists",
        "Reportable tumor lists",
        "reportable:lists",
        "list-check",
        (
            "reportable:list",
            "reportable:list-create",
            "reportable:list-edit",
            "reportable:rules-add",
            "reportable:rule-retire",
        ),
    ),
    NavItem(
        "import-export",
        "Import and export",
        "dataimport:index",
        "arrow-down-up",
        ("dataimport:upload",),
    ),
    NavItem("record-retention", "Record retention", "record-retention", "archive"),
    NavItem(
        "retention-rules",
        "Retention rules",
        "retention:rules",
        "calendar3",
        ("retention:rule-create", "retention:rule-edit"),
    ),
    NavItem(
        "charge-rules",
        "Charge rules",
        "billing:rules",
        "tag",
        ("billing:rule-create", "billing:rule-edit"),
    ),
    NavItem("scheduled-jobs", "Scheduled jobs", "jobs:overview", "arrow-counterclockwise"),
    NavItem(
        "outbound-messages",
        "Outbound messages",
        "outbound:messages",
        "file-earmark-arrow-up",
        ("outbound:message", "outbound:resend"),
    ),
    NavItem(
        "export-targets",
        "Export targets",
        "outbound:targets",
        "box-arrow-right",
        ("outbound:target-create", "outbound:target-edit"),
    ),
    NavItem(
        "announcements",
        "Announcements",
        "announcement-list",
        "megaphone",
        ("announcement-create", "announcement-edit"),
    ),
    # Django admin renders its own chrome, so no shell page marks this item.
    NavItem("accounts-roles", "Accounts & roles", "admin:index", "people"),
)

PORTAL_NAV = (
    NavItem("portal-home", "Home", "portal:home"),
    NavItem("portal-cases", "Cases", "portal:cases", routes=("portal:case",)),
    NavItem(
        "portal-orders", "Orders", "portal:orders", routes=("portal:order-new", "portal:order")
    ),
)

# Work destinations, not a second authorization policy. Staff may still follow related-record
# links to readable pages outside their menu. Admin's operational roles are expanded by
# effective_roles. A section key is also its accent line (--vr-line-<key> in static/css/app.css).
# Feature work adds its sections (accessioning, testing, reporting) between home and setup.
STAFF_SECTIONS = (
    ("home", "", ("dashboard", "quality")),
    ("clients", "Clients", ("clients", "clinicians")),
    (
        "records",
        "Records",
        (
            "scan",
            "cases",
            "client-orders",
            "outage-receipts",
            "deficiencies",
            "report-delivery",
            "unopened-reports",
            "amended-reports",
            "send-outs",
            "grossing",
            "processing",
            "microtomy",
            "staining",
            "screening",
            "rescreening",
            "correlation",
            "cytology-statistics",
            "my-workload",
            "workload-limits",
            "stain-runs",
            "clinical-work",
            "clinical-review",
            "archive",
            "charge-lines",
            "worklist",
            "unassigned",
            "uncoded",
            "reportable-cases",
            "patients",
        ),
    ),
    (
        "setup",
        "Setup",
        (
            "lab-profile",
            "workload-policy",
            "rescreen-policy",
            "security-settings",
            "emergency-access",
            "assistant-access",
            "access-review",
            "reference-data",
            "clinical-tests",
            "deficiency-reasons",
            "amendment-categories",
            "remote-sites",
            "report-section-codes",
            "text-snippets",
            "turnaround",
            "code-systems",
            "reportable-lists",
            "identifier-schemes",
            "label-layouts",
            "locations",
            "referral-laboratories",
            "external-systems",
            "export-targets",
            "import-export",
            "record-retention",
            "retention-rules",
            "charge-rules",
            "scheduled-jobs",
            "outbound-messages",
            "announcements",
            "accounts-roles",
        ),
    ),
)
STAFF_MENU_ROLES = {
    "dashboard": ROLES,
    "quality": ("supervisor",),
    "clients": ROLES,  # every staff role reads client organizations; CLIENT_ROLES change them
    "clinicians": ROLES,  # every staff role reads clinicians; CLINICIAN_ROLES change them
    "scan": ROLES,
    "cases": ROLES,
    # portal_orders.permissions.READER_ROLES: the staff who receive the specimens.
    "client-orders": ("supervisor", "client_services"),
    # outages.permissions.require_reader: the staff who accession cases.
    "outage-receipts": ("supervisor", "client_services"),
    "deficiencies": ("supervisor", "client_services"),
    "report-delivery": ("supervisor", "client_services"),
    "unopened-reports": ("supervisor", "client_services"),
    "amended-reports": ("supervisor", "client_services"),
    "send-outs": ROLES,  # every staff role reads the send-outs of a case
    # histology.permissions.GROSS_ROLES gross; every staff role reads a case's grossing page.
    "grossing": ("supervisor", "pathologist", "pathologists_assistant"),
    # Processing uses the same bench roles as cutting.
    "processing": ("supervisor", "histotechnologist"),
    # histology.permissions.CUT_ROLES cut; every staff role reads a case's slides page.
    "microtomy": ("supervisor", "histotechnologist"),
    # histology.permissions.CUT_ROLES stain and check; every staff role reads a case's page, and
    # SEND_BACK_ROLES send a ready case back from it.
    "staining": ("supervisor", "histotechnologist"),
    # Screeners open the default queue. Eligible Pathologists can open confirmation.
    "screening": ("cytotechnologist",),
    "rescreening": (),
    "correlation": ROLES,
    "cytology-statistics": ROLES,
    "my-workload": ("cytotechnologist",),
    "workload-limits": ROLES,
    "workload-policy": ("admin",),
    "rescreen-policy": ("admin",),
    "stain-runs": ("supervisor", "histotechnologist"),
    # clinical.permissions.READER_ROLES, and whoever records or reviews the results.
    "clinical-work": ("supervisor", "pathologist"),
    "clinical-review": ("supervisor", "pathologist"),
    "archive": ROLES,  # every staff role reads it; archive.permissions.FILE_ROLES file
    # signout.permissions.LIST_ROLES: those who assign cases and those who take them.
    "worklist": ("supervisor", "pathologists_assistant", "pathologist"),
    "unassigned": ("supervisor", "pathologists_assistant", "pathologist"),
    # signout.permissions.DRAFT_READERS read diagnosis drafts and the codes chosen for them.
    "uncoded": ("supervisor", "pathologists_assistant", "pathologist"),
    # reportable.permissions: the readers of diagnoses work the queue; supervisors keep the lists.
    "reportable-cases": ("supervisor", "pathologists_assistant", "pathologist"),
    "reportable-lists": ("supervisor",),
    "patients": ROLES,  # every staff role reads patients; KEEPER_ROLES (patients.permissions) keep
    "lab-profile": ROLES,  # every staff role reads it; the admin role changes it
    "security-settings": ("admin",),  # core.security_settings.SECURITY_ROLES
    "emergency-access": ("admin",),  # emergency.services.REVIEW_ROLES review the uses
    "assistant-access": ("admin",),  # assistants.policy: administrators set assistant access
    "access-review": ROLES,
    "text-snippets": ("pathologist", "supervisor"),
    "reference-data": ROLES,  # every staff role reads the lists; catalog.permissions keeps them
    "clinical-tests": ROLES,  # every staff role reads the tests; catalog.permissions keeps them
    "turnaround": ROLES,  # every staff role reads the targets; catalog.permissions keeps them
    "code-systems": ROLES,  # every staff role reads them; codes.permissions keeps them
    # Every staff role reads the list; the supervisor keeps it, and client services use it most.
    "identifier-schemes": ("supervisor", "client_services"),
    "deficiency-reasons": ("supervisor", "client_services"),
    "amendment-categories": ("supervisor",),
    "remote-sites": ("supervisor",),  # catalog.permissions.KEEPER_ROLES
    "report-section-codes": ("supervisor",),  # catalog.permissions.KEEPER_ROLES
    "label-layouts": ("supervisor",),  # labels.permissions.MANAGE_ROLES
    "locations": ("supervisor", "admin"),  # custody.permissions
    "referral-laboratories": ROLES,  # every staff role reads the register
    "external-systems": ("admin",),  # external_systems.permissions.KEEPER_ROLES
    # dataimport.kinds: the keepers of organizations and clinicians, and of the reference lists.
    "import-export": ("supervisor", "client_services"),
    "record-retention": ("admin",),
    # Every staff role reads the rules; retention.permissions keeps them.
    "retention-rules": ROLES,
    # billing.permissions.CHARGE_READERS: billing staff work the lines; the keepers set the rules.
    "charge-lines": ("billing", "supervisor"),
    "charge-rules": ("billing", "supervisor"),
    "scheduled-jobs": ("admin",),
    "outbound-messages": ("admin",),  # outbound.permissions.KEEPER_ROLES
    "export-targets": ("admin",),
    "announcements": ("admin",),
    "accounts-roles": (),  # deployment-owner access is separate from lab roles
}

# Items that also need an explicit capability (accounts.roles.CAPABILITIES): shown only to an
# account that holds it, directly or through a group.
CAPABILITY_ITEMS = {
    "access-review": REVIEW_ACCESS_CAPABILITY,
    "workload-limits": SUPERVISE_CYTOLOGY_CAPABILITY,
    "correlation": SUPERVISE_CYTOLOGY_CAPABILITY,
    "cytology-statistics": SUPERVISE_CYTOLOGY_CAPABILITY,
}


def visible_staff_items(user, roles=None, request=None, capabilities=None):
    """Keys of the staff menu items this account's current work capabilities show. `roles` and
    `capabilities` as accounts.roles.roles_and_capabilities reads them, which this reads when
    either is not given. `request` is accepted for callers that pass it."""
    if roles is None or capabilities is None:
        roles, capabilities = roles_and_capabilities(user)
    from cytology.permissions import can_confirm_screening

    visible = {key for key, allowed in STAFF_MENU_ROLES.items() if roles.intersection(allowed)}
    if "screening" not in visible and can_confirm_screening(user, capabilities):
        visible.add("screening")
    if roles.intersection(ROLES):
        if RESCREEN_CYTOLOGY_CAPABILITY in capabilities:
            visible.update(("rescreening", "my-workload"))
        if SUPERVISE_CYTOLOGY_CAPABILITY in capabilities:
            visible.add("rescreening")
        if {RECORD_RESULTS_CAPABILITY, REVIEW_RESULTS_CAPABILITY} & set(capabilities):
            visible.update(("clinical-work", "clinical-review"))
    for key, codename in CAPABILITY_ITEMS.items():
        if codename not in capabilities:
            visible.discard(key)
    if (
        user.is_authenticated
        and user.is_active
        and user.client_id is None
        and user.is_staff
        and user.is_superuser
    ):
        visible.add("accounts-roles")
    return visible


@register.simple_tag(takes_context=True)
def staff_nav_sections(context):
    """Return nonempty menu sections for this account's current work capabilities."""
    request = context["request"]
    visible = visible_staff_items(
        request.user, context.get("user_roles"), request, context.get("user_capabilities")
    )
    return [
        {"key": key, "label": label, "items": items}
        for key, label, keys in STAFF_SECTIONS
        if (items := [item for item in keys if item in visible])
    ]


# Pages reached from the user menu or the top bar (What's new): they render inside the user's
# shell and mark no item.
ACCOUNT_ROUTES = frozenset(
    {
        "whats-new",
        "account-sessions",
        "account-sign-ins",
        "account-single-sign-on",
        "assistants:connections",
        "assistants:authorize",
        "account-second-factor",
        "account-confirm-reveal",
        "account-new-password",
        "account_change_password",
        "account_set_password",
        "account_email",
        "account_logout",
        "mfa_index",
        "mfa_activate_totp",
        "mfa_deactivate_totp",
        "mfa_view_recovery_codes",
        "mfa_generate_recovery_codes",
    }
)

# Section tabs: one sidebar item whose content is two to six sibling lists (standard section 3,
# rule 2). Every list in a set marks the same sidebar item.
SECTION_TABS = {
    "worklist": TabSet(
        "Worklist",
        (
            Tab("Assigned cases", "signout:worklist"),
            # Whoever can amend a report can sign a clinical case (reports.clinical_queue).
            Tab("Clinical cases", "reports:clinical_to_sign", "can_amend"),
            Tab("Further work", "further_work:waiting", "can_order_further_work"),
            Tab("Awaiting addendum", "further_work:awaiting", "can_follow_further_work"),
            Tab("Corrected results", "reports:corrected_results", "can_amend"),
            Tab("Amendments", "reports:amendment_worklist", "can_amend"),
        ),
    ),
    "access-review": TabSet(
        "Access review",
        (
            Tab("Activity", "access_review:workspace"),
            Tab("Assistants", "access_review:assistants"),
            Tab("Signed findings", "access_review:findings"),
        ),
    ),
    "deficiencies": TabSet(
        "Requisition follow-up",
        (
            Tab("Open deficiencies", "requisitions:deficiencies"),
            Tab("Requisition holds", "requisitions:holds"),
            Tab("Oral requests", "requisitions:oral-requests"),
        ),
    ),
    "reference-data": TabSet(
        "Reference data lists",
        (
            Tab("Case types", "catalog:case-type-list"),
            Tab("Procedures", "catalog:procedure-list"),
            Tab("Fixatives", "catalog:fixative-list"),
            Tab("Priorities", "catalog:priority-list"),
            Tab("Sex values", "catalog:sex-value-list"),
            Tab("Stains", "catalog:stain-list"),
            Tab("Marker result choices", "catalog:marker-choice-list"),
            Tab("Marker panels", "catalog:marker-panel-list"),
            Tab("Gynecologic choices", "catalog:gynecology-choice-list"),
            Tab("Report templates", "catalog:report-template-list"),
        ),
    ),
    "clinical-tests": TabSet(
        "Clinical test lists",
        (
            Tab("Tests", "catalog:clinical-test-list"),
            Tab("Sections", "catalog:clinical-section-list"),
            Tab("Specimen types", "catalog:specimen-type-list"),
            Tab("Units", "catalog:unit-list"),
        ),
    ),
    "stain-runs": TabSet(
        "Stain run lists",
        (
            Tab("All runs", "stain_runs:runs"),
            Tab("Control not acceptable", "stain_runs:repeat"),
            Tab("Lots", "stain_runs:lots"),
        ),
    ),
    "staining": TabSet(
        "Staining and checking lists",
        (
            Tab("Queue", "histology:staining"),
            Tab("Further work to cut and stain", "further_work:queue"),
            Tab("Rejected slides", "histology:rejected"),
        ),
    ),
}

# Routes whose page belongs to another item depending on the record it shows. The route is
# declared under its usual item above; its view may name one of the alternatives listed here as
# "nav_item" in the template context (a contact page that belongs to another item, say).
# Any other value is ignored.
SHARED_ROUTES = {
    "cytology:gynecology": {"screening"},
    "cytology:gynecology-action": {"screening"},
    "cytology:rescreen": {"cases"},
    "cytology:rescreen-action": {"cases"},
    "labels:print": frozenset({"microtomy", "cases"}),
    "histology:slides": frozenset({"cases"}),
}

ITEMS = {item.key: item for item in STAFF_NAV + PORTAL_NAV}


def _route_items():
    mapping = {}
    for item in STAFF_NAV + PORTAL_NAV:
        for route in (item.url_name, *item.routes):
            if route in mapping:
                raise ImproperlyConfigured(
                    f"Route {route!r} marks both {mapping[route]!r} and {item.key!r}."
                )
            mapping[route] = item.key
    if len(ITEMS) != len(STAFF_NAV) + len(PORTAL_NAV):
        raise ImproperlyConfigured("Navigation item keys must be unique.")
    return mapping


ROUTE_ITEMS = _route_items()


def current_item_key(request, chosen=None):
    """The key of the item the request's page marks, or None (account, error, unmapped).

    `chosen` is the view's "nav_item" context value; it counts only for a declared shared route.
    """
    match = getattr(request, "resolver_match", None)
    if not match:
        return None
    if chosen in SHARED_ROUTES.get(match.view_name, ()):
        return chosen
    return ROUTE_ITEMS.get(match.view_name)


def _url(url_name):
    try:
        return reverse(url_name)
    except NoReverseMatch:  # not mounted: the item renders as "Planned"
        return ""


def _item_context(context, key, portal):
    item = ITEMS[key]
    request = context.get("request")
    return {
        "url": _url(item.url_name),
        "label": item.label,
        "icon": item.icon,
        "current": request is not None
        and current_item_key(request, context.get("nav_item")) == key,
        "portal": portal,
    }


@register.inclusion_tag("includes/nav_link.html", takes_context=True)
def nav_item(context, key):
    """One staff sidebar item, marked current when the page belongs to it."""
    return _item_context(context, key, portal=False)


@register.inclusion_tag("includes/nav_link.html", takes_context=True)
def portal_nav_item(context, key):
    """One client-portal top-bar item, marked current when the page belongs to it."""
    return _item_context(context, key, portal=True)


@register.inclusion_tag("includes/section_tabs.html", takes_context=True)
def section_tabs(context, name):
    """A declared tab set rendered through includes/section_tabs.html."""
    tab_set = SECTION_TABS[name]
    match = getattr(context.get("request"), "resolver_match", None)
    view_name = match.view_name if match else None
    tabs = []
    for tab in tab_set.tabs:
        if tab.visible_if and not context.get(tab.visible_if):
            continue
        url = _url(tab.url_name)
        if url:
            tabs.append({"label": tab.label, "url": url, "current": tab.url_name == view_name})
    return {"label": tab_set.label, "tabs": tabs}
