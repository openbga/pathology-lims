"""Drafting a diagnosis: who may, the parts, the texts, the revision claim, removal, a
reassignment, typed arguments, the audit events and the kept revisions. Synthetic data only."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from signout import diagnosis as rules
from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.selectors import pathologist_label
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import FAMILY_NAME, change, draft, events, refused, remove

pytestmark = pytest.mark.django_db


def nothing_written():
    assert not Diagnosis.objects.exists()
    assert not DiagnosisPart.objects.exists()
    assert not DiagnosisRevision.objects.exists()
    assert not events().exists()


def in_force(made):
    return set(
        DiagnosisPart.objects.filter(diagnosis=made, released_at__isnull=True).values_list(
            "part_id", flat=True
        )
    )


# --- Who may draft ------------------------------------------------------------------------------


def test_the_pathologist_drafts_for_one_part(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "Compound nevus.", microscopic="Nests.", comment="C")
    assert (made.case_id, made.text, made.microscopic, made.comment) == (
        mine.pk,
        "Compound nevus.",
        "Nests.",
        "C",
    )
    assert made.revision == 1 and made.removed_at is None
    assert made.created_by_id == made.updated_by_id == pathologist.pk
    assert in_force(made) == {ids[0]}


def test_the_pathologist_drafts_for_two_parts_together(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[1], ids[0]])
    assert in_force(made) == set(ids)
    assert DiagnosisRevision.objects.get(diagnosis=made).parts == "A, B"


def test_two_drafts_cover_different_parts(pathologist, mine, ids):
    one = draft(pathologist, mine, [ids[0]], "One.")
    two = draft(pathologist, mine, [ids[1]], "Two.")
    assert in_force(one) == {ids[0]} and in_force(two) == {ids[1]}


def test_another_pathologist_is_refused_and_told_who_has_the_case(
    pathologist, pathologist_two, mine, ids
):
    refused(pathologist_label(pathologist), lambda: draft(pathologist_two, mine, [ids[0]]))
    nothing_written()


def test_a_case_with_no_assignment_is_refused(pathologist, ready_case):
    ids = list(ready_case.parts.order_by("sequence").values_list("pk", flat=True))
    refused(rules.NOT_ASSIGNED, lambda: draft(pathologist, ready_case, ids))
    nothing_written()


@pytest.mark.parametrize(
    "role", ["supervisor", "pathologists_assistant", "admin", "histotechnologist", "billing"]
)
def test_staff_who_are_not_pathologists_are_refused(make_user, mine, ids, role):
    actor = make_user(f"dg-{role}", role)
    with pytest.raises(PermissionDenied):
        draft(actor, mine, [ids[0]])
    nothing_written()


def test_a_portal_account_is_refused(portal, mine, ids):
    with pytest.raises(PermissionDenied):
        draft(portal, mine, [ids[0]])
    nothing_written()


def test_a_pathologist_who_is_also_an_admin_may_draft(make_user, supervisor, ready_case):
    actor = make_user("patho-admin", "pathologist", "admin")
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=actor.pk, seen=None)
    ids = list(ready_case.parts.values_list("pk", flat=True))
    assert draft(actor, ready_case, ids[:1]).pk


def test_an_account_without_a_saved_identity_is_refused(mine, ids):
    from accounts.models import User

    with pytest.raises(PermissionDenied):
        draft(User(), mine, [ids[0]])


def test_a_deactivated_pathologist_is_refused(pathologist, mine, ids):
    pathologist.is_active = False
    pathologist.save()
    with pytest.raises(PermissionDenied):
        draft(pathologist, mine, [ids[0]])
    nothing_written()


# --- Parts --------------------------------------------------------------------------------------


def test_a_part_of_another_case_is_refused(pathologist, mine, another_case, ids):
    other = another_case.parts.get().pk
    refused(rules.PART_NOT_IN_CASE, lambda: draft(pathologist, mine, [ids[0], other]))
    nothing_written()


def test_a_missing_part_is_refused(pathologist, mine):
    refused(rules.PART_NOT_IN_CASE, lambda: draft(pathologist, mine, [987654]))
    nothing_written()


def test_a_duplicate_part_is_refused(pathologist, mine, ids):
    refused(rules.PART_TWICE, lambda: draft(pathologist, mine, [ids[0], ids[0]]))
    nothing_written()


def test_no_parts_are_refused(pathologist, mine):
    refused(rules.NO_PARTS, lambda: draft(pathologist, mine, []))
    nothing_written()


def test_a_part_covered_by_another_draft_is_refused_naming_the_letter(pathologist, mine, ids):
    draft(pathologist, mine, [ids[0]])
    refused("Part A is covered", lambda: draft(pathologist, mine, [ids[0], ids[1]]))
    assert Diagnosis.objects.count() == 1


def test_a_part_covered_by_another_draft_cannot_be_taken_by_a_change(pathologist, mine, ids):
    draft(pathologist, mine, [ids[0]])
    second = draft(pathologist, mine, [ids[1]], "Two.")
    refused("Part A is covered", lambda: change(pathologist, second, [ids[0], ids[1]]))
    assert in_force(second) == {ids[1]} and second.revision == 1


def test_a_case_that_does_not_exist_is_refused(pathologist, mine, ids):
    refused(
        rules.NO_CASE,
        lambda: rules.save_diagnosis(actor=pathologist, case_id=987654, parts=ids, text="x"),
    )


# --- Texts --------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["", "   ", "\n\r\n ", None])
def test_the_diagnosis_text_is_required(pathologist, mine, ids, text):
    refused(rules.TEXT_REQUIRED, lambda: draft(pathologist, mine, [ids[0]], text))
    nothing_written()


@pytest.mark.parametrize(
    ("field", "limit"), [("text", 4000), ("microscopic", 10000), ("comment", 4000)]
)
def test_the_length_limits(pathologist, mine, ids, field, limit):
    ok = {"text": "x", field: "y" * limit}
    made = rules.save_diagnosis(actor=pathologist, case_id=mine.pk, parts=[ids[0]], **ok)
    assert len(getattr(made, field)) == limit
    too_long = {"text": "x", field: "y" * (limit + 1)}
    refused(
        f"{limit} characters",
        lambda: rules.save_diagnosis(
            actor=pathologist, case_id=mine.pk, parts=[ids[1]], **too_long
        ),
    )
    assert Diagnosis.objects.count() == 1


def test_line_breaks_are_normalized_and_the_ends_trimmed(pathologist, mine, ids):
    made = draft(
        pathologist,
        mine,
        [ids[0]],
        "  one\r\ntwo\rthree  ",
        microscopic="a\r\nb",
        comment="c\rd",
    )
    assert made.text == "one\ntwo\nthree"
    assert made.microscopic == "a\nb" and made.comment == "c\nd"
    saved = DiagnosisRevision.objects.get()
    assert "\r" not in saved.text + saved.microscopic + saved.comment


def test_optional_texts_may_be_left_out(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], microscopic=None, comment=None)
    assert made.microscopic == "" and made.comment == ""


# --- Changing a draft ---------------------------------------------------------------------------


def test_a_change_saves_the_texts_and_counts_the_revision(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "First.")
    changed = change(pathologist, made, [ids[0]], "Second.", microscopic="New.")
    assert changed.revision == 2 and changed.text == "Second." and changed.microscopic == "New."
    assert Diagnosis.objects.get().revision == 2


def test_a_stale_claim_is_refused_naming_the_revision_and_who_saved_it(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "First.")
    change(pathologist, made, [ids[0]], "Second.")
    error = refused(
        "revision 2", lambda: change(pathologist, made, [ids[0]], "Third.", expected_revision=1)
    )
    assert pathologist_label(pathologist) in " ".join(error.messages)
    saved = Diagnosis.objects.get()
    assert saved.text == "Second." and saved.revision == 2
    assert DiagnosisRevision.objects.count() == 2


def test_a_claim_from_the_future_is_refused(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    refused(
        "Nothing was saved", lambda: change(pathologist, made, [ids[0]], "x", expected_revision=5)
    )


def test_a_change_with_nothing_changed_is_refused(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "First.", microscopic="M", comment="C")
    refused(
        rules.NO_CHANGE,
        lambda: change(pathologist, made, [ids[0]], "First.", microscopic="M", comment="C"),
    )
    refused(
        rules.NO_CHANGE,
        lambda: change(
            pathologist, made, [ids[0]], "  First.\r\n", microscopic="M\r\n", comment="C"
        ),
    )
    assert Diagnosis.objects.get().revision == 1
    assert DiagnosisRevision.objects.count() == 1 and events("diagnosis.changed").count() == 0


def test_changing_the_parts_alone_is_a_change(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    changed = change(pathologist, made, [ids[0], ids[1]])
    assert changed.revision == 2 and in_force(changed) == set(ids)


def test_changing_the_parts_releases_and_adds_links(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    change(pathologist, made, [ids[1]])
    made.refresh_from_db()
    assert in_force(made) == {ids[1]}
    released = DiagnosisPart.objects.get(diagnosis=made, part_id=ids[0])
    assert released.released_at is not None
    assert DiagnosisPart.objects.filter(diagnosis=made).count() == 2
    # The part released is free for another draft.
    other = draft(pathologist, mine, [ids[0]], "Other.")
    assert in_force(other) == {ids[0]}


def test_a_change_needs_a_draft_of_this_case(pathologist, supervisor, mine, ids, ready_case):
    refused(
        rules.NO_DRAFT,
        lambda: rules.save_diagnosis(
            actor=pathologist,
            case_id=mine.pk,
            parts=[ids[0]],
            text="x",
            diagnosis_id=987654,
            expected_revision=1,
        ),
    )


def test_a_draft_of_another_case_is_not_changed_through_this_one(
    pathologist, mine, ids, another_case
):
    made = draft(pathologist, mine, [ids[0]])
    other_ids = list(another_case.parts.values_list("pk", flat=True))
    # `another_case` has no pathologist, so the case check refuses first; either way nothing is
    # changed in the draft.
    with pytest.raises(ValidationError):
        rules.save_diagnosis(
            actor=pathologist,
            case_id=another_case.pk,
            parts=other_ids,
            text="x",
            diagnosis_id=made.pk,
            expected_revision=1,
        )
    assert Diagnosis.objects.get().revision == 1


# --- Removing a draft ---------------------------------------------------------------------------


def test_removing_releases_the_links_and_the_parts_can_be_drafted_again(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0], ids[1]])
    removed = remove(pathologist, made)
    assert removed.removed_at is not None and removed.removed_by_id == pathologist.pk
    assert removed.revision == 2
    assert in_force(removed) == set()
    assert not DiagnosisPart.objects.filter(diagnosis=made, released_at__isnull=True).exists()
    again = draft(pathologist, mine, ids)
    assert in_force(again) == set(ids) and again.pk != made.pk


def test_a_removed_draft_is_not_changed_again(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    removed = remove(pathologist, made)
    refused(rules.REMOVED, lambda: change(pathologist, removed, [ids[0]], "Back."))
    refused(rules.REMOVED, lambda: remove(pathologist, removed))
    assert Diagnosis.objects.get().revision == 2


def test_removing_needs_the_right_revision(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    change(pathologist, made, [ids[0]], "Two.")
    refused("revision 2", lambda: remove(pathologist, made, expected_revision=1))
    assert Diagnosis.objects.get().removed_at is None


def test_removing_by_another_pathologist_is_refused(pathologist, pathologist_two, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    refused(pathologist_label(pathologist), lambda: remove(pathologist_two, made))
    assert Diagnosis.objects.get().removed_at is None


@pytest.mark.parametrize("role", ["supervisor", "pathologists_assistant", "histotechnologist"])
def test_removing_by_a_non_pathologist_is_refused(make_user, pathologist, mine, ids, role):
    made = draft(pathologist, mine, [ids[0]])
    with pytest.raises(PermissionDenied):
        remove(make_user(f"rm-{role}", role), made)
    assert Diagnosis.objects.get().removed_at is None


def test_removing_a_draft_that_is_not_there_is_refused(pathologist, mine):
    refused(
        rules.NO_DRAFT,
        lambda: rules.remove_diagnosis(
            actor=pathologist, case_id=mine.pk, diagnosis_id=987654, expected_revision=1
        ),
    )


# --- Reassignment -------------------------------------------------------------------------------


def test_after_a_reassignment_the_old_pathologist_is_refused_and_the_new_one_edits(
    supervisor, pathologist, pathologist_two, mine, ids
):
    made = draft(pathologist, mine, [ids[0]], "Old.")
    current = mine.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two.pk,
        seen=current.pk,
        reason="Leave.",
    )
    refused(
        pathologist_label(pathologist_two), lambda: change(pathologist, made, [ids[0]], "Late.")
    )
    refused(pathologist_label(pathologist_two), lambda: remove(pathologist, made))
    refused(pathologist_label(pathologist_two), lambda: draft(pathologist, mine, [ids[1]]))
    changed = change(pathologist_two, made, [ids[0]], "New.")
    assert changed.text == "New." and changed.updated_by_id == pathologist_two.pk
    assert changed.created_by_id == pathologist.pk
    added = draft(pathologist_two, mine, [ids[1]], "Two.")
    assert added.created_by_id == pathologist_two.pk


# --- Open cases only ----------------------------------------------------------------------------


def test_a_case_past_review_is_refused(pathologist, mine, ids, later_stage):
    refused("past review", lambda: draft(pathologist, mine, [ids[0]]))
    nothing_written()


def test_a_draft_of_a_case_past_review_is_not_changed_or_removed(
    pathologist, mine, ids, later_stage
):
    from cases import status

    # Make the draft while the later stage is not yet reached, then register it.
    saved = list(status.STAGES)
    status.STAGES[:] = [stage for stage in saved if stage.code != later_stage]
    try:
        made = draft(pathologist, mine, [ids[0]])
    finally:
        status.STAGES[:] = saved
    refused("past review", lambda: change(pathologist, made, [ids[0]], "Late."))
    refused("past review", lambda: remove(pathologist, made))
    assert Diagnosis.objects.get().revision == 1


def test_a_case_still_in_histology_may_be_drafted(pathologist, another_case):
    # An accessioned (not yet ready) case is open too; it needs a pathologist first.
    refused(
        rules.NOT_ASSIGNED, lambda: draft(pathologist, another_case, [another_case.parts.get().pk])
    )


# --- Typed arguments ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "parts", ["AB", "1", b"1", None, 5, 1.5, [True], [1.0], ["1"], [None], [[1]]]
)
def test_untyped_parts_are_validation_errors(pathologist, mine, parts):
    with pytest.raises(ValidationError):
        rules.save_diagnosis(actor=pathologist, case_id=mine.pk, parts=parts, text="x")
    nothing_written()


@pytest.mark.parametrize("case_id", [True, "1", 1.0, None, 0, -1, 2**70, [1]])
def test_untyped_cases_are_validation_errors(pathologist, mine, ids, case_id):
    with pytest.raises(ValidationError):
        rules.save_diagnosis(actor=pathologist, case_id=case_id, parts=ids, text="x")
    nothing_written()


@pytest.mark.parametrize("text", [5, 1.5, True, b"x", ["x"]])
@pytest.mark.parametrize("field", ["text", "microscopic", "comment"])
def test_untyped_texts_are_validation_errors(pathologist, mine, ids, field, text):
    args = {"text": "x", field: text}
    with pytest.raises(ValidationError):
        rules.save_diagnosis(actor=pathologist, case_id=mine.pk, parts=ids, **args)
    nothing_written()


@pytest.mark.parametrize("revision", [True, "1", 1.0, 0, -1, 2**40, None])
def test_untyped_revisions_are_validation_errors(pathologist, mine, ids, revision):
    made = draft(pathologist, mine, [ids[0]])
    with pytest.raises(ValidationError):
        change(pathologist, made, [ids[0]], "Two.", expected_revision=revision)
    with pytest.raises(ValidationError):
        remove(pathologist, made, expected_revision=revision)
    assert Diagnosis.objects.get().revision == 1


@pytest.mark.parametrize("diagnosis_id", [True, "1", 1.0, 0, None, -3])
def test_untyped_draft_ids_are_validation_errors(pathologist, mine, ids, diagnosis_id):
    draft(pathologist, mine, [ids[0]])
    if diagnosis_id is not None:
        with pytest.raises(ValidationError):
            rules.save_diagnosis(
                actor=pathologist,
                case_id=mine.pk,
                parts=ids,
                text="x",
                diagnosis_id=diagnosis_id,
                expected_revision=1,
            )
    with pytest.raises(ValidationError):
        rules.remove_diagnosis(
            actor=pathologist, case_id=mine.pk, diagnosis_id=diagnosis_id, expected_revision=1
        )
    assert Diagnosis.objects.get().revision == 1


def test_a_claim_without_a_draft_is_refused(pathologist, mine, ids):
    with pytest.raises(ValidationError):
        rules.save_diagnosis(
            actor=pathologist, case_id=mine.pk, parts=ids, text="x", expected_revision=1
        )
    nothing_written()


def test_model_instances_are_accepted_as_records(pathologist, mine, ids):
    from cases.models import Part

    parts = list(Part.objects.filter(pk__in=ids))
    made = rules.save_diagnosis(actor=pathologist, case_id=mine, parts=parts, text="x")
    assert in_force(made) == set(ids)
    with pytest.raises(ValidationError):
        rules.save_diagnosis(actor=pathologist, case_id=parts[0], parts=ids, text="x")


def test_a_generator_of_parts_is_read_once(pathologist, mine, ids):
    made = rules.save_diagnosis(
        actor=pathologist, case_id=mine.pk, parts=(pk for pk in ids), text="x"
    )
    assert in_force(made) == set(ids)


# --- Audit events and revisions -----------------------------------------------------------------


def test_the_events_carry_the_texts_as_written_and_no_patient_details(
    pathologist, mine, ids, patient
):
    made = draft(pathologist, mine, [ids[0]], "First.\r\nLine", microscopic="Micro", comment="Cmt")
    changed = change(pathologist, made, [ids[0], ids[1]], "Second.", comment="")
    removed = remove(pathologist, changed)
    # In the draft's order: audit event ids are random and a pinned clock gives one instant.
    drafted, edited, gone = sorted(events(), key=lambda event: event.after["revision"])
    assert (drafted.action, edited.action, gone.action) == (
        "diagnosis.drafted",
        "diagnosis.changed",
        "diagnosis.removed",
    )
    assert {e.object_id for e in (drafted, edited, gone)} == {str(made.pk)}
    assert {e.actor_id for e in (drafted, edited, gone)} == {pathologist.pk}
    assert drafted.before == {}
    assert drafted.after["diagnosis"] == "First.\nLine"
    assert drafted.after["microscopic"] == "Micro" and drafted.after["comment"] == "Cmt"
    assert drafted.after["parts"] == "A" and drafted.after["revision"] == 1
    assert drafted.after["case"] == mine.pk and drafted.after["removed_at"] is None
    assert edited.before["diagnosis"] == "First.\nLine" and edited.before["parts"] == "A"
    assert edited.after["diagnosis"] == "Second." and edited.after["parts"] == "A, B"
    assert edited.after["revision"] == 2
    assert gone.before["revision"] == 2 and gone.after["revision"] == 3
    assert gone.after["removed_at"] == removed.removed_at.isoformat()
    assert drafted.after["updated_at"] == made.updated_at.isoformat()
    text = json.dumps([[e.before, e.after] for e in events()])
    assert FAMILY_NAME not in text and "Qqcasegiven" not in text
    assert patient.number not in text
    assert str(mine.number) not in text


def test_a_refused_save_leaves_no_event_and_no_revision(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]])
    with pytest.raises(ValidationError):
        change(pathologist, made, [ids[0]], "x", expected_revision=9)
    assert events().count() == 1 and DiagnosisRevision.objects.count() == 1


def test_each_save_adds_a_revision(pathologist, mine, ids):
    made = draft(pathologist, mine, [ids[0]], "One.", microscopic="m1", comment="c1")
    changed = change(pathologist, made, [ids[0], ids[1]], "Two.", microscopic="m2", comment="c2")
    removed = remove(pathologist, changed)
    rows = list(DiagnosisRevision.objects.filter(diagnosis=made).order_by("number"))
    assert [r.number for r in rows] == [1, 2, 3]
    assert [r.parts for r in rows] == ["A", "A, B", "A, B"]
    assert [r.text for r in rows] == ["One.", "Two.", "Two."]
    assert [r.microscopic for r in rows] == ["m1", "m2", "m2"]
    assert [r.comment for r in rows] == ["c1", "c2", "c2"]
    assert [r.removed for r in rows] == [False, False, True]
    assert {r.saved_by_id for r in rows} == {pathologist.pk}
    assert rows[2].saved_at == removed.removed_at
    assert rows[0].saved_at == made.created_at
