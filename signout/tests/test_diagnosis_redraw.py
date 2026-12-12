"""A refused diagnosis form is drawn again from one reading taken after the attempt, and from
nothing else (D07). Each test puts two successive changes between the page the person saw and the
redraw: the first while the save is attempted (or before the post), the second just before the
redraw. The refused post answers 200, keeps the typing, saves nothing, and says exactly what the
redraw's reading implies. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from histology.checking import handoffs, histology_work, mark_ready_again, send_back
from signout import diagnosis_views
from signout.diagnosis import MOVED, NO_CHANGE
from signout.diagnosis_views import (
    CHANGED_BACK,
    KEPT,
    REASSIGNED,
    REMOVED_MEANWHILE,
    REMOVED_NONE_FREE,
    _taken_message,
    _when,
)
from signout.forms import DiagnosisForm
from signout.models import Diagnosis, DiagnosisRevision
from signout.selectors import pathologist_label
from signout.services import assign_case
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its parts
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove
from signout.tests.test_review_diagnosis_verify_redraw import (
    checked_parts,
    draft_form,
    save_available,
)

pytestmark = pytest.mark.django_db(transaction=True)

TYPED = "Zztyped while the case changed."
REQUIRED = DiagnosisForm().fields["text"].error_messages["required"]


def new_url(case):
    return reverse("signout:diagnosis-new", args=[case.pk])


def edit_url(saved):
    return reverse("signout:diagnosis-edit", args=[saved.case_id, saved.pk])


def between(monkeypatch, *, during=None, before_redraw=None):
    """Run `during` as the save is attempted (before the service reads anything) and
    `before_redraw` after the refusal, before the redraw's reading."""
    if during is not None:
        save = diagnosis_views.save_diagnosis

        def attempted(**values):
            during()
            return save(**values)

        monkeypatch.setattr(diagnosis_views, "save_diagnosis", attempted)
    if before_redraw is not None:
        redraw = diagnosis_views._redraw

        def redrawn(*args, **kwargs):
            before_redraw()
            return redraw(*args, **kwargs)

        monkeypatch.setattr(diagnosis_views, "_redraw", redrawn)


def said(response):
    """Every message of the redrawn form, by field ("__all__" for the top)."""
    assert response.status_code == 200
    return {name: list(errors) for name, errors in response.context["form"].errors.items()}


def kept_and_unsaved(response, text=TYPED):
    form = response.context["form"]
    assert form["text"].value() == text
    assert not DiagnosisRevision.objects.filter(text=TYPED).exists()
    assert not Diagnosis.objects.filter(text=TYPED).exists()


def fresh(saved):
    return Diagnosis.objects.get(pk=saved.pk)


def moved(saved):
    saved = fresh(saved)
    return MOVED.format(
        now=saved.revision,
        person=pathologist_label(saved.updated_by),
        time=_when(saved.updated_at),
    )


def handover(supervisor, case, to):
    current = case.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor, case_id=case.pk, pathologist=to.pk, seen=current.pk, reason="Coverage."
    )


# --- Another save ---------------------------------------------------------------------------------


def test_two_saves_meanwhile_say_only_the_latest_revision(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids[:1], "First.")
    client.force_login(pathologist)
    between(
        monkeypatch,
        during=lambda: change(pathologist, fresh(saved), ids[:1], "Second."),
        before_redraw=lambda: change(pathologist, fresh(saved), ids, "Third."),
    )
    response = post_diagnosis(
        client, edit_url(saved), {"revision": 1, "parts": ids[:1], "text": TYPED}
    )
    assert said(response) == {"__all__": [moved(saved)]}
    assert "revision 3" in moved(saved)
    assert response.context["saved_now"].revision == 3
    form = draft_form(response)
    assert response.context["form"]["revision"].value() == "3"
    assert checked_parts(form) == {ids[0]} and save_available(form)
    kept_and_unsaved(response)


def test_an_unchanged_form_after_a_save_and_its_reversal_is_compared_not_called_unchanged(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids[:1], "Original.")
    client.force_login(pathologist)
    between(
        monkeypatch,
        during=lambda: change(pathologist, fresh(saved), ids[:1], "Other."),
        before_redraw=lambda: change(pathologist, fresh(saved), ids[:1], "Original."),
    )
    response = post_diagnosis(
        client, edit_url(saved), {"revision": 1, "parts": ids[:1], "text": "Original."}
    )
    assert said(response) == {"__all__": [moved(saved)]}
    assert NO_CHANGE not in str(said(response))
    assert response.context["saved_now"].revision == 3
    kept_and_unsaved(response, "Original.")
    assert DiagnosisRevision.objects.filter(diagnosis=saved).count() == 3


def test_an_unchanged_form_on_the_current_revision_says_nothing_was_changed(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids[:1], "Original.", comment="Note.")
    client.force_login(pathologist)
    response = post_diagnosis(
        client,
        edit_url(saved),
        {"revision": 1, "parts": ids[:1], "text": "Original.", "comment": "Note.\r\n"},
    )
    assert said(response) == {"__all__": [NO_CHANGE]}
    assert response.context["saved_now"] is None
    assert fresh(saved).revision == 1


# --- A removal ------------------------------------------------------------------------------------


def test_a_removal_then_a_new_draft_of_one_part_names_the_part_taken(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids, "Both parts.")
    client.force_login(pathologist)
    between(
        monkeypatch,
        during=lambda: remove(pathologist, fresh(saved)),
        before_redraw=lambda: draft(pathologist, mine, ids[:1], "Part A elsewhere."),
    )
    response = post_diagnosis(client, edit_url(saved), {"revision": 1, "parts": ids, "text": TYPED})
    gone = fresh(saved)
    removal = REMOVED_MEANWHILE.format(
        person=pathologist_label(gone.removed_by), time=_when(gone.removed_at)
    )
    (part_a, _part_b) = mine.parts.order_by("sequence")
    assert said(response) == {"__all__": [removal], "parts": [_taken_message([part_a])]}
    assert "Part A is now covered" in _taken_message([part_a])
    form = draft_form(response)
    assert dict(form.attributes)["action"] == new_url(mine)
    assert response.context["form"]["revision"].value() == "0"
    assert checked_parts(form) == {ids[1]} and save_available(form)
    kept_and_unsaved(response)


def test_a_removal_then_a_new_draft_of_every_part_names_them_with_nothing_to_save(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids, "Both parts.")
    client.force_login(pathologist)
    between(
        monkeypatch,
        during=lambda: remove(pathologist, fresh(saved)),
        before_redraw=lambda: draft(pathologist, mine, ids, "Both elsewhere."),
    )
    response = post_diagnosis(client, edit_url(saved), {"revision": 1, "parts": ids, "text": TYPED})
    gone = fresh(saved)
    # No part is free: the recovery is to copy the text (round 2, D06), not a new diagnosis.
    removal = REMOVED_NONE_FREE.format(
        person=pathologist_label(gone.removed_by), time=_when(gone.removed_at)
    )
    parts = list(mine.parts.order_by("sequence"))
    assert said(response) == {"__all__": [removal, _taken_message(parts)]}
    assert "Parts A, B are now covered" in _taken_message(parts)
    assert response.context["no_submit"] and not save_available(draft_form(response))
    kept_and_unsaved(response)


# --- A reassignment -------------------------------------------------------------------------------


@pytest.mark.parametrize("then", ["back", "onward"])
def test_a_reassignment_then_another_says_only_the_current_pathologist(
    then, client, supervisor, pathologist, pathologist_two, make_user, mine, ids, monkeypatch
):
    third = make_user("patho-three", "pathologist")
    saved = draft(pathologist, mine, ids, "Initially saved.")
    client.force_login(pathologist)
    between(
        monkeypatch,
        during=lambda: handover(supervisor, mine, pathologist_two),
        before_redraw=lambda: handover(supervisor, mine, pathologist if then == "back" else third),
    )
    response = post_diagnosis(client, edit_url(saved), {"revision": 1, "parts": ids, "text": TYPED})
    if then == "back":
        assert said(response) == {"__all__": [CHANGED_BACK]}
        assert not response.context["no_submit"]
    else:
        reassigned = REASSIGNED.format(person=pathologist_label(third))
        assert said(response) == {"__all__": [f"{reassigned} {KEPT}"]}
        assert response.context["no_submit"]
    assert pathologist_label(pathologist_two) not in str(said(response))
    kept_and_unsaved(response)
    assert fresh(saved).revision == 1


# --- A send-back to histology ---------------------------------------------------------------------


def test_a_send_back_and_ready_again_leave_only_the_forms_own_error(
    client, supervisor, histotechnologist, pathologist, mine, ids, monkeypatch
):
    client.force_login(pathologist)

    def sent_back_and_ready_again():
        sent = send_back(
            actor=supervisor,
            case_id=mine.pk,
            reason="Cut another level.",
            seen_handoffs=handoffs(mine.pk),
            seen_work=histology_work(mine.pk),
        )
        mark_ready_again(actor=histotechnologist, case_id=mine.pk, send_back_id=sent.pk)

    between(monkeypatch, before_redraw=sent_back_and_ready_again)
    response = post_diagnosis(
        client, new_url(mine), {"revision": 0, "parts": ids, "text": "", "comment": TYPED}
    )
    assert said(response) == {"text": [REQUIRED]}
    assert response.context["ready"]
    assert response.context["form"]["comment"].value() == TYPED
    assert not Diagnosis.objects.exists()


def test_a_send_back_and_another_save_say_the_save_and_show_the_stage_now(
    client, supervisor, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids, "Initially saved.")
    client.force_login(pathologist)

    def sent_back_and_saved():
        send_back(
            actor=supervisor,
            case_id=mine.pk,
            reason="Cut another level.",
            seen_handoffs=handoffs(mine.pk),
            seen_work=histology_work(mine.pk),
        )
        change(pathologist, fresh(saved), ids, "Saved in another tab.")

    between(monkeypatch, during=sent_back_and_saved)
    response = post_diagnosis(client, edit_url(saved), {"revision": 1, "parts": ids, "text": TYPED})
    assert said(response) == {"__all__": [moved(saved)]}
    assert not response.context["ready"]
    kept_and_unsaved(response)


# --- A part taken by another draft, and freed -----------------------------------------------------


def test_a_part_taken_and_freed_again_is_checked_without_an_error(
    client, pathologist, mine, ids, monkeypatch
):
    client.force_login(pathologist)
    other = []
    between(
        monkeypatch,
        during=lambda: other.append(draft(pathologist, mine, ids[:1], "A for a moment.")),
        before_redraw=lambda: remove(pathologist, other[0]),
    )
    response = post_diagnosis(client, new_url(mine), {"revision": 0, "parts": ids, "text": TYPED})
    assert said(response) == {"__all__": [CHANGED_BACK]}
    form = draft_form(response)
    assert checked_parts(form) == set(ids) and save_available(form)
    kept_and_unsaved(response)


def test_a_part_taken_before_the_post_and_freed_again_is_checked_without_an_error(
    client, pathologist, mine, ids, monkeypatch
):
    client.force_login(pathologist)
    assert client.get(new_url(mine)).status_code == 200  # offers parts A and B
    other = draft(pathologist, mine, ids[:1], "A for a moment.")
    between(monkeypatch, before_redraw=lambda: remove(pathologist, other))
    response = post_diagnosis(client, new_url(mine), {"revision": 0, "parts": ids, "text": TYPED})
    assert said(response) == {"__all__": [CHANGED_BACK]}
    assert checked_parts(draft_form(response)) == set(ids)
    kept_and_unsaved(response)


def test_a_part_freed_and_another_taken_names_only_the_part_taken_now(
    client, pathologist, mine, ids, monkeypatch
):
    client.force_login(pathologist)
    other = []

    def freed_and_other_taken():
        remove(pathologist, other[0])
        draft(pathologist, mine, ids[1:], "B now.")

    between(
        monkeypatch,
        during=lambda: other.append(draft(pathologist, mine, ids[:1], "A for a moment.")),
        before_redraw=freed_and_other_taken,
    )
    response = post_diagnosis(client, new_url(mine), {"revision": 0, "parts": ids, "text": TYPED})
    part_b = mine.parts.get(pk=ids[1])
    assert said(response) == {"parts": [_taken_message([part_b])]}
    form = draft_form(response)
    assert checked_parts(form) == {ids[0]} and save_available(form)
    kept_and_unsaved(response)


def test_the_only_selected_part_taken_is_named_instead_of_asking_for_a_part(
    client, pathologist, mine, ids, monkeypatch
):
    client.force_login(pathologist)
    other = []
    between(
        monkeypatch,
        during=lambda: other.append(draft(pathologist, mine, ids[:1], "A elsewhere.")),
        before_redraw=lambda: change(pathologist, fresh(other[0]), ids[:1], "A, saved again."),
    )
    response = post_diagnosis(
        client, new_url(mine), {"revision": 0, "parts": ids[:1], "text": TYPED}
    )
    part_a = mine.parts.get(pk=ids[0])
    assert said(response) == {"parts": [_taken_message([part_a])]}
    form = draft_form(response)
    assert checked_parts(form) == set() and save_available(form)
    kept_and_unsaved(response)


# --- A role taken and given back ------------------------------------------------------------------


@pytest.mark.parametrize("taken", ["while_saving", "before_the_post"])
def test_a_role_taken_and_given_back_names_no_lost_role(
    taken, client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids, "Initially saved.")
    group = Group.objects.get(name="pathologist")
    client.force_login(pathologist)
    assert client.get(edit_url(saved)).status_code == 200
    if taken == "while_saving":
        between(
            monkeypatch,
            during=lambda: pathologist.groups.remove(group),
            before_redraw=lambda: pathologist.groups.add(group),
        )
    else:  # a supervisor still reads drafts, so the post is drawn again rather than refused
        pathologist.groups.set([Group.objects.get_or_create(name="supervisor")[0]])
        between(monkeypatch, before_redraw=lambda: pathologist.groups.set([group]))
    response = post_diagnosis(client, edit_url(saved), {"revision": 1, "parts": ids, "text": TYPED})
    assert said(response) == {"__all__": [CHANGED_BACK]}
    assert "Pathologist role" not in str(said(response))
    assert not response.context["no_submit"]
    kept_and_unsaved(response)
    assert fresh(saved).revision == 1
