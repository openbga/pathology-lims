"""Setup keeps client-visible amendment wording and its attributed history."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, ProgrammingError, connections, transaction
from django.urls import reverse

from catalog import services
from core.models import AuditEvent
from reports.models import AmendmentCategory, AmendmentCategoryRevision


@pytest.fixture
def category(keeper):
    return services.create_amendment_category(
        actor=keeper, code="demo-correction", name="Report information corrected"
    )


def category_history(category):
    return list(category.revisions.values_list("revision", "code", "name", "is_active"))


def events(category):
    return AuditEvent.objects.filter(
        object_type="reports.amendmentcategory", object_id=str(category.pk)
    ).order_by("occurred_at", "pk")


def test_amendment_setup_staff_reads_supervisors_and_admins_write(
    client, keeper, reader, portal_user, make_user, category
):
    listing = reverse("catalog:amendment-category-list")
    detail = reverse("catalog:amendment-category-detail", args=[category.pk])
    create = reverse("catalog:amendment-category-create")
    edit = reverse("catalog:amendment-category-edit", args=[category.pk])
    payload = {"code": " demo-wording ", "name": " Report wording corrected "}
    edit_payload = {"name": "Report amended", "expected_revision": 1, "reason": "Clarify."}

    client.force_login(portal_user)
    for url in (listing, detail, create, edit):
        assert client.get(url).status_code == 403
    assert client.post(create, payload).status_code == 403
    assert client.post(edit, edit_payload).status_code == 403

    client.force_login(reader)
    for url, control in ((listing, create), (detail, edit)):
        response = client.get(url)
        assert response.status_code == 200
        assert control.encode() not in response.content
    assert client.get(create).status_code == client.get(edit).status_code == 403
    assert client.post(create, payload).status_code == 403
    assert client.post(edit, edit_payload).status_code == 403
    with pytest.raises(PermissionDenied):
        services.create_amendment_category(actor=reader, **payload)
    with pytest.raises(PermissionDenied):
        services.update_amendment_category(actor=reader, category_id=category.pk, **edit_payload)

    admin = make_user("amendment-admin", "admin")
    client.force_login(admin)
    created = client.post(create, payload)
    assert created.status_code == 302
    new = AmendmentCategory.objects.get(code="DEMO-WORDING")
    assert created.url == reverse("catalog:amendment-category-detail", args=[new.pk])
    assert category_history(new) == [(1, "DEMO-WORDING", "Report wording corrected", True)]
    assert events(new).get(action="amendmentcategory.created").actor == admin

    client.force_login(keeper)
    form = client.get(edit).context["form"]
    assert form.fields["name"].help_text.startswith("Clients can see this wording.")
    assert not form.fields.get("code")
    assert client.post(edit, edit_payload).status_code == 302
    assert events(category).get(action="amendmentcategory.updated").actor == keeper


def test_rename_retire_restore_and_stale_form_keep_each_revision(client, keeper, category):
    client.force_login(keeper)
    listing = reverse("catalog:amendment-category-list")
    detail = reverse("catalog:amendment-category-detail", args=[category.pk])
    edit = reverse("catalog:amendment-category-edit", args=[category.pk])
    retired_name = "Accession details corrected"
    payload = {"name": retired_name, "expected_revision": 1}

    no_reason = client.post(edit, {**payload, "reason": "   "})
    assert no_reason.status_code == 200
    assert no_reason.context["form"].has_error("reason")
    assert events(category).count() == 1
    assert client.post(edit, {**payload, "reason": "Retire after replacing the wording."}).url == (
        detail
    )

    stale = client.post(
        edit,
        {**payload, "name": "An older edit", "is_active": "on", "reason": "Old form."},
    )
    assert stale.status_code == 200
    assert services.CHANGED[AmendmentCategory] in stale.context["form"].non_field_errors()
    assert stale.context["page_title"] == f"Edit {retired_name}"
    assert b"An older edit" in stale.content
    assert b"Retire after replacing the wording." in client.get(detail).content
    assert list(client.get(listing, {"active": "yes"}).context["page_obj"]) == []
    assert list(client.get(listing, {"active": "no"}).context["page_obj"]) == [category]
    assert list(client.get(listing, {"q": "demo-correction"}).context["page_obj"]) == [category]
    invalid = client.get(listing, {"active": "invalid"})
    assert invalid.context["filter_form"].has_error("active")
    assert invalid.context["filter_form"]["active"].label == "Status"
    assert b"These filters cannot be applied" in invalid.content
    assert list(invalid.context["page_obj"]) == []

    restored = client.post(
        edit, {**payload, "expected_revision": 2, "is_active": "on", "reason": "Use again."}
    )
    assert restored.url == detail
    assert category_history(category) == [
        (1, "DEMO-CORRECTION", "Report information corrected", True),
        (2, "DEMO-CORRECTION", retired_name, False),
        (3, "DEMO-CORRECTION", retired_name, True),
    ]
    creation, retirement, restoration = events(category)
    assert creation.after["name"] == "Report information corrected"
    assert retirement.before["is_active"] and not retirement.after["is_active"]
    assert retirement.reason == "Retire after replacing the wording."
    assert not restoration.before["is_active"] and restoration.after["is_active"]
    assert restoration.reason == "Use again."


def test_category_names_are_unique_when_active_and_codes_stay_unique(keeper, category):
    duplicate = category.name.upper()
    with pytest.raises(ValidationError, match="An active amendment category already has this name"):
        services.create_amendment_category(actor=keeper, code="SECOND", name=duplicate)

    retired = services.update_amendment_category(
        actor=keeper,
        category_id=category.pk,
        expected_revision=1,
        reason="Replace the category.",
        is_active=False,
    )
    with pytest.raises(ValidationError, match="already exists"):
        services.create_amendment_category(actor=keeper, code=category.code, name="New wording")
    services.create_amendment_category(actor=keeper, code="SECOND", name=duplicate)
    edit = {"actor": keeper, "category_id": category.pk, "expected_revision": 2, "reason": "Edit."}
    with pytest.raises(ValidationError, match="An active amendment category already has this name"):
        services.update_amendment_category(**edit, is_active=True)
    with pytest.raises(ValidationError, match=services.CODE_FIXED):
        services.update_amendment_category(**edit, code="NEW-CODE")
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        services.update_amendment_category(**edit, name=retired.name)
    assert events(category).count() == len(category_history(category)) == 2
    assert not AmendmentCategory.objects.get(pk=category.pk).is_active


def test_audit_failure_rolls_back_category_and_frozen_revision(keeper, category, monkeypatch):
    def failing_audit(**kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(services, "record_event", failing_audit)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        services.create_amendment_category(actor=keeper, code="FAILED", name="New wording")
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        services.update_amendment_category(
            actor=keeper, category_id=category.pk, expected_revision=1, reason="Edit.", name="New"
        )
    assert not AmendmentCategory.objects.filter(code="FAILED").exists()
    category.refresh_from_db()
    assert category.name == "Report information corrected" and category.revision == 1
    assert category_history(category) == [(1, category.code, category.name, True)]
    assert events(category).count() == 1


def test_database_keeps_category_code_and_revisions_frozen(category):
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentCategory.objects.filter(pk=category.pk).update(
            name="New wording", code="DIFFERENT", revision=2
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentCategory.objects.filter(pk=category.pk).update(name="New wording")
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        category.revisions.update(name="Rewritten history")
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        category.revisions.all().delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        AmendmentCategoryRevision.objects.create(
            category=category,
            revision=2,
            code=category.code,
            name="Invented revision",
            is_active=True,
        )
    assert category_history(category) == [(1, category.code, category.name, True)]


@pytest.mark.django_db(transaction=True)
def test_competing_category_edits_commit_one_revision_and_audit(category, keeper, make_user):
    other = make_user("other-keeper", "supervisor")
    barrier = Barrier(2)

    def edit(actor, wording):
        try:
            barrier.wait(timeout=10)
            changed = services.update_amendment_category(
                actor=actor,
                category_id=category.pk,
                expected_revision=1,
                name=wording,
                reason="Clarify the category.",
            )
            return changed.name
        except ValidationError as error:
            assert error.messages == [services.CHANGED[AmendmentCategory]]
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(edit, keeper, "First proposed name")
        second = executor.submit(edit, other, "Second proposed name")
        names = [first.result(timeout=30), second.result(timeout=30)]

    category.refresh_from_db()
    assert names.count(None) == 1 and category.name in names
    assert category_history(category) == [
        (1, category.code, "Report information corrected", True),
        (2, category.code, category.name, True),
    ]
    updated = events(category).get(action="amendmentcategory.updated")
    assert updated.after["name"] == category.name
    assert updated.actor == (keeper if names[0] else other)
