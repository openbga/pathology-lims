from django.urls import path, re_path

from . import (
    addendum_views,
    amendment_queues,
    amendment_views,
    call_queue,
    call_views,
    clinical_queue,
    contact_views,
    delivery_queue,
    delivery_views,
    section_code_views,
    unopened_queue,
    views,
)

app_name = "reports"

# A version is addressed by its number only (reports.models.NUMBER_PATTERN).
VERSION = r"(?P<number>[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-R[1-9][0-9]*)"
DESTINATION = rf"{VERSION}/delivery/(?P<destination_id>[0-9]+)"

CONTACT = rf"{VERSION}/contacts"
ENTRY = rf"{CONTACT}/(?P<entry_id>[0-9]+)"

urlpatterns = [
    path("amended/", amendment_queues.amended_reports, name="amended_reports"),
    path("amendments/", amendment_queues.amendment_worklist, name="amendment_worklist"),
    path("clinical-to-sign/", clinical_queue.clinical_to_sign, name="clinical_to_sign"),
    path(
        "corrected-results/", amendment_queues.corrected_result_worklist, name="corrected_results"
    ),
    re_path(rf"^{CONTACT}/$", contact_views.amendment_contacts, name="amendment_contacts"),
    re_path(
        rf"^{CONTACT}/record/$",
        contact_views.contact_action,
        {"action": "record"},
        name="contact_record",
    ),
    re_path(
        rf"^{ENTRY}/correct/$",
        contact_views.contact_action,
        {"action": "correct"},
        name="contact_correct",
    ),
    re_path(
        rf"^{ENTRY}/void/$", contact_views.contact_action, {"action": "void"}, name="contact_void"
    ),
    path("outstanding-findings/", call_queue.outstanding_findings, name="outstanding_findings"),
    path("section-codes/", section_code_views.section_codes, name="section_codes"),
    path("section-codes/edit/", section_code_views.section_codes_edit, name="section_codes_edit"),
    path("undelivered/", delivery_queue.undelivered, name="undelivered"),
    path("unopened/", unopened_queue.unopened, name="unopened"),
    path("cases/<int:pk>/call-log/", call_views.call_log, name="call_log"),
    path(
        "cases/<int:pk>/call-log/findings/raise/",
        call_views.call_action,
        {"action": "raise"},
        name="finding_raise",
    ),
    path(
        "cases/<int:pk>/call-log/findings/flag-result/",
        call_views.call_action,
        {"action": "flag"},
        name="finding_flag_result",
    ),
    path(
        "cases/<int:pk>/call-log/findings/<int:entry_id>/retract/",
        call_views.call_action,
        {"action": "retract"},
        name="finding_retract",
    ),
    path(
        "cases/<int:pk>/call-log/record/",
        call_views.call_action,
        {"action": "record"},
        name="call_record",
    ),
    path(
        "cases/<int:pk>/call-log/<int:entry_id>/correct/",
        call_views.call_action,
        {"action": "correct"},
        name="call_correct",
    ),
    path(
        "cases/<int:pk>/call-log/<int:entry_id>/void/",
        call_views.call_action,
        {"action": "void"},
        name="call_void",
    ),
    path("cases/<int:pk>/sign/", views.sign, name="sign"),
    path("cases/<int:pk>/gynecology-sign/", views.gynecology_sign, name="gynecology-sign"),
    path("cases/<int:pk>/copies/", delivery_views.copies, name="copies"),
    path("cases/<int:pk>/copies/add/", delivery_views.copy_add, name="copy_add"),
    path(
        "cases/<int:pk>/copies/<int:recipient_id>/withdraw/",
        delivery_views.copy_withdraw,
        name="copy_withdraw",
    ),
    re_path(rf"^{VERSION}/$", views.version, name="version"),
    re_path(rf"^{VERSION}/addendum/$", addendum_views.add_addendum, name="add_addendum"),
    re_path(rf"^{VERSION}/amend/$", amendment_views.amend, name="amend"),
    re_path(rf"^{VERSION}/pdf/$", views.download, name="download"),
    re_path(rf"^{VERSION}/data/$", views.download_data, name="download_data"),
    re_path(rf"^{VERSION}/delivery/$", delivery_views.delivery, name="delivery"),
    re_path(rf"^{DESTINATION}/record/$", delivery_views.delivery_record, name="delivery_record"),
    re_path(rf"^{DESTINATION}/void/$", delivery_views.delivery_void, name="delivery_void"),
]
