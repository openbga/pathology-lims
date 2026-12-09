"""Grossing, adding blocks, correcting, withdrawing and photographs: roles, refusals, audit."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.tests.conftest import SAMPLES
from cases.status import status_of
from core.models import AuditEvent
from histology import usage
from histology.models import Block, Grossing
from histology.services import (
    add_blocks,
    add_photographs,
    correct_grossing,
    gross_part,
    withdraw_block,
)
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

DETAILS = {
    "description": "Received in formalin, a skin punch 4 mm.",
    "submission": "entire",
    "tissue_kept": False,
}


def gross(actor, case, part, **changes):
    args = {**DETAILS, "blocks": ["Bisected"], **changes}
    return gross_part(actor=actor, case_id=case.pk, part_id=part.pk, **args)


def nothing_saved():
    assert not Grossing.objects.exists() and not Block.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="grossing.").exists()
    assert not AuditEvent.objects.filter(action__startswith="block.").exists()


# --- gross_part ---------------------------------------------------------------------------------


def test_gross_part_records_everything_with_audit(assistant, case, parts):
    grossing, blocks = gross(
        assistant,
        case,
        parts[0],
        inking="Deep margin black",
        decalcification="Formic acid, 2 hours",
        tissue_kept=True,
        submission="representative",
        blocks=["Tip of ellipse", "Margin at 12 o'clock"],
    )
    grossing.refresh_from_db()
    assert grossing.part_id == parts[0].pk and grossing.grossed_by == assistant
    assert grossing.description == DETAILS["description"]
    assert grossing.submission == "representative" and grossing.tissue_kept is True
    assert grossing.inking == "Deep margin black"
    assert grossing.decalcification == "Formic acid, 2 hours"
    assert grossing.revision == 1
    assert [(b.number, b.content_note, b.created_by) for b in blocks] == [
        (1, "Tip of ellipse", assistant),
        (2, "Margin at 12 o'clock", assistant),
    ]
    recorded = AuditEvent.objects.get(action="grossing.recorded")
    assert recorded.actor == assistant and recorded.object_id == str(grossing.pk)
    assert recorded.after["description"] == DETAILS["description"]
    created = AuditEvent.objects.filter(action="block.created").order_by("occurred_at", "pk")
    assert created.count() == 2 and {e.actor_id for e in created} == {assistant.pk}
    assert {e.after["block"] for e in created} == {"A1", "A2"}


def test_audit_holds_no_patient_name(assistant, case, parts):
    gross(assistant, case, parts[0], blocks=["One", "Two"])
    dump = json.dumps(
        [[e.before, e.after, e.reason] for e in AuditEvent.objects.all()], default=str
    )
    assert "Zzcasefamily" not in dump and "Qqcasegiven" not in dump


def test_gross_part_without_blocks_when_not_submitted(assistant, case, parts):
    grossing, blocks = gross(assistant, case, parts[0], submission="none", blocks=[])
    assert grossing.submission == "none" and blocks == []


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"submission": "none", "blocks": ["Extra"]}, "not submitted"),
        ({"submission": "entire", "blocks": []}, "at least one"),
        ({"submission": "representative", "blocks": []}, "at least one"),
        ({"description": "   "}, "Write the gross description"),
        ({"blocks": ["Fine", "  "]}, "Say what the block holds"),
        ({"blocks": ["x" * 201]}, "200 characters"),
        ({"blocks": ["x"] * 201}, "at most 200"),
        ({"submission": "partial"}, "from the list"),
        ({"tissue_kept": "yes"}, "yes or no"),
        ({"tissue_kept": 1}, "yes or no"),
    ],
)
def test_gross_part_refusals_save_nothing(assistant, case, parts, changes, message):
    with pytest.raises(ValidationError, match=message):
        gross(assistant, case, parts[0], **changes)
    nothing_saved()


def test_exactly_200_blocks_with_200_characters_are_accepted(assistant, case, parts):
    _grossing, blocks = gross(assistant, case, parts[0], blocks=["x" * 200] * 200)
    assert [b.number for b in blocks] == list(range(1, 201))


def test_part_grossed_already_names_who(assistant, supervisor, case, parts):
    gross(assistant, case, parts[0])
    with pytest.raises(ValidationError, match="grossed by assistant"):
        gross(supervisor, case, parts[0], blocks=["Other"])
    assert Grossing.objects.count() == 1 and Block.objects.count() == 1


@pytest.mark.parametrize("kind", ["string", "bool", "instance"])
def test_ids_must_be_real_integers_or_the_right_model(assistant, case, parts, kind):
    bad = {"string": str(case.pk), "bool": True, "instance": parts[0]}[kind]
    with pytest.raises(ValidationError, match="Choose a record"):
        gross_part(actor=assistant, case_id=bad, part_id=parts[0].pk, **DETAILS, blocks=["A"])
    bad_part = {"string": str(parts[0].pk), "bool": True, "instance": case}[kind]
    with pytest.raises(ValidationError, match="Choose a record"):
        gross_part(actor=assistant, case_id=case.pk, part_id=bad_part, **DETAILS, blocks=["A"])
    nothing_saved()


def test_part_of_another_case_is_refused(assistant, accessioner, accession_args, case, parts):
    other = accession_case(actor=accessioner, **accession_args())
    foreign = other.parts.get()
    with pytest.raises(ValidationError, match="This part is not in this case."):
        gross(assistant, case, foreign)
    nothing_saved()


def test_case_that_does_not_exist_is_refused(assistant, case, parts):
    with pytest.raises(ValidationError, match="This case is not available."):
        gross_part(
            actor=assistant, case_id=case.pk + 1000, part_id=parts[0].pk, **DETAILS, blocks=["A"]
        )
    nothing_saved()


@pytest.mark.parametrize("role", ["pathologist", "pathologists_assistant", "supervisor", "admin"])
def test_grossing_roles_may_gross(make_user, case, parts, role):
    grossing, _blocks = gross(make_user(f"u-{role}", role), case, parts[0])
    assert grossing.pk


@pytest.mark.parametrize("role", ["histotechnologist", "client_services", "billing"])
def test_other_staff_roles_are_refused(make_user, case, parts, role):
    with pytest.raises(PermissionDenied):
        gross(make_user(f"u-{role}", role), case, parts[0])
    nothing_saved()


def test_portal_roleless_and_inactive_accounts_are_refused(make_user, clinic, case, parts):
    refused = [
        make_user("portal", client=clinic),
        make_user("no-role"),
        make_user("gone", "pathologist", is_active=False),
    ]
    for user in refused:
        with pytest.raises(PermissionDenied):
            gross(user, case, parts[0])
    nothing_saved()


def test_role_removed_after_the_object_was_loaded_is_refused(make_user, case, parts):
    user = make_user("fading", "pathologist")
    user.groups.clear()
    with pytest.raises(PermissionDenied):
        gross(User.objects.get(pk=user.pk), case, parts[0])
    nothing_saved()


# --- add_blocks ---------------------------------------------------------------------------------


def test_add_blocks_continues_numbering(assistant, case, parts, grossed):
    made = add_blocks(
        actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["a", "b"]
    )
    assert [b.number for b in made] == [3, 4]
    assert AuditEvent.objects.filter(action="block.created", after__block="A4").exists()


def test_add_blocks_refused_when_first_number_moved(assistant, case, parts, grossed):
    with pytest.raises(ValidationError, match="now A3"):
        add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=2, blocks=["a"]
        )
    with pytest.raises(ValidationError, match="now A3"):
        add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=4, blocks=["a"]
        )
    assert Block.objects.count() == 2


def test_add_blocks_needs_a_grossed_part(assistant, case, parts, grossed):
    with pytest.raises(ValidationError, match="has not been grossed"):
        add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[1].pk, first_number=1, blocks=["a"]
        )
    assert Block.objects.count() == 2


def test_add_blocks_refused_on_a_part_not_submitted(assistant, case, parts):
    gross(assistant, case, parts[0], submission="none", blocks=[])
    with pytest.raises(ValidationError, match="not submitted"):
        add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=1, blocks=["a"]
        )
    assert not Block.objects.exists()


def test_add_blocks_refuses_empty_and_wrong_role(
    assistant, histotechnologist, case, parts, grossed
):
    with pytest.raises(ValidationError, match="at least one"):
        add_blocks(actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=[])
    with pytest.raises(PermissionDenied):
        add_blocks(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=3,
            blocks=["a"],
        )
    assert Block.objects.count() == 2


def test_withdrawn_blocks_keep_their_numbers(assistant, case, parts, grossed):
    second = Block.objects.get(number=2)
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=second.pk, expected_revision=1, reason="Cut"
    )
    # Withdrawing the highest block must not free its number.
    first = Block.objects.get(number=1)
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=first.pk, expected_revision=1, reason="Cut"
    )
    made = add_blocks(
        actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["new"]
    )
    assert made[0].number == 3
    with pytest.raises(ValidationError, match="now A4"):
        add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["x"]
        )
    assert sorted(Block.objects.values_list("number", flat=True)) == [1, 2, 3]


# --- correct_grossing ---------------------------------------------------------------------------

CORRECTED = {
    "description": "Received in formalin, a skin punch 5 mm.",
    "submission": "entire",
    "tissue_kept": True,
    "inking": "Blue",
    "decalcification": "",
}


def correct(actor, case, part, grossing, **changes):
    args = {"expected_revision": grossing.revision, "reason": "Measured again", **CORRECTED}
    args.update(changes)
    return correct_grossing(actor=actor, case_id=case.pk, part_id=part.pk, **args)


def test_correct_grossing(assistant, supervisor, case, parts, grossed):
    original = (grossed.grossed_by_id, grossed.grossed_at)
    updated = correct(supervisor, case, parts[0], grossed)
    updated.refresh_from_db()
    assert updated.revision == 2 and updated.description == CORRECTED["description"]
    assert updated.tissue_kept is True and updated.inking == "Blue"
    assert (updated.grossed_by_id, updated.grossed_at) == original
    event = AuditEvent.objects.get(action="grossing.corrected")
    assert event.actor == supervisor and event.reason == "Measured again"
    assert event.before["description"] == DETAILS["description"]
    assert event.after["description"] == CORRECTED["description"]
    assert event.before["tissue_kept"] is False and event.after["tissue_kept"] is True


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"expected_revision": 5}, "changed by someone else"),
        ({"reason": "  "}, "Give the reason"),
        (
            {
                "description": DETAILS["description"],
                "tissue_kept": False,
                "inking": "",
                "decalcification": "",
            },
            "Nothing was changed",
        ),
        ({"description": " "}, "Write the gross description"),
    ],
)
def test_correct_grossing_refusals(assistant, case, parts, grossed, changes, message):
    with pytest.raises(ValidationError, match=message):
        correct(assistant, case, parts[0], grossed, **changes)
    grossed.refresh_from_db()
    assert grossed.revision == 1 and grossed.description == DETAILS["description"]
    assert not AuditEvent.objects.filter(action="grossing.corrected").exists()


def test_correct_grossing_needs_every_field(assistant, case, parts, grossed):
    with pytest.raises(ValidationError, match="every detail"):
        correct_grossing(
            actor=assistant,
            case_id=case.pk,
            part_id=parts[0].pk,
            expected_revision=1,
            reason="Why",
            description="Only this",
        )
    with pytest.raises(ValidationError, match="Unknown"):
        correct(assistant, case, parts[0], grossed, bogus="x")


def test_correct_grossing_refused_for_wrong_role_and_ungrossed_part(
    assistant, histotechnologist, case, parts, grossed
):
    with pytest.raises(PermissionDenied):
        correct(histotechnologist, case, parts[0], grossed)
    with pytest.raises(ValidationError, match="has not been grossed"):
        correct(assistant, case, parts[1], grossed)


def test_not_submitted_needs_all_blocks_withdrawn(assistant, case, parts, grossed):
    with pytest.raises(ValidationError, match="has blocks"):
        correct(assistant, case, parts[0], grossed, submission="none", tissue_kept=False)
    grossed.refresh_from_db()
    assert grossed.submission == "entire" and grossed.revision == 1
    for block in Block.objects.all():
        withdraw_block(
            actor=assistant, case_id=case.pk, block_id=block.pk, expected_revision=1, reason="x"
        )
    updated = correct(assistant, case, parts[0], grossed, submission="none", tissue_kept=False)
    assert updated.submission == "none"


# --- withdraw_block -----------------------------------------------------------------------------


def withdraw(actor, case, block, **changes):
    args = {"expected_revision": block.revision, "reason": "Cut in error"}
    args.update(changes)
    return withdraw_block(actor=actor, case_id=case.pk, block_id=block.pk, **args)


def test_withdraw_block(assistant, supervisor, case, grossed):
    block = Block.objects.get(number=2)
    done = withdraw(supervisor, case, block)
    done.refresh_from_db()
    assert done.withdrawn_at and done.withdrawn_by == supervisor and done.revision == 2
    assert done.withdrawn_reason == "Cut in error" and done.number == 2
    event = AuditEvent.objects.get(action="block.withdrawn")
    assert event.actor == supervisor and event.reason == "Cut in error"
    assert event.before["withdrawn_at"] is None and event.after["withdrawn_at"]
    assert event.after["block"] == "A2"


def test_withdraw_refusals(
    assistant, histotechnologist, accessioner, accession_args, case, grossed
):
    block = Block.objects.get(number=1)
    with pytest.raises(ValidationError, match="changed by someone else"):
        withdraw(assistant, case, block, expected_revision=7)
    with pytest.raises(ValidationError, match="Give the reason"):
        withdraw(assistant, case, block, reason=" ")
    with pytest.raises(PermissionDenied):
        withdraw(histotechnologist, case, block)
    other = accession_case(actor=accessioner, **accession_args())
    with pytest.raises(ValidationError, match="not in this case"):
        withdraw_block(
            actor=assistant, case_id=other.pk, block_id=block.pk, expected_revision=1, reason="x"
        )
    with pytest.raises(ValidationError, match="not in this case"):
        withdraw_block(
            actor=assistant,
            case_id=case.pk,
            block_id=block.pk + 1000,
            expected_revision=1,
            reason="x",
        )
    block.refresh_from_db()
    assert block.withdrawn_at is None and block.revision == 1
    withdraw(assistant, case, block)
    block.refresh_from_db()
    with pytest.raises(ValidationError, match="withdrawn already"):
        withdraw(assistant, case, block)
    assert AuditEvent.objects.filter(action="block.withdrawn").count() == 1


def test_block_in_use_cannot_be_withdrawn(assistant, case, grossed):
    block = Block.objects.get(number=1)
    check = lambda ids: {i for i in ids if i == block.pk}  # noqa: E731
    usage.register_block_use(check)
    try:
        with pytest.raises(ValidationError, match="cannot be withdrawn"):
            withdraw(assistant, case, block)
        # Another block is not held by the check.
        withdraw(assistant, case, Block.objects.get(number=2))
    finally:
        usage.CHECKS.remove(check)
    block.refresh_from_db()
    assert block.withdrawn_at is None


# --- add_photographs ----------------------------------------------------------------------------


def photo(name="Sensitive-name.png"):
    return inspect_bytes(name, SAMPLES["photo.png"])


def test_add_photographs_uses_neutral_names(assistant, case, parts, grossed):
    added = add_photographs(actor=assistant, case_id=case.pk, part_id=parts[0].pk, files=[photo()])
    assert len(added) == 1
    stored = Attachment.objects.get()
    assert stored.owner_type == "histology.grossing" and stored.owner_id == str(grossed.pk)
    assert stored.original_name == "gross-A.png"
    assert "Sensitive" not in stored.original_name


def test_add_photographs_refusals(assistant, histotechnologist, make_user, case, parts, grossed):
    with pytest.raises(ValidationError, match="has not been grossed"):
        add_photographs(actor=assistant, case_id=case.pk, part_id=parts[1].pk, files=[photo()])
    with pytest.raises(ValidationError, match="at least one file"):
        add_photographs(actor=assistant, case_id=case.pk, part_id=parts[0].pk, files=[])
    for user in (make_user("no-role"), histotechnologist):
        with pytest.raises(PermissionDenied):
            add_photographs(actor=user, case_id=case.pk, part_id=parts[0].pk, files=[photo()])
    assert not Attachment.objects.exists()


# --- status -------------------------------------------------------------------------------------


def test_case_status_follows_the_grossing_of_every_part(assistant, case, parts):
    assert status_of(assistant, case) == "accessioned"
    gross(assistant, case, parts[0])
    assert status_of(assistant, case) == "at_grossing"
    gross(assistant, case, parts[1], submission="none", blocks=[])
    assert status_of(assistant, case) == "in_histology"
