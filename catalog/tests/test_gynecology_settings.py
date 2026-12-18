"""The laboratory supplies all choices and grants, with attributed decisions."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY, has_capability
from catalog import gynecology, services
from catalog.models import (
    GynecologyAuthority,
    GynecologyChoice,
    GynecologyChoiceRevision,
    GynecologyKind,
)
from core.audit import snapshot
from core.models import AuditEvent
from reports.gynecology import choice as report_choice

pytestmark = pytest.mark.django_db


def create(actor, **values):
    return gynecology.create_choice(
        actor=actor,
        **{
            "kind": GynecologyKind.INTERPRETATION,
            "code": " demo-a ",
            "wording": " Example wording A ",
            **values,
        },
    )


def edit(actor, choice, *, reason="Example edit", **changes):
    return gynecology.update_choice(
        actor=actor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason=reason,
        **changes,
    )


def decide(actor, subject, revision=0, granted=True, reason="Example decision"):
    return gynecology.decide_authority(
        actor=actor, user_id=subject.pk, expected_revision=revision, granted=granted, reason=reason
    )


@pytest.fixture
def subject(make_user):
    return make_user("example-author", "cytotechnologist")


def test_empty_setup_and_independent_explicit_supervision(keeper, subject, make_user, portal_user):
    for kind in GynecologyKind:
        assert not gynecology.offered(kind).exists()
    assert not GynecologyChoice.objects.exists()
    assert not GynecologyAuthority.objects.exists()
    assert gynecology.authority_for(subject.pk, lock=True) is None
    role = SUPERVISE_CYTOLOGY_CAPABILITY
    grant = Permission.objects.get(
        content_type__app_label="accounts", content_type__model="user", codename=role
    )
    assert grant.name == "Can supervise cytology"
    assert not grant.group_set.exists() and not grant.user_set.exists()
    doctor = make_user("example-doctor", "pathologist")
    admin = make_user("example-admin", "admin", is_superuser=True)
    for account in (keeper, subject, doctor, admin):
        assert not has_capability(account, role)
    doctor.user_permissions.add(grant)
    assert has_capability(doctor, role)
    CapabilityEnd.objects.create(
        user=doctor, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    assert not has_capability(doctor, role)
    group = doctor.groups.get()
    group.permissions.add(grant)
    portal_user.groups.add(group)
    assert has_capability(doctor, role) and not has_capability(portal_user, role)
    group.permissions.remove(grant)
    assert not has_capability(doctor, role)


def test_exact_choice_revision_and_current_release_settings(keeper, make_user):
    admin = make_user("example-admin", "admin")
    choice = create(keeper, is_negative=True)
    first = choice.revisions.get()
    assert (first.code, first.wording, first.position, first.sequence) == (
        "DEMO-A",
        "Example wording A",
        0,
        1,
    )
    assert first.is_active and first.is_negative and not first.allow_release
    assert first.audit_event.after == snapshot(choice)
    assert first.audit_event.before == {}
    adequate = create(keeper, kind=GynecologyKind.ADEQUACY).revisions.get()
    assert list(gynecology.offered("adequacy")) == [adequate]
    assert list(gynecology.offered("interpretation")) == [first]
    assert not adequate.is_negative and not adequate.allow_release
    with CaptureQueriesContext(connection) as queries:
        selected = gynecology.hold_choices([adequate.pk, first.pk, adequate.pk])
    assert selected == {first.pk: first, adequate.pk: adequate}
    locks = [q["sql"] for q in queries if "FOR SHARE" in q["sql"]]
    assert len(locks) == 1 and 'ORDER BY "id" FOR SHARE' in locks[0]
    changed = edit(admin, choice, allow_release=True, reason="  Example expansion  ")
    latest = changed.revisions.get(sequence=2)
    assert latest.allow_release and not first.allow_release
    assert latest.audit_event.before == first.audit_event.after
    assert latest.audit_event.after == snapshot(changed)
    assert latest.created_by == latest.audit_event.actor == admin
    assert latest.created_at == latest.audit_event.occurred_at
    assert latest.reason == latest.audit_event.reason == "Example expansion"
    with pytest.raises(ValidationError, match="selection changed"):
        gynecology.hold_choices([first.pk])
    assert gynecology.hold_choices([first.pk], compatible=True)[first.pk] == latest
    reordered = edit(keeper, changed, position=7, allow_release=False)
    head = reordered.revisions.get(sequence=3)
    assert not head.allow_release
    assert gynecology.hold_choices([first.pk, latest.pk], compatible=True) == {
        first.pk: head,
        latest.pk: head,
    }
    other = create(keeper, code="B", wording="Example B", position=6).revisions.get()
    assert list(gynecology.offered("interpretation")) == [other, head]


def test_personal_grant_and_withdrawal_preserve_history_after_role_loss(keeper, subject, make_user):
    admin = make_user("example-admin", "admin")
    assert list(gynecology.candidates(admin)) == [subject]
    first = decide(keeper, subject)
    assert first.previous_id is None and first.sequence == 1 and first.granted
    assert first.audit_event.object_id == str(first.pk)
    assert first.audit_event.after == {
        "user_id": subject.pk,
        "sequence": 1,
        "previous_id": None,
        "granted": True,
    }
    assert first.audit_event.before == {}
    assert not has_capability(subject, SUPERVISE_CYTOLOGY_CAPABILITY)
    with pytest.raises(ValidationError, match="already"):
        decide(keeper, subject, revision=1)
    with pytest.raises(ValidationError, match="decision changed"):
        decide(keeper, subject, revision=0, granted=False)
    role = subject.groups.get()
    subject.groups.remove(role)
    User.objects.filter(pk=subject.pk).update(is_active=False)
    assert not gynecology.candidates(keeper).exists()
    assert gynecology.authority_for(subject.pk) == first
    second = decide(admin, subject, revision=1, granted=False, reason="  Example withdrawal  ")
    assert second.sequence == 2 and not second.granted and second.previous == first
    assert second.audit_event.before == first.audit_event.after
    assert second.created_at == second.audit_event.occurred_at
    assert second.created_by == second.audit_event.actor == admin
    assert second.reason == second.audit_event.reason == "Example withdrawal"
    assert gynecology.authority_for(subject.pk, lock=True) == second
    with pytest.raises(ValidationError, match="active cytotechnologist"):
        decide(keeper, subject, revision=2)
    User.objects.filter(pk=subject.pk).update(is_active=True)
    subject.groups.add(role)
    assert not gynecology.authority_for(subject.pk).granted
    third = decide(keeper, subject, revision=2)
    assert third.previous == second and third.granted and third.sequence == 3
    assert gynecology.authority_for(subject.pk) == third


@pytest.mark.parametrize(
    "change",
    [
        {"is_active": False},
        {"wording": "Other wording"},
        {"is_negative": True},
        {"requires_correlation": True},
        {"is_unsatisfactory": False},
        {"is_unsatisfactory": True},
    ],
)
def test_retired_renamed_or_reclassified_choice_needs_reselection_even_when_restored(
    keeper, change
):
    choice = create(keeper)
    changed = edit(keeper, choice, **change)
    restored = edit(keeper, changed, **{name: getattr(choice, name) for name in change})
    head = restored.revisions.get(sequence=3)
    assert list(gynecology.offered(choice.kind)) == [head]
    assert gynecology.hold_choices([head.pk]) == {head.pk: head}
    for revision in choice.revisions.filter(sequence__lt=3):
        for compatible in (False, True):
            with pytest.raises(ValidationError) as refused:
                gynecology.hold_choices([revision.pk], compatible=compatible)
            assert refused.value.code == "changed"


def test_unsatisfactory_preserves_all_three_values_and_an_omitted_edit(keeper):
    choice = create(keeper, wording="Unsatisfactory")
    first = choice.revisions.get()
    assert choice.is_unsatisfactory is first.is_unsatisfactory is None
    assert first.audit_event.before == {}
    assert first.audit_event.after["is_unsatisfactory"] is None
    no = edit(keeper, choice, is_unsatisfactory=False)
    moved = edit(keeper, no, position=3)
    no_revision = no.revisions.get(sequence=2)
    head = moved.revisions.get(sequence=3)
    assert gynecology.hold_choices([no_revision.pk], compatible=True) == {no_revision.pk: head}
    yes = edit(keeper, moved, is_unsatisfactory=True)
    with pytest.raises(ValidationError, match="selection changed"):
        gynecology.hold_choices([head.pk], compatible=True)
    with pytest.raises(ValidationError, match="changed"):
        edit(keeper, moved, is_unsatisfactory=None)
    with pytest.raises(ValidationError, match="change|Change"):
        edit(keeper, yes, is_unsatisfactory=True)
    with pytest.raises(ValidationError):
        edit(keeper, yes, is_unsatisfactory=None, reason=" ")
    cleared = edit(keeper, yes, is_unsatisfactory=None)
    history = cleared.revisions.select_related("audit_event").order_by("sequence")
    assert [row.is_unsatisfactory for row in history] == [None, False, False, True, None]
    prior = {}
    for row, saved in zip(history, (choice, no, moved, yes, cleared), strict=True):
        assert row.audit_event.before == prior
        assert row.audit_event.after == snapshot(saved)
        assert row.is_unsatisfactory is saved.is_unsatisfactory
        assert "is_unsatisfactory" not in report_choice(row)
        prior = row.audit_event.after


@pytest.mark.parametrize("status", [None, False])
@pytest.mark.parametrize(
    "flags", [{"is_negative": True, "allow_release": True}, {"requires_correlation": True}]
)
def test_a_negative_or_flagged_interpretation_can_be_unclassified_or_no(keeper, status, flags):
    choice = create(keeper, is_unsatisfactory=status, **flags)
    assert choice.revisions.get().is_unsatisfactory is status
    with pytest.raises(ValidationError, match="Unsatisfactory"):
        edit(keeper, choice, is_unsatisfactory=True)
    assert choice.revisions.count() == 1


def test_unsatisfactory_rejects_untyped_values_on_create_and_edit(keeper):
    choice = create(keeper, is_unsatisfactory=True)
    for value in (0, 1, "", "yes", "false", []):
        with pytest.raises(ValidationError, match="Unclassified, Yes or No"):
            create(keeper, is_unsatisfactory=value)
        with pytest.raises(ValidationError, match="Unclassified, Yes or No"):
            edit(keeper, choice, is_unsatisfactory=value)
    assert choice.revisions.count() == 1


def test_correlation_uses_the_saved_revision_and_never_changes_report_facts(keeper, subject):
    decision = decide(keeper, subject)
    choice = create(keeper, requires_correlation=True)
    selected = choice.revisions.get()
    frozen = report_choice(selected)
    assert "requires_correlation" not in frozen
    assert selected.requires_correlation and selected.audit_event.after == snapshot(choice)
    moved = edit(keeper, choice, position=1)
    head = moved.revisions.get(sequence=2)
    assert gynecology.hold_choices([selected.pk], compatible=True) == {selected.pk: head}
    assert head.requires_correlation
    changed = edit(keeper, moved, requires_correlation=False)
    restored = edit(keeper, changed, requires_correlation=True)
    assert list(
        restored.revisions.order_by("sequence").values_list("requires_correlation", flat=True)
    ) == [True, True, False, True]
    for row in restored.revisions.filter(sequence__lt=4):
        with pytest.raises(ValidationError, match="selection changed"):
            gynecology.hold_choices([row.pk], compatible=True)
    retired = edit(keeper, restored, is_active=False)
    assert retired.requires_correlation and not gynecology.offered(choice.kind).exists()
    selected.refresh_from_db()
    assert selected.requires_correlation and report_choice(selected) == frozen
    assert gynecology.authority_for(subject.pk) == decision
    assert not has_capability(subject, SUPERVISE_CYTOLOGY_CAPABILITY)


def test_correlation_is_explicit_and_cannot_overlap_negative_or_release(keeper):
    choice = create(keeper, wording="High-grade or malignant")
    assert not choice.requires_correlation and not choice.revisions.get().requires_correlation
    for change in (
        {"requires_correlation": "true"},
        {"requires_correlation": 1},
        {"requires_correlation": True, "reason": " "},
        {"requires_correlation": True, "is_negative": True},
        {"requires_correlation": True, "allow_release": True},
        {"requires_correlation": True, "is_negative": True, "allow_release": True},
    ):
        with pytest.raises(ValidationError):
            edit(keeper, choice, **change)
    assert choice.revisions.count() == 1
    marked = edit(keeper, choice, requires_correlation=True)
    revision = marked.revisions.get(sequence=2)
    assert revision.audit_event.before == snapshot(choice)
    assert revision.audit_event.after == snapshot(marked)
    assert revision.created_by == keeper and revision.reason == "Example edit"
    with pytest.raises(ValidationError, match="changed"):
        edit(keeper, choice, position=9)
    with pytest.raises(ValidationError, match="high-grade"):
        edit(keeper, marked, is_negative=True, allow_release=True)
    assert choice.revisions.count() == 2


def test_flags_never_inferred_and_only_explicit_negative_interpretations_allow_release(keeper):
    invalid = (
        {"kind": "unknown"},
        {"kind": "adequacy", "is_negative": True},
        {"kind": "adequacy", "allow_release": True, "is_negative": True},
        {"kind": "adequacy", "requires_correlation": True},
        {"kind": "adequacy", "is_unsatisfactory": False},
        {"kind": "adequacy", "is_unsatisfactory": True},
        {"is_unsatisfactory": True, "requires_correlation": True},
        {"is_unsatisfactory": True, "is_negative": True},
        {"is_unsatisfactory": True, "is_negative": True, "allow_release": True},
        {"requires_correlation": True, "is_negative": True},
        {"requires_correlation": True, "allow_release": True},
        {"requires_correlation": "false"},
        {"allow_release": True},
        {"allow_release": "false"},
        {"is_negative": 1},
        {"code": "two words"},
        {"position": False},
        {"position": 1000},
        {"wording": "   "},
        {"wording": "Unprintable 🧪"},
        {"wording": "Nul\x00"},
        {"wording": "Bad\ud800"},
        {"wording": "X" * 241},
    )
    for values in invalid:
        with pytest.raises(ValidationError):
            create(keeper, **values)
    assert not GynecologyChoice.objects.exists()
    choice = create(keeper, wording="Negative")
    assert not choice.is_negative and not choice.allow_release
    changed = edit(keeper, choice, is_negative=True, allow_release=True)
    with pytest.raises(ValidationError, match="negative interpretation"):
        edit(keeper, changed, is_negative=False)
    assert choice.revisions.count() == 2


def test_codes_and_lists_are_fixed_and_retired_wording_can_be_reused(keeper):
    choice = create(keeper)
    for change in (
        {"kind": "adequacy"},
        {"code": "NEW"},
        {"wording": choice.wording},
        {"position": 2, "reason": " "},
        {"position": True},
        {"is_active": 1},
    ):
        with pytest.raises(ValidationError):
            edit(keeper, choice, **change)
    with pytest.raises(ValidationError, match="already has that wording"):
        create(keeper, code="OTHER", wording=choice.wording.upper())
    retired = edit(keeper, choice, is_active=False)
    assert not gynecology.offered(choice.kind).exists()
    with pytest.raises(ValidationError, match="changed"):
        edit(keeper, choice, position=2)
    with pytest.raises(ValidationError, match="already contains that code"):
        create(keeper, wording="New wording")
    create(keeper, code="NEW", wording=choice.wording.upper())
    with pytest.raises(ValidationError, match="already has that wording"):
        edit(keeper, retired, is_active=True)
    assert choice.revisions.count() == 2


def test_non_keeper_revoked_and_client_accounts_cannot_manage_settings(
    keeper, reader, portal_user, subject, make_user
):
    choice = create(keeper)
    admin = make_user("old-admin", "admin")
    superuser = make_user("site-user", is_superuser=True)
    portal_user.groups.add(keeper.groups.get())
    User.objects.filter(pk=admin.pk).update(is_active=False)
    keeper.groups.clear()
    for actor in (reader, portal_user, subject, keeper, admin, superuser):
        with pytest.raises(PermissionDenied):
            gynecology.candidates(actor)
        with pytest.raises(PermissionDenied):
            create(actor, code="NEW")
        with pytest.raises(PermissionDenied):
            edit(actor, choice, position=4)
        with pytest.raises(PermissionDenied):
            edit(actor, choice, requires_correlation=True)
        with pytest.raises(PermissionDenied):
            edit(actor, choice, is_unsatisfactory=False)
        with pytest.raises(PermissionDenied):
            decide(actor, subject)
    assert not GynecologyAuthority.objects.exists()
    assert choice.revisions.count() == 1


def test_direct_active_internal_membership_and_an_explicit_first_grant_are_required(
    keeper, make_user, portal_user, subject
):
    admin = make_user("admin-user", "admin", is_superuser=True)
    inactive = make_user("inactive-user", "cytotechnologist", is_active=False)
    removed = make_user("former-user", "cytotechnologist")
    removed.groups.clear()
    portal_user.groups.add(subject.groups.get())
    assert list(gynecology.candidates(keeper)) == [subject]
    for person in (admin, keeper, inactive, removed, portal_user):
        with pytest.raises(ValidationError, match="active cytotechnologist"):
            decide(keeper, person)
    for fields in ({"revision": False}, {"granted": 1}, {"granted": False}, {"reason": " "}):
        with pytest.raises(ValidationError):
            decide(keeper, subject, **fields)
    assert not GynecologyAuthority.objects.exists()
    for value in (0, -1, True, 1.0, "1", None, 2**63):
        with pytest.raises(ValidationError):
            gynecology.authority_for(value)
        with pytest.raises(ValidationError):
            gynecology.hold_choices([value])
    with pytest.raises(ValidationError):
        gynecology.hold_choices([999999], compatible=True)


def test_audit_and_revision_failures_roll_back_the_whole_change(keeper, subject, monkeypatch):
    choice = create(keeper)
    first = decide(keeper, subject)
    before = AuditEvent.objects.count()

    def fail(*args, **kwargs):
        raise RuntimeError("Example failure")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        patch.setattr(gynecology, "record_event", fail)
        with pytest.raises(RuntimeError, match="Example failure"):
            edit(keeper, choice, position=9)
        with pytest.raises(RuntimeError, match="Example failure"):
            decide(keeper, subject, revision=1, granted=False)
    with monkeypatch.context() as patch:
        patch.setattr(GynecologyChoiceRevision.objects, "create", fail)
        patch.setattr(GynecologyAuthority, "save", fail)
        with pytest.raises(RuntimeError, match="Example failure"):
            edit(keeper, choice, is_active=False)
        with pytest.raises(RuntimeError, match="Example failure"):
            decide(keeper, subject, revision=1, granted=False)
    choice.refresh_from_db()
    assert (choice.is_active, choice.revision, choice.position) == (True, 1, 0)
    assert choice.revisions.count() == 1
    assert gynecology.authority_for(subject.pk) == first
    assert AuditEvent.objects.count() == before
