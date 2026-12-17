"""What a correction form shows of the records it refers to is part of its evidence (review CC-23):
each list a form draws has its choice renamed, retired or restored while the form is open. A
choice that reads differently is refused like any other change: the page is drawn again with the
choice as it reads now, listed, and what was typed kept. A choice that still reads as it did saves.
Forms are posted with the controls of the rendered HTML. Synthetic data only."""

# ruff: noqa: F811 - pytest resolves the imported fixtures by name.

from datetime import date

import pytest
from django.urls import reverse

from accounts.models import User
from cases import corrections
from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests.test_correction_pages import other  # noqa: F401 - a fixture
from cases.tests.test_rendered_forms_across_staff_actions import compare, controls
from catalog.models import Fixative, Priority, Procedure, SexValue
from clients.models import Client, ClientSite, Clinician
from patients.models import Patient
from patients.services import create_patient

pytestmark = pytest.mark.django_db
REASON = "The synthetic requisition was checked again."
HISTORY = "Synthetic history typed after checking the requisition."
RELABELLED = corrections.RELABELLED.split(":")[0].encode()


@pytest.fixture
def referred(accessioner, accession_args, clinic_site, clinician, make_user):
    """A case naming a site and an ordering clinician (both of its organization), received by
    an accessioner other than the one correcting it."""
    receiver = make_user("synthetic-receiver", "client_services")
    args = accession_args(
        site=clinic_site.pk, ordering_clinician=clinician.pk, received_by=receiver.pk
    )
    return Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)


def set_(record, **values):
    type(record).objects.filter(pk=record.pk).update(**values)


def outcome(client, url, data, field, expected):
    """Post the form; "saved": one correction; "refused": nothing saved, the choice listed as it
    reads now with the typing kept, and the page drawn again saves."""
    before = CaseCorrection.objects.count()
    response = client.post(url, data)
    if expected == "saved":
        assert response.status_code == 302, response.context and response.context["form"].errors
        assert CaseCorrection.objects.count() == before + 1
        return
    assert response.status_code == 200 and RELABELLED in response.content
    assert CaseCorrection.objects.count() == before
    listed = [item["label"] for item in response.context["relabelled"]]
    assert response.context["form"].fields[field].label in listed
    retry = controls(response)
    typed = {name: data[name] for name in ("clinical_history", "containers") if name in data}
    assert all(retry[name] == value for name, value in typed.items())
    assert client.post(url, retry).status_code == 302
    assert CaseCorrection.objects.count() == before + 1


# --- The case's details: site, ordering clinician, priority, receiver --------------------------


def case_change(case, stat, field, change):
    """(what changes before the form is drawn, what changes while it is open)."""
    record = {
        "site": ClientSite.objects.get(pk=case.site_id),
        "ordering_clinician": Clinician.objects.get(pk=case.ordering_clinician_id),
        "priority": Priority.objects.get(pk=case.priority_id),
        "received_by": User.objects.get(pk=case.received_by_id),
    }[field]
    renamed = {
        "site": {"name": "Synthetic renamed office"},
        "ordering_clinician": {"family_name": "Synthrenamed"},
        "priority": {"name": "Synthetic renamed priority"},
        "received_by": {"first_name": "Synthrenamed"},
    }[field]
    if change == "renamed":
        return None, lambda: set_(record, **renamed)
    if change == "organization renamed":
        return None, lambda: Client.objects.filter(pk=case.client_id).update(
            name="Synthetic renamed organization"
        )
    if change == "retired":
        retire = {"is_active": False, **({"is_default": False} if field == "priority" else {})}
        return None, lambda: set_(record, **retire)
    if change == "restored":
        retire = {"is_active": False, **({"is_default": False} if field == "priority" else {})}
        return lambda: set_(record, **retire), lambda: set_(record, is_active=True)
    if change == "another retired":
        return None, lambda: set_(stat, is_active=False)
    assert change == "another restored"
    return lambda: set_(stat, is_active=False), lambda: set_(stat, is_active=True)


@pytest.mark.parametrize(
    ("field", "change", "expected"),
    [
        ("site", "renamed", "refused"),
        ("site", "organization renamed", "refused"),
        ("site", "retired", "saved"),
        ("site", "restored", "saved"),
        ("ordering_clinician", "renamed", "refused"),
        ("ordering_clinician", "retired", "saved"),
        ("ordering_clinician", "restored", "saved"),
        ("priority", "renamed", "refused"),
        ("priority", "retired", "saved"),
        ("priority", "restored", "saved"),
        ("priority", "another retired", "refused"),
        ("priority", "another restored", "refused"),
        ("received_by", "renamed", "refused"),
        ("received_by", "retired", "saved"),
        ("received_by", "restored", "saved"),
    ],
)
def test_each_choice_of_the_case_form(client, referred, accessioner, stat, field, change, expected):
    before, during = case_change(referred, stat, field, change)
    if before:
        before()
    client.force_login(accessioner)
    url = reverse("cases:correct", args=[referred.pk])
    data = {**controls(client.get(url)), "reason": REASON, "clinical_history": HISTORY}
    during()
    outcome(client, url, data, field, expected)
    referred.refresh_from_db()
    assert referred.clinical_history == HISTORY


# --- A part's details: procedure, fixative ------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "change", "expected"),
    [
        ("procedure", "renamed", "refused"),
        ("procedure", "retired", "saved"),
        ("procedure", "restored", "saved"),
        ("procedure", "another retired", "refused"),
        ("procedure", "another restored", "refused"),
        ("fixative", "renamed", "refused"),
        ("fixative", "retired", "saved"),
        ("fixative", "restored", "saved"),
        ("fixative", "another retired", "refused"),
        ("fixative", "another restored", "refused"),
    ],
)
def test_each_choice_of_the_part_form(
    client, referred, accessioner, excision, field, change, expected
):
    part = referred.parts.get()
    model = {"procedure": Procedure, "fixative": Fixative}[field]
    record = model.objects.get(pk=getattr(part, f"{field}_id"))
    another = excision if field == "procedure" else Fixative.objects.create(code="SYN-B", name="B")
    before, during = {
        "renamed": (None, lambda: set_(record, name="Synthetic renamed choice")),
        "retired": (None, lambda: set_(record, is_active=False)),
        "restored": (lambda: set_(record, is_active=False), lambda: set_(record, is_active=True)),
        "another retired": (None, lambda: set_(another, is_active=False)),
        "another restored": (
            lambda: set_(another, is_active=False),
            lambda: set_(another, is_active=True),
        ),
    }[change]
    if before:
        before()
    client.force_login(accessioner)
    url = reverse("cases:correct-part", args=[referred.pk, part.pk])
    data = {**controls(client.get(url)), "reason": REASON, "containers": str(part.containers + 1)}
    during()
    outcome(client, url, data, field, expected)
    assert referred.parts.get().containers == part.containers + 1


# --- A move: each patient's sex ------------------------------------------------------------------


@pytest.mark.parametrize("side", ["source", "destination"])
@pytest.mark.parametrize(
    ("change", "expected"), [("renamed", "refused"), ("retired", "saved"), ("restored", "saved")]
)
def test_each_patients_sex_on_the_move_comparison(
    client, referred, supervisor, side, change, expected
):
    # A value that may be retired (the one meaning unknown may not).
    other_sex = SexValue.objects.create(code="SYN-O", name="Synthetic other", position=50)
    target = Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=other_sex, family_name="Synthmove", birth_date=date(1980, 4, 9)
        ).pk
    )
    source_sex = Patient.objects.get(pk=referred.patient_id).sex_id
    sex = SexValue.objects.get(pk=source_sex if side == "source" else other_sex.pk)
    if change == "restored":
        set_(sex, is_active=False)
    client.force_login(supervisor)
    comparison = compare(client, referred, target)
    shown = comparison.context["current" if side == "source" else "chosen"].sex
    data = {**controls(comparison), "reason": REASON, "confirm": "on"}
    {
        "renamed": lambda: set_(sex, name="Synthetic renamed value"),
        "retired": lambda: set_(sex, is_active=False),
        "restored": lambda: set_(sex, is_active=True),
    }[change]()
    url = reverse("cases:move", args=[referred.pk])
    response = client.post(url, data)
    referred.refresh_from_db()
    if expected == "saved":
        assert response.status_code == 302 and referred.patient_id == target.pk
        if side == "destination":
            assert referred.sex_label == shown
        return
    assert response.status_code == 200 and RELABELLED in response.content
    assert referred.patient_id != target.pk and "confirm" not in controls(response)
    again = controls(response)
    assert client.post(url, {**again, "reason": REASON, "confirm": "on"}).status_code == 302
    referred.refresh_from_db()
    assert referred.patient_id == target.pk
