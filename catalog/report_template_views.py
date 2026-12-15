"""Staff previews of the laboratory's saved report template definitions."""

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from accounts.roles import require_staff
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response, presented_page, return_list_params

from . import report_templates
from .forms import StatusFilter
from .models import ReportTemplate, ReportTemplateRevision

LIST = "catalog:report-template-list"
DETAIL = "catalog:report-template-detail"
HISTORY = "catalog:report-template-history"


@login_required
@require_safe
@transaction.non_atomic_requests
def template_list(request):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        return list_response(
            request,
            queryset=report_templates.template_summaries(),
            columns={"name": "name", "code": "code", "status": "is_active", "version": "revision"},
            default_sort="name",
            form_class=StatusFilter,
            search_fields=("name", "code"),
            template="catalog/report_template_list.html",
            title="Reference data",
            inline=("active",),
            placeholder="Name or code",
            extra={"grid": "catalog.report_templates", **menu_reading(request, reader)},
        )


def _record_links(request, pk):
    params = return_list_params(request, StatusFilter)
    carry = {"list": urlencode(params)} if params else {}
    return {
        "list_url": reverse(LIST, query=params),
        "detail_url": reverse(DETAIL, args=[pk], query=carry),
        "history_url": reverse(HISTORY, args=[pk], query=carry),
        "list_state": carry.get("list"),
    }


def _preview(request, pk, sequence=None):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        template = get_object_or_404(report_templates.template_summaries(), pk=pk)
        if sequence is None:
            revision = report_templates.current_template(template)
            if revision is None:
                raise Http404
        else:
            revision = get_object_or_404(
                ReportTemplateRevision.objects.select_related("created_by"),
                template_id=pk,
                sequence=sequence,
            )
        definition = report_templates.frozen_template(revision)
        version_label = f"Version {revision.sequence}"
        context = {
            "page_title": (
                definition.name if sequence is None else f"{definition.name}, version {sequence}"
            ),
            "template_record": template,
            "definition": definition,
            "revision": revision,
            "version_label": version_label,
            "is_version": sequence is not None,
            "is_current": revision.sequence == template.revision,
            **_record_links(request, pk),
            **menu_reading(request, reader),
        }
    return render(request, "catalog/report_template_detail.html", context)


@login_required
@require_safe
@transaction.non_atomic_requests
def template_detail(request, pk):
    return _preview(request, pk)


@login_required
@require_safe
@transaction.non_atomic_requests
def template_history(request, pk):
    with one_reading():
        reader = reading_account(request)
        require_staff(reader)
        template = get_object_or_404(ReportTemplate, pk=pk)
        page = Paginator(report_templates.template_history(template), 25).get_page(
            request.GET.get("page")
        )
        context = {
            "page_title": "Version history",
            "template_record": template,
            "versions": presented_page(page, list),
            **_record_links(request, pk),
            **menu_reading(request, reader),
        }
    return render(request, "catalog/report_template_history.html", context)


@login_required
@require_safe
@transaction.non_atomic_requests
def template_version(request, pk, sequence):
    return _preview(request, pk, sequence)
