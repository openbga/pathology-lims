"""Independent seed, visitor and reset checks for the diagnosis-by-part demonstration."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from accounts.tests.conftest import PASSWORD
from cases.models import Case
from cases.status import with_status
from core import demo, seeding
from core.models import AuditEvent, Lab
from signout.diagnosis import save_diagnosis
from signout.models import Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.services import take_case
from signout.tests.test_review_round1_upgrade import (
    OLD_SEED_APPS,
    command,
    demo_case,
    isolated_settings,  # noqa: F401
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("isolated_settings")]


def diagnosis_state():
    state = {
        model.__name__: list(model.objects.order_by("pk").values())
        for model in (Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision)
    }
    state["events"] = list(
        AuditEvent.objects.filter(object_type__in=["signout.diagnosis", "signout.assignment"])
        .order_by("pk")
        .values()
    )
    return state


def seeded_draft():
    case = demo_case(3)
    assert demo.is_sealed(Lab.objects.get())
    assert case.patient.is_demonstration
    assert with_status(Case.objects.all()).get(pk=case.pk).status == "ready_for_review"
    draft = Diagnosis.objects.get()
    assert draft.case_id == case.pk and draft.revision == 1 and draft.removed_at is None
    reviewer = User.objects.get(username="demo_pathologist")
    assert case.assignments.get().pathologist_id == draft.created_by_id == reviewer.pk
    assert draft.updated_by_id == reviewer.pk
    assert all(
        value.startswith("Demonstration ")
        for value in (draft.text, draft.microscopic, draft.comment)
    )
    links = DiagnosisPart.objects.order_by("part__sequence")
    assert list(links.values_list("part_id", flat=True)) == list(
        case.parts.order_by("sequence").values_list("pk", flat=True)
    )
    assert set(links.values_list("diagnosis_id", "released_at")) == {(draft.pk, None)}
    history = DiagnosisRevision.objects.get()
    assert history.diagnosis_id == draft.pk and history.number == 1 and not history.removed
    assert history.saved_by_id == reviewer.pk and history.saved_at == draft.updated_at
    assert history.parts == ", ".join(part.designator for part in case.parts.order_by("sequence"))
    assert (history.text, history.microscopic, history.comment) == (
        draft.text,
        draft.microscopic,
        draft.comment,
    )
    event = AuditEvent.objects.get(object_type="signout.diagnosis")
    assert (event.action, event.object_id, event.actor_id) == (
        "diagnosis.drafted",
        str(draft.pk),
        reviewer.pk,
    )
    return case, draft, reviewer


def test_real_seed_shows_one_marked_draft_and_repeat_leaves_its_history_intact(client):
    command("seed_demo")
    case, draft, reviewer = seeded_draft()
    before = diagnosis_state()
    command("seed_demo")
    assert diagnosis_state() == before
    client.force_login(reviewer)
    for route, args in (
        ("case", [case.pk]),
        ("diagnosis-edit", [case.pk, draft.pk]),
        ("preview", [case.pk]),
    ):
        page = client.get(reverse(f"signout:{route}", args=args))
        assert page.status_code == 200, route
        html = page.content.decode()
        assert "<li>Demonstration record</li>" in html, route
        for value in (draft.text, draft.microscopic, draft.comment):
            assert value in html, (route, value)
        if route == "preview":
            assert f"{case.number} (demonstration)" in html
            assert f"{case.patient.number} (demonstration)" in html
            assert "Draft, not signed" in html


def test_reseed_preserves_visitor_changes_and_removal_then_reset_restores_sample(client):
    command("seed_demo")
    case, sample, original = seeded_draft()
    original_texts = (sample.text, sample.microscopic, sample.comment)
    visitor = User.objects.create_user("example_review_visitor", password=PASSWORD)
    visitor.groups.add(Group.objects.get(name="pathologist"))
    take_case(
        actor=visitor,
        case_id=case.pk,
        seen=case.assignments.get().pk,
        reason="Synthetic demonstration handoff",
    )
    part_ids = list(case.parts.values_list("pk", flat=True))
    edited = save_diagnosis(
        actor=visitor,
        case_id=case.pk,
        parts=part_ids,
        diagnosis_id=sample.pk,
        expected_revision=1,
        text="Example visitor's revised diagnosis",
        microscopic="Example revised description",
        comment="Example revised comment",
    )
    assert edited.revision == 2 and edited.created_by_id == original.pk
    # The visitor also starts a brand-new draft on another assigned demonstration case.
    other = demo_case(13)
    new = save_diagnosis(
        actor=original,
        case_id=other.pk,
        parts=[other.parts.order_by("sequence").first().pk],
        text="Example visitor's independent diagnosis",
    )
    assert new.revision == 1
    before = diagnosis_state()
    command("seed_demo")
    assert diagnosis_state() == before

    client.force_login(visitor)
    removed = client.post(
        reverse("signout:diagnosis-remove", args=[case.pk, sample.pk]),
        {"revision": str(edited.revision)},
        follow=True,
    )
    assert removed.status_code == 200
    assert any(
        f"{case.number} (demonstration)" in str(message) for message in removed.context["messages"]
    )
    assert list(sample.revisions.values_list("number", "removed")) == [
        (1, False),
        (2, False),
        (3, True),
    ]
    assert not sample.links.filter(released_at__isnull=True).exists()
    before = diagnosis_state()
    command("seed_demo")
    assert diagnosis_state() == before
    page = client.get(reverse("signout:diagnosis-new", args=[case.pk]))
    assert page.status_code == 200 and b"<li>Demonstration record</li>" in page.content

    command("reset_demo", interactive=False)
    _, restored, _ = seeded_draft()
    assert (restored.text, restored.microscopic, restored.comment) == original_texts
    assert not User.objects.filter(username=visitor.username).exists()
    assert not Diagnosis.objects.filter(case__submitter_reference="DEMO-REQ-013").exists()


def test_seed_respects_an_existing_demo_handoff_even_when_case_has_no_drafts(monkeypatch):
    # Build an older demonstration and assign its case through the public services. The seed
    # under review then runs in full, with the current app list and no mocked domain checks.
    with monkeypatch.context() as previous:
        previous.setattr(seeding, "SEED_APPS", OLD_SEED_APPS)
        command("seed_demo")
    case = demo_case(3)
    reviewer = User.objects.get(username="demo_pathologist")
    prior = take_case(actor=reviewer, case_id=case.pk, seen=None)
    visitor = User.objects.create_user("example_handoff_visitor", password=PASSWORD)
    visitor.groups.add(Group.objects.get(name="pathologist"))
    take_case(
        actor=visitor,
        case_id=case.pk,
        seen=prior.pk,
        reason="Synthetic handoff before the demonstration upgrade",
    )
    assignments = list(case.assignments.order_by("pk").values())
    command("seed_demo")
    assert list(case.assignments.order_by("pk").values()) == assignments
    assert not Diagnosis.objects.exists()
    assert not AuditEvent.objects.filter(object_type="signout.diagnosis").exists()
    before = diagnosis_state()
    command("seed_demo")
    assert diagnosis_state() == before
