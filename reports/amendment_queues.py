"""Independent worklists for corrected results, unsigned corrections and human notice.

The draft row belongs to its opener. The contact row belongs to an issued
amendment and stays available after replacement. Neither opens a document.
The row of a corrected clinical result belongs to every pathologist who can
amend its report, whoever drafts the amendment. The database compares the
report with the results, and the list shows neither.
"""

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import BooleanField, F, Func, OuterRef, Subquery
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.roles import PATIENT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY, has_capability
from cases.days import laboratory_zone
from cases.selectors import readable_cases
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from signout.permissions import can_take

from . import clinical_fields, referrals
from .amendments import can_amend
from .contact_selectors import amended_versions
from .delivery_queue import PRIORITY, QUEUE_FILTERS, DeliveryFilter
from .models import AmendmentDraft, AmendmentRevision, ReportVersion
from .services import can_add_addendum

DRAFT_PRIORITY = "target__" + PRIORITY
CLIENT_NOT_TOLD = {"contact": "missing"}


def _open_drafts(reader):
    if not can_amend(reader):
        raise PermissionDenied
    latest = AmendmentRevision.objects.filter(draft_id=OuterRef("pk")).order_by("-revision")
    return AmendmentDraft.objects.filter(
        opened_by=reader,
        target__report__case_id__in=readable_cases(reader),
        target__replaced_by__isnull=True,
    ).alias(
        has_identity=Subquery(latest.values("has_identity")[:1]),
        referral_selected=Subquery(latest.values("referral_source_id")[:1]),
        findings_selected=Func(
            Subquery(latest.values("pk")[:1]),
            function="reports_amendment_has_gynecology_findings",
            output_field=BooleanField(),
        ),
    )


def has_saved_send_out_correction(reader, version_id):
    """A current correction on this exact version requires the opener's patient grant."""
    return (
        _open_drafts(reader).filter(target_id=version_id, referral_selected__isnull=False).exists()
    )


def has_saved_gynecology_correction(reader, version_id):
    """Only an opener's latest revision can require supervision on this version."""
    return _open_drafts(reader).filter(target_id=version_id, findings_selected=True).exists()


def my_amendments(reader):
    """This reader's open drafts on signed cases, irrespective of R1 assignment."""
    drafts = _open_drafts(reader)
    # Check the latest revision's access gates without retrieving its proposed values.
    if not has_capability(reader, SUPERVISE_CYTOLOGY_CAPABILITY):
        drafts = drafts.filter(findings_selected=False)
    if has_capability(reader, PATIENT_CAPABILITY):
        return drafts
    drafts = drafts.filter(has_identity=False, referral_selected__isnull=True)
    targets = ReportVersion.objects.filter(pk__in=drafts.order_by().values("target_id"))
    return drafts.exclude(target_id__in=referrals.requiring_review(targets))


def corrected_results(reader):
    """The latest original or amended report of each signed clinical case the reader can amend that
    still gives a result since corrected and reviewed, one row for each case."""
    if not can_amend(reader):
        raise PermissionDenied
    return clinical_fields.awaiting_amendment(
        ReportVersion.objects.filter(report__case_id__in=readable_cases(reader))
    )


class ContactFilter(DeliveryFilter):
    contact = forms.ChoiceField(
        label="Client notice",
        required=False,
        choices=(("", "Any status"), ("missing", "Client not told"), ("recorded", "Client told")),
    )


def _drafts(rows, cleaned):
    return rows.filter(ahead_of_default(DRAFT_PRIORITY)) if cleaned.get("ahead") else rows


def _issues(rows, cleaned):
    if cleaned.get("contact"):
        rows = rows.filter(client_told=cleaned["contact"] == "recorded")
    return rows.filter(ahead_of_default(PRIORITY)) if cleaned.get("ahead") else rows


DRAFT_FILTERS = {
    "form_class": DeliveryFilter,
    "search_fields": ("target__number",),
    "refine": _drafts,
}
ISSUE_FILTERS = {"form_class": ContactFilter, "search_fields": ("number",), "refine": _issues}


@transaction.non_atomic_requests
@login_required
@require_GET
def corrected_result_worklist(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = corrected_results(reader).values(
            "number",
            "waiting",
            "since",
            priority_name=F("report__case__priority__name"),
            demonstration=F("report__case__is_demonstration"),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "since": "since",
                "priority": "report__case__priority__position",
            },
            default_sort="since",
            template="reports/corrected_results.html",
            title="Worklist",
            placeholder="Report version number",
            inline=("ahead",),
            extra={
                **menu_reading(request, reader),
                "can_order_further_work": can_take(reader),
                "can_follow_further_work": can_add_addendum(reader),
                "can_amend": True,  # corrected_results already required this role and capability
            },
            present=list,
            **QUEUE_FILTERS,
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def amendment_worklist(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = my_amendments(reader).values(
            "opened_at",
            number=F("target__number"),
            priority_name=F("target__report__case__priority__name"),
            demonstration=F("target__report__case__is_demonstration"),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "target__number",
                "opened": "opened_at",
                "priority": "target__report__case__priority__position",
            },
            default_sort="opened",
            template="reports/amendment_worklist.html",
            title="Worklist",
            placeholder="Report version number",
            inline=("ahead",),
            extra={
                **menu_reading(request, reader),
                "can_order_further_work": can_take(reader),
                "can_follow_further_work": can_add_addendum(reader),
                "can_amend": True,  # my_amendments already required this role and capability
            },
            present=list,
            **DRAFT_FILTERS,
        )


@transaction.non_atomic_requests
@login_required
@require_GET
def amended_reports(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = amended_versions(reader).values(
            "number",
            "signed_at",
            "client_told",
            replaces_number=F("replaces__number"),
            replacement_number=F("replaced_by__number"),
            priority_name=F("report__case__priority__name"),
            demonstration=F("report__case__is_demonstration"),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "signed": "signed_at",
                "priority": "report__case__priority__position",
            },
            default_sort="signed",
            template="reports/amended_reports.html",
            title="Amended reports",
            placeholder="Report version number",
            inline=("contact", "ahead"),
            extra=menu_reading(request, reader),
            present=list,
            **ISSUE_FILTERS,
        )
