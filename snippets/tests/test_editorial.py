from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor

from catalog.models import Procedure
from core.models import AuditEvent
from snippets.models import Scope, Snippet, SnippetRevision, Target
from snippets.selectors import editor_snippets
from snippets.services import create_snippet, retire_snippet, update_snippet

pytestmark = pytest.mark.django_db


def personal(person, code="NOTE", target=Target.COMMENT, text="Personal example."):
    return create_snippet(person, scope=Scope.PERSONAL, code=code, target=target, text=text)


def shared(person, code="NOTE", target=Target.COMMENT, text="Shared example.", procedure_id=None):
    return create_snippet(
        person, scope=Scope.SHARED, code=code, target=target, text=text, procedure_id=procedure_id
    )


def audit(snippet):
    return AuditEvent.objects.filter(object_type="snippets.snippet", object_id=str(snippet.pk))


def test_editor_visibility_collisions_and_matches(pathologist, supervisor, make_user, portal_user):
    first = Procedure.objects.create(code="DEMO-A", name="Invented procedure A")
    other = Procedure.objects.create(code="DEMO-B", name="Invented procedure B")
    wrong = Procedure.objects.create(code="DEMO-C", name="Invented procedure C")
    own = personal(pathologist, " note ", Target.GROSS)
    someone_else = make_user("snippet-other", "pathologist", "supervisor")
    personal(someone_else, "NOTE", Target.GROSS, "Another person's example.")
    personal(someone_else, "SECRET", Target.GROSS, "Another person's other example.")
    shared(supervisor, "note", Target.GROSS)
    scoped = shared(supervisor, "NOTE", Target.GROSS, "First example.", first.pk)
    shared(supervisor, "NOTE", Target.GROSS, "Second example.", other.pk)
    shared(supervisor, "NOTE", Target.DIAGNOSIS, "Different field.")
    assistant = make_user("snippet-assistant", "pathologists_assistant")

    for actor, procedure, expected in (
        (pathologist, first, "Personal example."),
        (someone_else, first, "Another person's example."),
        (assistant, first, "First example."),
        (supervisor, other, "Second example."),
        (assistant, wrong, "Shared example."),
        (assistant, None, "Shared example."),
    ):
        offered = editor_snippets(
            actor, (Target.GROSS,), procedure_id=procedure.pk if procedure else None
        )
        assert offered[Target.GROSS]["NOTE"] == expected
        assert ("SECRET" in offered[Target.GROSS]) == (actor == someone_else)

    assert not editor_snippets(assistant, (Target.DIAGNOSIS,))
    assert not editor_snippets(portal_user, tuple(Target))
    assert editor_snippets(pathologist, (Target.DIAGNOSIS,)) == {
        Target.DIAGNOSIS: {"NOTE": "Different field."}
    }
    retire_snippet(pathologist, snippet_id=own.pk, expected_revision=1, reason="Use shared text.")
    assert editor_snippets(pathologist, (Target.GROSS,), procedure_id=first.pk)[Target.GROSS] == {
        "NOTE": "First example."
    }
    Procedure.objects.filter(pk=first.pk).update(is_active=False)
    assert editor_snippets(assistant, (Target.GROSS,), procedure_id=first.pk)[Target.GROSS] == {
        "NOTE": "First example."
    }
    retire_snippet(
        supervisor, snippet_id=scoped.pk, expected_revision=1, reason="Use general text."
    )
    assert editor_snippets(assistant, (Target.GROSS,), procedure_id=first.pk)[Target.GROSS] == {
        "NOTE": "Shared example."
    }
    with pytest.raises(ValidationError, match="active procedure"):
        shared(supervisor, "NEW", Target.GROSS, procedure_id=first.pk)


def test_combined_roles_do_not_open_another_owners_snippets(pathologist, supervisor, make_user):
    admin = make_user("snippet-admin", "admin")
    with pytest.raises(PermissionDenied):
        personal(admin)
    admin_shared = shared(admin)
    admin.groups.add(Group.objects.get(name="pathologist"))
    admin_private = personal(admin)
    colleague_private = personal(pathologist)
    with pytest.raises(Snippet.DoesNotExist):
        update_snippet(
            admin,
            snippet_id=colleague_private.pk,
            expected_revision=1,
            text="Edit.",
            reason="Test.",
        )
    with pytest.raises(Snippet.DoesNotExist):
        retire_snippet(supervisor, snippet_id=admin_private.pk, expected_revision=1, reason="Test.")
    admin.groups.remove(Group.objects.get(name="pathologist"))
    with pytest.raises(Snippet.DoesNotExist):
        retire_snippet(admin, snippet_id=admin_private.pk, expected_revision=1, reason="Test.")
    assert retire_snippet(admin, snippet_id=admin_shared.pk, expected_revision=1, reason="Test.")
    with pytest.raises(PermissionDenied):
        shared(pathologist)


@pytest.mark.parametrize("bad", ["ß", "İ", "ＦＯＯ", "a_b", "123", "x" * 25, "/NOTE", "x y"])
def test_code_accepts_ascii_identity_only(pathologist, bad):
    with pytest.raises(ValidationError, match="1 to 24 characters"):
        personal(pathologist, bad)
    assert not Snippet.objects.exists()


def test_changes_keep_attribution_and_are_stale_safe(pathologist):
    snippet = personal(pathologist, "wording", text="Original\r\nplain text.")
    assert snippet.code == "WORDING"
    renamed = update_snippet(
        pathologist,
        snippet_id=snippet.pk,
        expected_revision=1,
        text="New wording.",
        reason="private reason",
    )
    with pytest.raises(ValidationError, match="changed after"):
        update_snippet(
            pathologist,
            snippet_id=snippet.pk,
            expected_revision=1,
            text="Out of date.",
            reason="Test.",
        )
    with pytest.raises(ValidationError, match="Change the text"):
        update_snippet(
            pathologist,
            snippet_id=snippet.pk,
            expected_revision=2,
            text=renamed.text,
            reason="Test.",
        )
    retire_snippet(pathologist, snippet_id=snippet.pk, expected_revision=2, reason="End example.")
    with pytest.raises(ValidationError, match="already used"):
        personal(pathologist, "WORDING")
    with pytest.raises(ValidationError, match="is retired"):
        update_snippet(
            pathologist,
            snippet_id=snippet.pk,
            expected_revision=3,
            text="Bring it back.",
            reason="Test.",
        )
    assert list(
        snippet.revisions.order_by("sequence").values_list("text", "reason", "retired")
    ) == [
        ("Original\nplain text.", "", False),
        ("New wording.", "private reason", False),
        ("New wording.", "End example.", True),
    ]
    assert set(snippet.revisions.values_list("recorded_by_id", flat=True)) == {pathologist.pk}
    assert list(
        audit(snippet)
        .order_by("after__sequence")
        .values_list("action", "actor_id", "reason", "after")
    ) == [
        ("snippet.created", pathologist.pk, "", {"sequence": 1, "retired": False}),
        ("snippet.updated", pathologist.pk, "", {"sequence": 2, "retired": False}),
        ("snippet.retired", pathologist.pk, "", {"sequence": 3, "retired": True}),
    ]


def test_failed_audit_rolls_back_the_change(pathologist, monkeypatch):
    snippet = personal(pathologist)

    def fail(**kwargs):
        raise RuntimeError("Synthetic audit failure.")

    monkeypatch.setattr("snippets.services.record_event", fail)
    with pytest.raises(RuntimeError, match="audit failure"):
        update_snippet(
            pathologist, snippet_id=snippet.pk, expected_revision=1, text="Update.", reason="Test."
        )
    assert snippet.revisions.count() == 1


def test_database_rules_protect_identity_scope_and_history(pathologist, supervisor):
    snippet = personal(pathologist)
    first = snippet.revisions.get()
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        Snippet.objects.filter(pk=snippet.pk).update(code="OTHER")
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        SnippetRevision.objects.filter(pk=first.pk).update(text="Different.")
    with pytest.raises(DatabaseError, match="cannot be changed"), transaction.atomic():
        first.delete()
    with pytest.raises(DatabaseError, match="by its owner"), transaction.atomic():
        snippet.revisions.create(
            sequence=2, text="Different.", recorded_by=supervisor, reason="Test."
        )
    with pytest.raises(DatabaseError, match="next revision number"), transaction.atomic():
        snippet.revisions.create(
            sequence=3, text="Wrong sequence.", recorded_by=pathologist, reason="Test."
        )
    with pytest.raises(DatabaseError, match="first revision together"), transaction.atomic():
        Snippet.objects.create(code="NO-REVISION", target=Target.GROSS)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS snippets_first_revision_is_present IMMEDIATE")
    with pytest.raises(DatabaseError, match="snip_code_canonical"), transaction.atomic():
        Snippet.objects.create(code="lower-case", target=Target.GROSS)
    retire_snippet(pathologist, snippet_id=snippet.pk, expected_revision=1, reason="Test.")
    with pytest.raises(DatabaseError, match="active text snippet"), transaction.atomic():
        snippet.revisions.create(
            sequence=3, text="Revived.", recorded_by=pathologist, reason="Test."
        )


@pytest.mark.django_db(transaction=True)
def test_real_migration_can_reverse_empty_and_refuses_with_saved_snippets(pathologist):
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    existing_procedure = Procedure.objects.create(code="OLD-DEMO", name="Existing procedure")
    try:
        MigrationExecutor(connection).migrate([("snippets", None)])
        assert "snippets_snippet" not in connection.introspection.table_names()
        MigrationExecutor(connection).migrate(latest)
        assert Procedure.objects.get(pk=existing_procedure.pk).code == "OLD-DEMO"
        assert pathologist.groups.filter(name="pathologist").exists()
        personal(pathologist)
        with pytest.raises(DatabaseError, match="Text snippet history exists"):
            MigrationExecutor(connection).migrate([("snippets", None)])
        applied = MigrationExecutor(connection).loader.applied_migrations
        assert ("snippets", "0002_editorial_history") in applied
        assert Snippet.objects.count() == 1
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["create", "edit"])
def test_simultaneous_writes_keep_one_winner(pathologist, operation):
    start = Barrier(2)
    snippet = personal(pathologist) if operation == "edit" else None

    def attempt(text):
        try:
            start.wait(timeout=10)
            if snippet is None:
                personal(pathologist, text=text)
            else:
                update_snippet(
                    pathologist,
                    snippet_id=snippet.pk,
                    expected_revision=1,
                    text=text,
                    reason="Test.",
                )
        except ValidationError as error:
            return error.messages[0]
        finally:
            connections.close_all()
        return "saved"

    with ThreadPoolExecutor(max_workers=2) as workers:
        jobs = [workers.submit(attempt, text) for text in ("Entry A.", "Entry B.")]
        results = [job.result(timeout=25) for job in jobs]

    assert results.count("saved") == 1
    expected = "already used" if operation == "create" else "changed after"
    assert any(expected in result for result in results)
    saved = Snippet.objects.get()
    assert saved.revisions.count() == audit(saved).count() == (1 if snippet is None else 2)
