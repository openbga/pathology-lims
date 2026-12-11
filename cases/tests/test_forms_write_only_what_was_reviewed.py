"""What a correction, cancel or move form may write is what its operator reviewed (review CC-01,
CC-02, CC-03, CC-17). Each form carries what it showed: the case's revision, the part's revision
where a part is edited, and the patient the case named; the service compares them under its
locks. A refused form is drawn again from a new reading: only the details the person changed
from what they saw are applied to the record as it is now, a detail somebody else changed too is
shown with both values, and a retry never puts back a colleague's change. The independent
review's reproductions are adopted here, with the matrix of every form against every change that
can come between its drawing and its save. Synthetic data only."""

# The page tests' fixtures `case` and `other` are imported by name.
# ruff: noqa: F811

from datetime import date

import pytest
from django.test import Client
from django.urls import reverse

from accounts import kept
from cases import corrections
from cases.forms import CancelForm
from cases.models import Case, CaseCorrection, Part
from cases.tests.test_correction_pages import details, part_details
from cases.tests.test_correction_services import cancel, correct, correct_part, move
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from patients.models import Patient
from patients.services import create_patient, set_patient_status, update_patient

from .conftest import PASSWORD
from .test_correction_pages import case, other  # noqa: F401 - the page tests' fixtures

pytestmark = pytest.mark.django_db

REASON = "The synthetic requisition was reviewed."


def hidden(page):
    form = page.context["form"]
    return {f.name: f.value() if f.value() is not None else "" for f in form.hidden_fields()}


# --- CC-01: a part form opened before the case moved saves nothing ---------------------------


def test_open_part_label_correction_requires_review_after_the_case_moves(
    client, case, patient, other, viewer_accessioner, supervisor
):
    part = case.parts.get()
    client.force_login(viewer_accessioner)
    url = reverse("cases:correct-part", args=[case.pk, part.pk])
    opening = client.get(url)
    assert opening.status_code == 200 and part.container_label.encode() in opening.content
    posted = part_details(part, container_label="Synthetic replacement from the first requisition")
    posted.update(hidden(opening))
    move(supervisor, case, patient, other)
    response = client.post(url, posted)
    original = part.container_label
    part.refresh_from_db()
    assert Case.objects.get(pk=case.pk).patient_id == other.pk
    assert part.container_label == original
    assert not CaseCorrection.objects.filter(part=part).exists()
    assert response.status_code == 200
    assert corrections.PATIENT_MOVED_MEANWHILE.encode() in response.content.replace(b"&#x27;", b"'")
    # Saved again from the page drawn again: the person has now seen the case as it is.
    again = client.post(url, {**posted, **hidden(response)})
    assert again.status_code == 302
    part.refresh_from_db()
    assert part.container_label == "Synthetic replacement from the first requisition"


# --- CC-02: a retry never puts back what somebody else saved -----------------------------------


def test_retry_after_unrelated_correction_keeps_both_changes(
    client, case, accessioner, supervisor, stat
):
    client.force_login(accessioner)
    url = reverse("cases:correct", args=[case.pk])
    first = client.get(url)
    typed = details(case, priority=stat.pk, reason="Lab confirmed the priority.")
    typed.update({k: v for k, v in hidden(first).items() if k != "expected_revision"})
    other_client = Client()
    other_client.force_login(supervisor)
    reference = "SYNTH-REVISED-REFERENCE-49"
    assert (
        other_client.post(
            url, details(case, by=supervisor, submitter_reference=reference)
        ).status_code
        == 302
    )
    conflict = client.post(url, typed)
    assert conflict.status_code == 200 and conflict.context["form"].non_field_errors()
    form = conflict.context["form"]
    # The page shows the case as it is now (the colleague's reference), with the person's own
    # change (the priority) applied: nothing to choose between.
    assert form["submitter_reference"].value() == reference
    assert form["priority"].value() == str(stat.pk)
    assert conflict.context["conflicts"] == [] and conflict.context["unapplied"] == []
    retry = {name: form[name].value() for name in form.fields if form[name].value() is not None}
    retry["reason"] = "Lab confirmed the priority."
    assert client.post(url, retry).status_code == 302
    case.refresh_from_db()
    assert case.submitter_reference == reference and case.priority_id == stat.pk


def test_retry_after_the_same_detail_changed_shows_both_values(
    client, case, accessioner, supervisor
):
    client.force_login(accessioner)
    url = reverse("cases:correct", args=[case.pk])
    first = client.get(url)
    typed = details(case, submitter_reference="MINE-1")
    typed.update({k: v for k, v in hidden(first).items() if k != "expected_revision"})
    correct(supervisor, case, details={"submitter_reference": "THEIRS-2"})
    conflict = client.post(url, typed)
    assert conflict.status_code == 200
    assert conflict.context["form"]["submitter_reference"].value() == "THEIRS-2"
    (item,) = conflict.context["conflicts"]
    assert (item["now"], item["typed"]) == ("THEIRS-2", "MINE-1")
    assert b"MINE-1" in conflict.content and b"THEIRS-2" in conflict.content


def test_retry_after_unrelated_correction_preserves_or_explicitly_shows_the_other_change(
    client, case, accessioner, supervisor, stat
):
    """The review's reproduction, as written: posted without what the page showed."""
    client.force_login(accessioner)
    url = reverse("cases:correct", args=[case.pk])
    assert client.get(url).status_code == 200
    typed = details(case, priority=stat.pk, reason="Lab confirmed the priority.")
    reference = "SYNTH-REVISED-REFERENCE-49"
    other_client = Client()
    other_client.force_login(supervisor)
    assert (
        other_client.post(
            url, details(case, by=supervisor, submitter_reference=reference)
        ).status_code
        == 302
    )
    conflict = client.post(url, typed)
    assert conflict.status_code == 200 and conflict.context["form"].non_field_errors()
    case.refresh_from_db()
    assert case.submitter_reference == reference
    assert reference.encode() in conflict.content


def test_stale_part_retry_keeps_the_colleagues_site(client, case, supervisor, accessioner):
    part = case.parts.get()
    client.force_login(accessioner)
    path = reverse("cases:correct-part", args=[case.pk, part.pk])
    page = client.get(path)
    typed = part_details(part, containers=3)
    typed.update({k: v for k, v in hidden(page).items() if k != "expected_revision"})
    site = "Invented revised specimen site"
    correct_part(supervisor, case, part, site_text=site)
    conflict = client.post(path, typed)
    assert conflict.status_code == 200 and conflict.context["form"].non_field_errors()
    form = conflict.context["form"]
    assert form["site_text"].value() == site and str(form["containers"].value()) == "3"
    retry = {name: form[name].value() for name in form.fields if form[name].value() is not None}
    assert client.post(path, retry).status_code == 302
    part.refresh_from_db()
    assert part.site_text == site and part.containers == 3


# --- CC-03: a kept cancellation draft keeps the revision it was typed against -----------------


def test_restored_cancellation_does_not_adopt_intervening_revision(client, case, supervisor, stat):
    from django.utils import timezone

    client.force_login(supervisor)
    path = reverse("cases:cancel", args=[case.pk])
    opened = client.get(path)
    original_form = opened.context["form"]
    typed = "The synthetic requisition was withdrawn by the clinic."
    copy = kept.Taken(
        {"reason": typed},
        timezone.now(),
        kept.controls_of(original_form),
        False,
        kept.drawn_revision(original_form),
    )
    correct(supervisor, case, details={"priority": stat.pk})
    case.refresh_from_db()
    fresh_form = CancelForm(
        initial={"expected_revision": case.revision, "expected_patient": case.patient_id}
    )
    kept.prepare(opened.wsgi_request, fresh_form, "case-cancel", taken=copy)
    assert fresh_form["reason"].value() == typed
    response = client.post(
        path,
        {
            "reason": typed,
            "expected_revision": fresh_form["expected_revision"].value(),
            "expected_patient": case.patient_id,
        },
    )
    case.refresh_from_db()
    assert case.cancelled_at is None
    assert response.status_code == 200


def test_cancel_draft_carries_case_revision_that_the_staff_member_reviewed(
    client, case, accessioner
):
    client.force_login(accessioner)
    page = client.get(reverse("cases:cancel", args=[case.pk]))
    assert page.status_code == 200
    assert kept.drawn_revision(page.context["form"]) == case.revision


# --- CC-17: the move comparison survives Confirm it is you; a withdrawn choice keeps the reason ---


def comparison_page(client, case, other):
    url = reverse("cases:move", args=[case.pk])
    found = client.post(url, {"find": "1", "patient_lookup": other.number})
    choices = found.context["find_form"].fields["patient"].choices
    assert len(choices) == 1
    response = client.post(
        url, {"step": "choose", "patient_lookup": other.number, "patient": choices[0][0]}
    )
    assert response.status_code == 200 and other.number.encode() in response.content
    return url, response


@pytest.mark.confirmation
def test_first_reveal_confirmation_returns_the_supervisor_to_the_reviewed_comparison(
    client, supervisor, case, patient, other
):
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    login = client.post(
        reverse("account_login"), {"login": supervisor.username, "password": PASSWORD}
    )
    assert login.status_code == 302
    _url, comparison = comparison_page(client, case, other)
    name_path = reverse("patients:reveal", args=[other.pk, "name"])
    assert name_path.encode() in comparison.content
    # The address the page's script shows for the comparison (data-vr-address), not the form's.
    shown_address = comparison.context["address"]
    waiting = client.post(
        name_path,
        headers={"HX-Request": "true", "HX-Current-URL": f"http://testserver{shown_address}"},
    )
    assert waiting.status_code == 204 and "HX-Redirect" in waiting
    prompt = client.get(waiting["HX-Redirect"])
    confirm = client.post(
        reverse("account-confirm-reveal"),
        {"confirm_password": PASSWORD, "next": prompt.context["form"]["next"].value()},
        follow=True,
    )
    assert confirm.redirect_chain and confirm.status_code == 200
    assert not AccessRecord.objects.filter(account=supervisor, kind=AccessKind.REVEALED).exists()
    assert patient.number.encode() in confirm.content and other.number.encode() in confirm.content
    assert name_path.encode() in confirm.content
    # Choose another patient starts again.
    restart = client.get(confirm.context["restart_url"])
    assert restart.context.get("chosen") is None and restart.context["find_form"] is not None


def test_withdrawn_move_destination_explains_why_and_keeps_typed_reason(
    client, case, patient, other, supervisor
):
    client.force_login(supervisor)
    url, comparison = comparison_page(client, case, other)
    data = {**hidden(comparison), "step": "move", "confirm": "on", "reason": REASON}
    set_patient_status(
        actor=supervisor,
        patient_id=other.pk,
        expected_revision=Patient.objects.get(pk=other.pk).revision,
        is_active=False,
        reason="Synthetic record retired.",
    )
    response = client.post(url, data)
    assert response.status_code == 200 and b'role="alert"' in response.content
    assert REASON.encode() in response.content
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk
    assert not CaseCorrection.objects.filter(case=case, kind="move").exists()


@pytest.mark.parametrize("changed", ["case", "source", "destination"])
def test_move_demands_new_confirmation_for_each_changed_record(
    client, case, supervisor, patient, other, changed
):
    client.force_login(supervisor)
    url, comparison = comparison_page(client, case, other)
    data = {**hidden(comparison), "step": "move", "confirm": "on", "reason": REASON}
    if changed == "case":
        correct(supervisor, case, details={"submitter_reference": "SYNTH-REF-04"})
    else:
        person = patient if changed == "source" else other
        update_patient(
            actor=supervisor,
            patient_id=person.pk,
            expected_revision=Patient.objects.get(pk=person.pk).revision,
            given_names="Zzreviewcorrected",
            reason=REASON,
        )
    response = client.post(url, data)
    assert response.status_code == 200
    assert response.context["form"].errors and not response.context["form"]["confirm"].value()
    assert response.context["form"]["reason"].value() == REASON
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk


# --- Every form against every change that can come between its drawing and its save -----------


@pytest.fixture
def third(supervisor, female):
    return Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=female, family_name="Zzthird", birth_date=date(1990, 1, 1)
        ).pk
    )


def drawn(client, form, case, other):
    """(url, the post a person would send from the page drawn now)."""
    part = case.parts.get()
    if form == "correct":
        url = reverse("cases:correct", args=[case.pk])
        page = client.get(url)
        data = details(Case.objects.get(pk=case.pk), clinical_history="Typed by the first person")
    elif form == "part":
        url = reverse("cases:correct-part", args=[case.pk, part.pk])
        page = client.get(url)
        data = part_details(Part.objects.get(pk=part.pk), containers=4)
    elif form == "cancel":
        url = reverse("cases:cancel", args=[case.pk])
        page = client.get(url)
        data = {"reason": REASON}
    else:
        url, page = comparison_page(client, case, other)
        data = {"step": "move", "confirm": "on", "reason": REASON}
    assert page.status_code == 200
    data.update(hidden(page))
    return url, data


def intervene(change, case, supervisor, patient, third, pathologist):
    if change == "details":
        correct(supervisor, case, details={"submitter_reference": "MEANWHILE-7"})
    elif change == "part":
        correct_part(supervisor, case, case.parts.get(), site_text="Skin, meanwhile")
    elif change == "move":
        move(supervisor, case, patient, third)
    elif change == "cancel":
        cancel(supervisor, case)
    else:  # a reassignment: the forms show nothing of it
        from signout.services import assign_case

        assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None)


# What each form does after each change: refused (nothing written, the page drawn again or the
# case no longer offered) or saved. A part correction changes neither the case's revision nor its
# patient, so a form of the case's own details, its cancellation or its move goes on; nothing in
# this release adds or withdraws a part after accession.
OUTCOME = {
    ("correct", "details"): "refused",
    ("correct", "part"): "saved",
    ("correct", "move"): "refused",
    ("correct", "cancel"): "refused",
    ("correct", "assignment"): "saved",
    ("part", "details"): "refused",
    ("part", "part"): "refused",
    ("part", "move"): "refused",
    ("part", "cancel"): "refused",
    ("part", "assignment"): "saved",
    ("cancel", "details"): "refused",
    ("cancel", "part"): "saved",
    ("cancel", "move"): "refused",
    ("cancel", "cancel"): "refused",
    ("cancel", "assignment"): "saved",
    ("move", "details"): "refused",
    ("move", "part"): "saved",
    ("move", "move"): "refused",
    ("move", "cancel"): "refused",
    ("move", "assignment"): "saved",
}


@pytest.mark.parametrize("form,change", sorted(OUTCOME))
def test_every_form_against_every_intervening_change(
    client, form, change, case, accessioner, supervisor, patient, other, third, pathologist
):
    client.force_login(supervisor)
    url, data = drawn(client, form, case, other)
    intervene(change, case, supervisor, patient, third, pathologist)
    before = set(CaseCorrection.objects.filter(case=case).values_list("pk", flat=True))
    response = client.post(url, data)
    written = CaseCorrection.objects.filter(case=case).exclude(pk__in=before)
    if OUTCOME[(form, change)] == "saved":
        assert response.status_code == 302, (form, change)
        assert written.count() == 1
    else:
        assert response.status_code in (200, 404), (form, change, response.status_code)
        assert not written.exists(), (form, change)


@pytest.mark.parametrize("route", ["correct", "part", "cancel"])
def test_every_claim_a_form_carries_is_in_its_page(client, case, supervisor, route):
    """A browser posts what the page draws: each hidden claim of the form is rendered, so a save
    from the page itself is checked against everything it showed (the cancel page once drew only
    the case's revision)."""
    import re

    urls = {
        "correct": reverse("cases:correct", args=[case.pk]),
        "part": reverse("cases:correct-part", args=[case.pk, case.parts.get().pk]),
        "cancel": reverse("cases:cancel", args=[case.pk]),
    }
    client.force_login(supervisor)
    page = client.get(urls[route])
    html = page.content.decode()
    for field in page.context["form"].hidden_fields():
        assert re.search(rf'name="{field.name}"', html), (route, field.name)
