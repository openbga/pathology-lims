"""A cancelled case (cases.corrections.cancel_case) against what sign-out added: the diagnosis
services refuse it, saying it was cancelled; a diagnosis form posted after the cancellation saves
nothing and gives back what was typed (as a case past review does), while the review page, the
editor and the preview answer as missing (a cancelled case's work pages, cases.actions); and the
Pathologist's dashboard figures and the lists they open no longer count it. Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils import timezone

from cases.models import Case
from cases.services import CANCELLED
from cases.tests.issued import cancel_case
from core import dashboards
from core.models import Lab
from signout.diagnosis_views import KEPT
from signout.models import Diagnosis, DiagnosisRevision
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic case and staff fixtures
from signout.tests.conftest import gross_all
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its part ids
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, refused, remove

pytestmark = pytest.mark.django_db

REASON = "Synthetic request withdrawn by the clinic."


def cancel(actor, case):
    case.refresh_from_db()
    cancel_case(actor=actor, case_id=case.pk, reason=REASON)


def posted(ids, revision, text):
    return {
        "revision": revision,
        "parts": ids,
        "text": text,
        "microscopic": "Zzseen.",
        "comment": "",
    }


# --- The diagnosis services ---------------------------------------------------------------------


def test_a_cancelled_case_takes_no_new_draft(accessioner, pathologist, mine, ids):
    cancel(accessioner, mine)
    refused(CANCELLED, lambda: draft(pathologist, mine, ids))
    assert not Diagnosis.objects.exists() and not DiagnosisRevision.objects.exists()


def test_a_cancelled_cases_draft_is_kept_and_neither_changed_nor_removed(
    accessioner, pathologist, mine, ids
):
    made = draft(pathologist, mine, ids, "Original.")
    cancel(accessioner, mine)
    refused(CANCELLED, lambda: change(pathologist, made, ids, "Late."))
    refused(CANCELLED, lambda: remove(pathologist, made))
    kept = Diagnosis.objects.get()
    assert (kept.text, kept.revision, kept.removed_at) == ("Original.", 1, None)
    assert DiagnosisRevision.objects.count() == 1


# --- The diagnosis pages ------------------------------------------------------------------------


@pytest.mark.parametrize("editing", [False, True], ids=["add", "change"])
def test_a_diagnosis_posted_after_the_cancellation_keeps_the_typing_with_nothing_to_save(
    client, accessioner, pathologist, mine, ids, editing
):
    made = draft(pathologist, mine, ids[:1], "Original.") if editing else None
    route, args, revision, parts = (
        ("signout:diagnosis-edit", [mine.pk, made.pk], 1, ids[:1])
        if editing
        else ("signout:diagnosis-new", [mine.pk], 0, ids[1:])
    )
    client.force_login(pathologist)
    url = reverse(route, args=args)
    opened = client.get(url)
    assert opened.status_code == 200
    claim = opened.context["form"]["patient_context"].value()
    cancel(accessioner, mine)
    response = client.post(
        url, {**posted(parts, revision, "Zzlate typing."), "patient_context": claim}
    )
    body = response.content.decode()
    assert response.status_code == 200
    assert "Zzlate typing." in body and "Zzseen." in body
    assert "Save the diagnosis</button>" not in body
    assert response.context["form"].non_field_errors() == [f"{CANCELLED} {KEPT}"]
    assert "Every part of this case is covered" not in body
    # Back to the case's own page: a cancelled case has no review page.
    assert response.context["cancel_url"] == reverse("cases:detail", args=[mine.pk])
    assert response.context["page_title"].startswith("Change" if editing else "Add")
    assert Diagnosis.objects.count() == (1 if editing else 0)
    assert DiagnosisRevision.objects.count() == (1 if editing else 0)


def test_a_form_posted_on_a_cancelled_case_by_someone_never_its_pathologist_is_refused(
    client, accessioner, pathologist_two, mine, ids
):
    cancel(accessioner, mine)
    client.force_login(pathologist_two)
    url = reverse("signout:diagnosis-new", args=[mine.pk])
    response = post_diagnosis(client, url, posted(ids, 0, "Zzstranger typing."))
    assert response.status_code == 403
    assert b"Zzstranger typing." not in response.content


def test_a_cancelled_cases_work_pages_answer_as_missing(
    client, accessioner, pathologist, mine, ids
):
    made = draft(pathologist, mine, ids[:1], "Original.")
    cancel(accessioner, mine)
    client.force_login(pathologist)
    for route, args in (
        ("signout:case", [mine.pk]),
        ("signout:diagnosis-new", [mine.pk]),
        ("signout:diagnosis-edit", [mine.pk, made.pk]),
        ("signout:diagnosis-remove", [mine.pk, made.pk]),
        ("signout:preview", [mine.pk]),
    ):
        assert client.get(reverse(route, args=args)).status_code == 404, route
    # The case's own page keeps it, with no link to work on it.
    page = client.get(reverse("cases:detail", args=[mine.pk]))
    assert page.status_code == 200 and "This case was cancelled" in page.content.decode()
    assert reverse("signout:case", args=[mine.pk]).encode() not in page.content


# --- The Pathologist's dashboard figures and the lists they open --------------------------------


def figure_and_list(client, reader, key):
    """(the figure's count for `reader`, the case numbers on the list it opens)."""
    Lab.objects.get_or_create(pk=1, defaults={"name": "Example Laboratory"})
    figure = next(figure for figure in dashboards.figures() if figure.key == key)
    reading = dashboards.Reading(
        reader=reader,
        roles=frozenset({"pathologist"}),
        now=timezone.now(),
        lab=Lab.objects.get(pk=1),
    )
    count = dashboards.measure(figure, reading)["count"]
    client.force_login(reader)
    listed = client.get(reverse(figure.url), figure.params)
    assert listed.status_code == 200
    return count, listed.content.decode()


@pytest.mark.parametrize(
    "key", ["my_ready_for_review", "my_in_histology", "unassigned_ready_for_review"]
)
def test_no_review_figure_or_its_list_counts_a_cancelled_case(
    client, accessioner, assistant, supervisor, pathologist, case, key
):
    if key != "my_in_histology":
        gross_all(assistant, case)  # ready for review
    if key != "unassigned_ready_for_review":
        assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    number = Case.objects.get(pk=case.pk).number
    count, listed = figure_and_list(client, pathologist, key)
    assert count == 1 and number in listed
    cancel(accessioner, case)
    count, listed = figure_and_list(client, pathologist, key)
    assert count == 0 and number not in listed
