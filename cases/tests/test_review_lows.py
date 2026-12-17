"""The batch's low findings (review CC-18 to CC-22), the independent review's checks adopted:
the four editing routes open in the shared form dialog, both move histories mark demonstration
patients, an open precedence stage agrees on the Open list and the supervisor's work in progress,
the architecture guide names the registry's keyword, and the rejected-slides figure describes
cancellation as it is. Synthetic data only."""

import inspect
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db.models import Q
from django.urls import resolve, reverse
from django.utils import timezone

from cases import status
from cases.models import Case
from core.dashboards import Reading, figures, measure
from core.form_surfaces import surface_for_request
from histology.tests.conftest import *  # noqa: F403 - synthetic accession and histology fixtures


def figure_by_key(key):
    return next(figure for figure in figures() if figure.key == key)


@pytest.mark.parametrize("route", ("correct", "correct-part", "cancel", "move"))
def test_edit_route_uses_shared_form_dialog(route):
    """Review CC-18; Move to another patient is the documented exception, a page with reveals in it
    (review CC-25, core.form_surfaces)."""
    path = reverse("cases:" + route, args=[1, 2] if route == "correct-part" else [1])
    request = SimpleNamespace(resolver_match=resolve(path))
    assert (surface_for_request(request) is not None) == (route != "move")


@pytest.mark.django_db
def test_open_precedence_stage_agrees_on_detail_open_list_and_supervisor_dashboard(
    client, monkeypatch, supervisor, case
):
    monkeypatch.setattr(status, "STAGES", list(status.STAGES))
    monkeypatch.setattr(status, "PRECEDING", list(status.PRECEDING))
    code = "review_open_stage"
    status.register_stage(code, "Review open stage", Q(pk=case.pk), first=True, closed=False)
    assert status.status_of(supervisor, case) == code
    assert not Case.objects.filter(status.closed(), pk=case.pk).exists()
    client.force_login(supervisor)

    def listed(**params):
        page = client.get(reverse("cases:list"), params)
        return [row["case_number"] for row in page.context["page_obj"]]

    assert listed(status=code) == [case.number]
    reading = Reading(reader=supervisor, roles=frozenset({"supervisor"}), now=timezone.now())
    measured = measure(figure_by_key("work_by_stage"), reading)
    stage_counts = {row["code"]: row["count"] for row in measured["rows"]}
    assert (listed(status=status.OPEN), stage_counts.get(code), measured["count"]) == (
        [case.number],
        1,
        1,
    )
    # Cancelled, the shipped precedence stage, is closed: never open.
    assert status.CANCELLED not in status.open_codes()


def test_rejection_rate_definition_describes_cancellation_as_available():
    definition = figure_by_key("slides_rejected").definition.lower()
    assert "cancelled" in definition
    assert "once cases can be cancelled" not in definition


def test_documented_stage_closure_keyword_is_accepted_by_the_registry():
    project = Path(status.__file__).resolve().parents[1]
    architecture = (project / "docs" / "architecture.md").read_text()
    documented = re.findall(r"registered with `(\w+)=True`", architecture)
    assert documented
    for keyword in documented:
        inspect.signature(status.register_stage).bind(
            "review_closed_stage", "Review closed stage", Q(pk=1), **{keyword: True}
        )


@pytest.mark.django_db
def test_demo_move_marks_each_patient_number_in_both_histories(
    client, supervisor, accessioner, accession_args, female
):
    from datetime import date

    from django.db import transaction

    from cases.services import accession_case
    from cases.tests.test_correction_services import move
    from patients.models import Patient
    from patients.services import _record_patient

    def demonstration_patient(family):
        with transaction.atomic():
            pk = _record_patient(
                actor=supervisor,
                identifiers=(),
                confirm_duplicates=False,
                confirmation="",
                reason="",
                demonstration=True,
                sex=female,
                family_name=family,
                birth_date=date(1970, 3, 15),
            )
        return Patient.objects.get(pk=pk)

    old, new = demonstration_patient("Zzdemoold"), demonstration_patient("Zzdemonew")
    case = Case.objects.get(
        pk=accession_case(actor=accessioner, demonstration=True, **accession_args(patient=old)).pk
    )
    move(supervisor, case, old, new)
    client.force_login(supervisor)
    for patient in (old, new):
        text = client.get(reverse("patients:detail", args=[patient.pk])).content.decode()
        assert f"from {old.number} (demonstration) to {new.number} (demonstration)" in text
