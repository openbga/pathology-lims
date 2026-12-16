"""Coding part sites and diagnoses (codes.coding): who may code what, the snapshot a code keeps
through later loads, removal with a reason, closed cases, and the database's rules. Synthetic data
only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.utils import InternalError

from codes import coding
from codes.models import CodedValue
from codes.selectors import case_coding, uncoded_diagnoses
from codes.services import load_concepts, update_code_system
from codes.tests.coding_fixtures import *  # noqa: F403
from codes.tests.coding_fixtures import concept, drafts_of, parts_of
from codes.tests.conftest import read
from core.models import AuditEvent
from signout.diagnosis import remove_diagnosis, save_diagnosis


def code_site(actor, case, part, system, code="X-1"):
    return coding.add_site_code(
        actor=actor, case_id=case.pk, part_id=part.pk, concept_id=concept(system, code).pk
    )


def code_draft(actor, case, draft, system, code="X-2", revision=None):
    return coding.add_diagnosis_code(
        actor=actor,
        case_id=case.pk,
        diagnosis_id=draft.pk,
        expected_revision=draft.revision if revision is None else revision,
        concept_id=concept(system, code).pk,
    )


# --- Part sites ---------------------------------------------------------------------------------


def test_a_site_code_keeps_what_was_chosen_through_later_loads(
    drafted, accessioner, supervisor, codes_loaded
):
    part = parts_of(drafted)[0]
    value = code_site(accessioner, drafted, part, codes_loaded)
    assert (value.system_name, value.system_address, value.version) == (
        "Invented site codes",
        "https://codes.example.invalid/sites",
        "v1",
    )
    assert (value.code, value.display, value.part_id, value.case_id) == (
        "X-1",
        "Invented site one",
        part.pk,
        drafted.pk,
    )
    assert value.added_by == accessioner and value.diagnosis_id is None
    event = AuditEvent.objects.get(action="codedvalue.added", object_id=str(value.pk))
    assert event.actor == accessioner
    assert event.after["code"] == "X-1" and event.after["target"] == "part A"

    # A later load changes X-1's text and retires it, and the code system is renamed: the value
    # keeps what it was chosen with.
    codes_loaded.refresh_from_db()
    load_concepts(
        actor=supervisor,
        system_id=codes_loaded.pk,
        expected_revision=codes_loaded.revision,
        version="v2",
        read=read("code,display\nX-2,Invented site two\nX-3,Invented site three, renamed\n"),
    )
    codes_loaded.refresh_from_db()
    update_code_system(
        actor=supervisor,
        system_id=codes_loaded.pk,
        expected_revision=codes_loaded.revision,
        reason="Clearer name",
        name="Invented site codes, renamed",
    )
    value.refresh_from_db()
    assert (value.system_name, value.version, value.code, value.display) == (
        "Invented site codes",
        "v1",
        "X-1",
        "Invented site one",
    )
    assert value.removed_at is None


@pytest.mark.parametrize("who", ["accessioner", "supervisor", "pathologist", "signer"])
def test_those_who_accession_and_pathologists_code_sites(request, drafted, codes_loaded, who):
    actor = request.getfixturevalue(who)
    value = code_site(actor, drafted, parts_of(drafted)[1], codes_loaded)
    assert value.added_by == actor


@pytest.mark.parametrize("who", ["histotechnologist", "assistant", "billing"])
def test_other_roles_do_not_code_sites(request, drafted, codes_loaded, who):
    with pytest.raises(PermissionDenied):
        code_site(request.getfixturevalue(who), drafted, parts_of(drafted)[0], codes_loaded)
    assert not CodedValue.objects.exists()


def test_only_active_concepts_of_active_code_systems_are_chosen(
    drafted, accessioner, supervisor, codes_loaded
):
    part = parts_of(drafted)[0]
    load_concepts(
        actor=supervisor,
        system_id=codes_loaded.pk,
        expected_revision=codes_loaded.revision,
        version="v2",
        read=read("code,display\nX-2,Invented site two\nX-3,Invented site three\n"),
    )
    with pytest.raises(ValidationError) as refused:
        code_site(accessioner, drafted, part, codes_loaded, "X-1")
    assert coding.NO_CONCEPT in refused.value.messages
    codes_loaded.refresh_from_db()
    update_code_system(
        actor=supervisor,
        system_id=codes_loaded.pk,
        expected_revision=codes_loaded.revision,
        reason="Retired",
        is_active=False,
    )
    with pytest.raises(ValidationError) as refused:
        code_site(accessioner, drafted, part, codes_loaded, "X-2")
    assert coding.NO_CONCEPT in refused.value.messages
    with pytest.raises(ValidationError):
        coding.add_site_code(
            actor=accessioner, case_id=drafted.pk, part_id=part.pk, concept_id=10**9
        )
    assert not CodedValue.objects.exists()


def test_a_site_holds_a_concept_once_at_a_time(drafted, accessioner, codes_loaded):
    part = parts_of(drafted)[0]
    first = code_site(accessioner, drafted, part, codes_loaded)
    with pytest.raises(ValidationError) as refused:
        code_site(accessioner, drafted, part, codes_loaded)
    assert coding.SITE_TWICE in refused.value.messages
    code_site(accessioner, drafted, part, codes_loaded, "X-2")  # another concept is fine
    coding.remove_code(
        actor=accessioner, case_id=drafted.pk, value_id=first.pk, reason="Wrong site chosen"
    )
    again = code_site(accessioner, drafted, part, codes_loaded)
    assert again.pk != first.pk


def test_a_part_of_another_case_is_refused(drafted, another_case, accessioner, codes_loaded):
    other_part = another_case.parts.get()
    with pytest.raises(ValidationError) as refused:
        code_site(accessioner, drafted, other_part, codes_loaded)
    assert coding.NOT_IN_CASE in refused.value.messages


# --- Diagnoses ----------------------------------------------------------------------------------


def test_the_cases_pathologist_codes_a_diagnosis_at_the_revision_shown(
    drafted, signer, codes_loaded
):
    draft = drafts_of(drafted)[0]
    value = code_draft(signer, drafted, draft, codes_loaded)
    assert (value.diagnosis_id, value.diagnosis_revision, value.part_id) == (draft.pk, 1, None)
    event = AuditEvent.objects.get(action="codedvalue.added", object_id=str(value.pk))
    assert event.after["target"] == f"diagnosis {draft.pk}"

    # The draft changes: a page drawn before refuses, and a code chosen now names revision 2.
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=draft.pk,
        expected_revision=1,
        parts=[parts_of(drafted)[0].pk],
        text="Compound melanocytic nevus, completely excised.",
    )
    with pytest.raises(ValidationError) as refused:
        code_draft(signer, drafted, draft, codes_loaded, "X-3", revision=1)
    assert refused.value.code == "moved"
    draft.refresh_from_db()
    later = code_draft(signer, drafted, draft, codes_loaded, "X-3")
    assert later.diagnosis_revision == 2


@pytest.mark.parametrize("who", ["pathologist", "supervisor", "assistant", "accessioner"])
def test_only_the_cases_pathologist_codes_its_diagnosis(request, drafted, codes_loaded, who):
    draft = drafts_of(drafted)[0]
    with pytest.raises((PermissionDenied, ValidationError)):
        code_draft(request.getfixturevalue(who), drafted, draft, codes_loaded)
    assert not CodedValue.objects.exists()


def test_a_removed_draft_or_a_draft_of_another_case_is_not_coded(
    drafted, signer, codes_loaded, another_case
):
    draft = drafts_of(drafted)[1]
    remove_diagnosis(actor=signer, case_id=drafted.pk, diagnosis_id=draft.pk, expected_revision=1)
    draft.refresh_from_db()
    with pytest.raises(ValidationError) as refused:
        code_draft(signer, drafted, draft, codes_loaded)
    assert coding.DRAFT_REMOVED in refused.value.messages
    with pytest.raises(ValidationError) as refused:
        coding.add_diagnosis_code(
            actor=signer,
            case_id=drafted.pk,
            diagnosis_id=10**9,
            expected_revision=1,
            concept_id=concept(codes_loaded, "X-1").pk,
        )
    assert coding.NO_DRAFT in refused.value.messages


def test_diagnosis_codes_are_read_by_draft_readers_only(
    drafted, signer, accessioner, histotechnologist, codes_loaded
):
    code_site(accessioner, drafted, parts_of(drafted)[0], codes_loaded)
    code_draft(signer, drafted, drafts_of(drafted)[0], codes_loaded)
    seen = case_coding(histotechnologist, drafted.pk, read_drafts=False)
    assert seen["drafts"] is None
    assert [len(row["codes"]) for row in seen["parts"]] == [1, 0]
    assert all("diagnosis" not in entry["title"] for entry in seen["history"])
    full = case_coding(signer, drafted.pk, read_drafts=True)
    assert [len(row["codes"]) for row in full["drafts"]] == [1, 0]
    assert len(full["history"]) == 2


# --- Removal ------------------------------------------------------------------------------------


def test_a_code_is_removed_with_a_reason_and_kept(
    drafted, accessioner, signer, histotechnologist, codes_loaded
):
    value = code_site(accessioner, drafted, parts_of(drafted)[0], codes_loaded)
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=accessioner, case_id=drafted.pk, value_id=value.pk, reason=" ")
    assert coding.REASON_REQUIRED in refused.value.messages
    with pytest.raises(PermissionDenied):
        coding.remove_code(
            actor=histotechnologist,
            case_id=drafted.pk,
            value_id=value.pk,
            reason="Not mine to remove",
        )
    coding.remove_code(
        actor=accessioner, case_id=drafted.pk, value_id=value.pk, reason="Wrong site chosen"
    )
    value.refresh_from_db()
    assert value.removed_by == accessioner and value.removal_reason == "Wrong site chosen"
    event = AuditEvent.objects.get(action="codedvalue.removed", object_id=str(value.pk))
    assert event.reason == "Wrong site chosen" and event.before["code"] == "X-1"
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=accessioner, case_id=drafted.pk, value_id=value.pk, reason="Again")
    assert refused.value.code == "removed"
    history = case_coding(signer, drafted.pk, read_drafts=True)["history"]
    assert [entry["title"] for entry in history] == [
        "X-1 added to part A site",
        "X-1 removed from part A site",
    ]
    assert history[1]["reason"] == "Wrong site chosen"


def test_a_diagnosis_code_is_removed_by_the_cases_pathologist_only(
    drafted, signer, pathologist, codes_loaded, another_case
):
    value = code_draft(signer, drafted, drafts_of(drafted)[0], codes_loaded)
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=pathologist, case_id=drafted.pk, value_id=value.pk, reason="No")
    assert refused.value.code == "not_yours"
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=signer, case_id=10**9, value_id=value.pk, reason="Wrong case")
    assert coding.NO_VALUE in refused.value.messages
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=signer, case_id=another_case.pk, value_id=value.pk, reason="No")
    assert coding.NO_VALUE in refused.value.messages
    coding.remove_code(actor=signer, case_id=drafted.pk, value_id=value.pk, reason="Too broad")
    assert CodedValue.objects.get(pk=value.pk).removed_by == signer


# --- Closed cases -------------------------------------------------------------------------------


def test_a_cancelled_case_takes_no_coding(drafted, accessioner, supervisor, codes_loaded):
    from cases.tests.issued import cancel_case

    value = code_site(accessioner, drafted, parts_of(drafted)[0], codes_loaded)
    cancel_case(actor=supervisor, case_id=drafted.pk, reason="Sent in error")
    with pytest.raises(ValidationError):
        code_site(accessioner, drafted, parts_of(drafted)[1], codes_loaded)
    with pytest.raises(ValidationError):
        coding.remove_code(actor=accessioner, case_id=drafted.pk, value_id=value.pk, reason="No")


def test_a_signed_out_case_keeps_its_codes_as_signed(
    drafted, signer, accessioner, codes_loaded, renderer
):
    from codes.tests.coding_fixtures import sign

    site = code_site(accessioner, drafted, parts_of(drafted)[0], codes_loaded)
    code_draft(signer, drafted, drafts_of(drafted)[0], codes_loaded)
    assert uncoded_diagnoses(signer).count() == 1  # part B's diagnosis
    sign(signer, drafted)
    assert uncoded_diagnoses(signer).count() == 0  # a signed-out case leaves the list
    with pytest.raises(ValidationError) as refused:
        code_site(accessioner, drafted, parts_of(drafted)[1], codes_loaded)
    assert coding.CLOSED in refused.value.messages
    with pytest.raises(ValidationError) as refused:
        code_draft(signer, drafted, drafts_of(drafted)[1], codes_loaded)
    assert coding.CLOSED in refused.value.messages
    with pytest.raises(ValidationError):
        coding.remove_code(actor=accessioner, case_id=drafted.pk, value_id=site.pk, reason="No")


# --- Uncoded diagnoses --------------------------------------------------------------------------


def test_uncoded_diagnoses_are_drafts_in_force_without_a_code_in_force(
    drafted, signer, histotechnologist, codes_loaded
):
    first, second = drafts_of(drafted)
    assert {row["pk"] for row in uncoded_diagnoses(signer)} == {first.pk, second.pk}
    value = code_draft(signer, drafted, first, codes_loaded)
    assert [row["pk"] for row in uncoded_diagnoses(signer)] == [second.pk]
    coding.remove_code(actor=signer, case_id=drafted.pk, value_id=value.pk, reason="Too broad")
    assert {row["pk"] for row in uncoded_diagnoses(signer)} == {first.pk, second.pk}
    remove_diagnosis(actor=signer, case_id=drafted.pk, diagnosis_id=second.pk, expected_revision=1)
    assert [row["pk"] for row in uncoded_diagnoses(signer)] == [first.pk]
    with pytest.raises(PermissionDenied):
        uncoded_diagnoses(histotechnologist)


# --- The database's rules -----------------------------------------------------------------------


def _refused(statement, params):
    with pytest.raises((IntegrityError, InternalError)), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(statement, params)


def test_the_database_keeps_coded_values(drafted, accessioner, another_case, codes_loaded):
    value = code_site(accessioner, drafted, parts_of(drafted)[0], codes_loaded)
    _refused("DELETE FROM codes_codedvalue WHERE id = %s", [value.pk])
    _refused("UPDATE codes_codedvalue SET display = 'Changed' WHERE id = %s", [value.pk])
    # A removal that changes something else as well is refused.
    _refused(
        "UPDATE codes_codedvalue SET removed_at = added_at, removed_by_id = added_by_id, "
        "removal_reason = 'Why', code = 'X-9' WHERE id = %s",
        [value.pk],
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE codes_codedvalue SET removed_at = added_at, removed_by_id = added_by_id, "
            "removal_reason = 'Why' WHERE id = %s",
            [value.pk],
        )
    # Removed once: never again, never restored.
    _refused(
        "UPDATE codes_codedvalue SET removal_reason = 'Another reason' WHERE id = %s", [value.pk]
    )
    _refused(
        "UPDATE codes_codedvalue SET removed_at = NULL, removed_by_id = NULL, "
        "removal_reason = '' WHERE id = %s",
        [value.pk],
    )
    # A value naming a part of another case, or a code its concept does not have, is refused.
    insert = (
        "INSERT INTO codes_codedvalue (case_id, part_id, concept_id, system_name, system_address, "
        "version, code, display, added_at, added_by_id, removal_reason) "
        "SELECT %s, %s, concept_id, system_name, system_address, version, %s, display, now(), "
        "added_by_id, '' FROM codes_codedvalue WHERE id = %s"
    )
    _refused(insert, [drafted.pk, another_case.parts.get().pk, "X-1", value.pk])
    _refused(insert, [drafted.pk, parts_of(drafted)[1].pk, "X-2", value.pk])
    with connection.cursor() as cursor:
        cursor.execute(insert, [drafted.pk, parts_of(drafted)[1].pk, "X-1", value.pk])
