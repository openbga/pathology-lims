"""Open the marker editor and excluded history from an exact further-work order."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403
from signout import markers
from signout.tests.test_marker_completions import complete
from signout.tests.test_marker_results import claim

from .. import services
from ..models import EventKind, Kind
from .test_domain import placement
from .test_domain_followup import change
from .test_domain_followup import issued as issued
from .test_domain_followup import synthetic_pdf as synthetic_pdf
from .test_panels import new_marker, requested
from .test_panels import panel as panel

pytestmark = pytest.mark.django_db

RESULT = "Synthetic first completion observation."
NEXT = "Synthetic second completion observation."
WHY = "Synthetic reason to withdraw this completion."
HISTORY = 'id="excluded-marker-results-heading"'
MARKER_LINK = ">Enter marker result</a>"
ADDENDUM_LINK = ">Add addendum</a>"


def _order(issued, signer, supervisor):
    case, slide, target = issued
    revision = new_marker(supervisor, "TESTISH", Kind.ISH)
    return services.place(
        **placement(
            case,
            slide,
            signer,
            kind=Kind.ISH,
            revision_id=revision.pk,
            target_id=target.pk,
        )
    )


def _detail(order):
    return reverse("further_work:detail", args=[order.case_id, order.pk])


def _editor(order, completion):
    return reverse("signout:marker-completion", args=[order.case_id, completion.pk])


def _addendum(target, completion):
    return reverse(
        "reports:add_addendum", args=[target.number], query={"completion": completion.pk}
    )


@pytest.mark.parametrize("grouped", [False, True], ids=["individual", "panel"])
def test_link_opens_exact_unissued_completion_for_the_current_target(
    client, issued, signer, viewer_signer, supervisor, histotechnologist, panel, grouped
):
    case, slide, target = issued
    if grouped:
        order, sibling = services.place_panel(
            **requested(case, slide, signer, panel, target_id=target.pk)
        )
    else:
        order = _order(issued, signer, supervisor)
    completion = complete(histotechnologist, order)
    later = amendment(viewer_signer, case, target)
    destination = _addendum(later, completion)
    marker_url = _editor(order, completion)
    draft = markers.save_result(**claim(signer, case, completion=completion), narrative=RESULT)

    client.force_login(signer)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(_detail(order))
    body = response.content.decode()
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert f'href="{marker_url}">Enter marker result<' in body
    assert f'href="{destination}">Add addendum<' in body
    assert RESULT not in body and HISTORY not in body
    assert draft.narrative not in str(response.context)
    report_queries = [q["sql"] for q in queries if '"reports_reportversion"' in q["sql"]]
    assert all('"content"' not in sql for sql in report_queries)
    assert sum('"reports_reportversion"."replaces_id"' in sql for sql in report_queries) == 1
    (access,) = AccessRecord.objects.filter(request_ref=response["X-Request-ID"])
    assert access.kind == AccessKind.HISTORY and access.object_type == "cases.case"
    assert access.object_id == str(case.pk) and access.patient_at_read_id == case.patient_id
    editor = client.get(marker_url)
    assert editor.status_code == 200 and editor.context["cancel_url"] == destination
    assert editor.context["editor"].row.completion_id == completion.pk
    if grouped:
        sibling_body = client.get(_detail(sibling)).content.decode()
        assert marker_url not in sibling_body and RESULT not in sibling_body


def test_withdrawn_history_is_excluded_and_new_completions_get_their_own_link(
    client, issued, signer, supervisor, histotechnologist
):
    case, _, target = issued
    order = _order(issued, signer, supervisor)
    first = complete(histotechnologist, order)
    result = markers.save_result(**claim(signer, case, completion=first), narrative=RESULT)
    change(signer, order, "invalidate", reason=WHY)

    client.force_login(signer)
    detail = _detail(order)
    previous = client.get(detail).content.decode()
    assert all(value in previous for value in (RESULT, result.output, WHY, HISTORY))
    assert "Marker history" in previous
    assert MARKER_LINK not in previous and ADDENDUM_LINK not in previous
    assert client.get(_editor(order, first)).status_code == 404

    second = complete(histotechnologist, order)
    markers.save_result(**claim(signer, case, completion=second), narrative=NEXT)
    body = client.get(detail).content.decode()
    assert RESULT in body and NEXT not in body
    assert _editor(order, second) in body and _editor(order, first) not in body
    assert _addendum(target, second) in body and _addendum(target, first) not in body
    addendum(signer, case, target, completion_id=second.pk, results="Example supplement.")
    body = client.get(detail).content.decode()
    assert all(value not in body for value in (RESULT, NEXT, HISTORY))
    assert "Reported" in body and MARKER_LINK not in body
    assert ADDENDUM_LINK not in body
    assert client.get(_editor(order, second)).status_code == 404


def test_revoked_signer_cannot_read_excluded_history_or_an_active_draft(
    client, issued, signer, supervisor, histotechnologist
):
    case, _, _ = issued
    order = _order(issued, signer, supervisor)
    first = complete(histotechnologist, order)
    markers.save_result(**claim(signer, case, completion=first), narrative=RESULT)
    change(signer, order, "invalidate", reason=WHY)
    second = complete(histotechnologist, order)
    markers.save_result(**claim(signer, case, completion=second), narrative=NEXT)
    client.force_login(signer)
    assert MARKER_LINK in client.get(_detail(order)).content.decode()

    signer.user_permissions.clear()
    with CaptureQueriesContext(connection) as queries:
        response = client.get(_detail(order))
    assert response.status_code == 200
    body = response.content.decode()
    assert all(value not in body for value in (RESULT, NEXT, HISTORY))
    assert MARKER_LINK not in body and ADDENDUM_LINK not in body
    assert client.get(_editor(order, second)).status_code == 404
    assert all("signout_markerresultrevision" not in query["sql"] for query in queries)


def test_cancelled_marker_and_completed_non_marker_orders_offer_the_expected_actions(
    client, issued, signer, supervisor, histotechnologist
):
    case, slide, target = issued
    client.force_login(signer)
    marker = _order(issued, signer, supervisor)
    change(signer, marker, "cancel", reason="Example order cancelled.")
    regular = services.place(
        **placement(case, slide, signer, kind=Kind.UNSTAINED, target_id=target.pk, revision_id=None)
    )
    change(histotechnologist, regular, "produce")
    completion = regular.events.get(kind=EventKind.COMPLETED)
    for order in (marker, regular):
        response = client.get(_detail(order))
        assert response.status_code == 200
        body = response.content.decode()
        assert MARKER_LINK not in body and HISTORY not in body
        if order == regular:
            assert _addendum(target, completion) in body and ADDENDUM_LINK in body
            assert client.get(_editor(order, completion)).status_code == 404
        else:
            assert ADDENDUM_LINK not in body
