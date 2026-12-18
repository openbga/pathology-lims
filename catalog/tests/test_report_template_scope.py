"""Review the exact reference revisions and hold all of them before a new use."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from catalog import report_templates as templates
from catalog import services
from catalog.models import Procedure, ReportTemplate

from .test_gynecology_settings_concurrency import after_wait
from .test_report_template_services import edit, fields, latest, published_fields, retire
from .test_report_template_services import template as template

pytestmark = pytest.mark.django_db


def offered(case_type, procedure=None):
    return set(
        templates.offered_template_revisions(
            case_type.pk, getattr(procedure, "pk", None)
        ).values_list("template_id", flat=True)
    )


def test_match_exact_case_types_and_optional_procedures_across_the_entire_reviewed_scope(
    keeper, surgical, punch, template
):
    other = services.create_case_type(
        actor=keeper, code="SECOND", name="Another type", kind=surgical.kind, prefix="Q"
    )
    second = services.create_procedure(actor=keeper, code="SECOND", name="Another procedure")
    outside = services.create_procedure(actor=keeper, code="OUT", name="Unrelated")
    restricted = templates.create_template(
        actor=keeper,
        **fields(
            surgical,
            code="SOME",
            name="Selected shapes",
            case_types={other.pk: other.revision, surgical.pk: surgical.revision},
            procedures={second.pk: second.revision, punch.pk: punch.revision},
        ),
    )
    saved = templates.current_template(restricted)
    frozen = templates.frozen_template(saved)
    assert [row.id for row in frozen.case_types] == [surgical.pk, other.pk]
    assert [row.id for row in frozen.procedures] == [punch.pk, second.pk]
    assert offered(surgical) == offered(surgical, outside) == {template.pk}
    assert offered(surgical, punch) == offered(surgical, second) == {template.pk, restricted.pk}
    assert offered(other, punch) == offered(other, second) == {restricted.pk}
    assert offered(other) == offered(other, outside) == set()
    with pytest.raises(ValidationError, match="selection changed"):
        templates.hold_template_revision(saved.pk, case_type_id=other.pk)
    with CaptureQueriesContext(connection) as queries:
        assert (
            templates.hold_template_revision(
                saved.pk, case_type_id=other.pk, procedure_id=second.pk
            )
            == saved
        )
    locks = [row["sql"] for row in queries if "FOR SHARE" in row["sql"]]
    assert len(locks) == 3
    for sql, table in zip(locks, ("casetype", "procedure", "reporttemplate"), strict=True):
        assert f'FROM "catalog_{table}"' in sql and 'ORDER BY "id" FOR SHARE' in sql

    # A change to any reference in this version requires review, even when another matched.
    renamed = services.update_procedure(
        actor=keeper, procedure_id=second.pk, expected_revision=1, reason="New label", name="Later"
    )
    assert offered(surgical, punch) == {template.pk}
    assert templates.template_summaries().get(pk=restricted.pk).scope_current is False
    with pytest.raises(ValidationError, match="selection changed"):
        templates.hold_template_revision(saved.pk, case_type_id=surgical.pk, procedure_id=punch.pk)
    with pytest.raises(ValidationError, match="list changed"):
        edit(keeper, restricted, name="New")
    reviewed = edit(
        keeper, restricted, procedures={renamed.pk: renamed.revision, punch.pk: punch.revision}
    )
    assert offered(other, punch) == {restricted.pk}
    assert templates.template_summaries().get(pk=reviewed.pk).scope_current is True
    with pytest.raises(ValidationError, match="selection changed"):
        templates.hold_template_revision(saved.pk, case_type_id=other.pk, procedure_id=punch.pk)
    assert templates.frozen_template(saved) == frozen
    assert latest(reviewed).procedures[-1].name == "Later"
    assert frozen.procedures[-1].name == "Another procedure"


def test_stale_scope_may_be_retired_but_needs_a_new_review_to_restore(
    keeper, template, surgical, django_assert_num_queries
):
    original = templates.current_template(template)
    frozen = latest(template)
    retired_type = services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=surgical.revision,
        reason="Retire",
        is_active=False,
    )
    assert templates.template_summaries().get().scope_current is False
    assert offered(surgical) == set()
    with pytest.raises(ValidationError, match="list changed"):
        edit(keeper, template, name="New", case_types={surgical.pk: retired_type.revision})
    retired = retire(keeper, template)
    assert latest(retired).case_types == frozen.case_types
    restored_type = services.update_case_type(
        actor=keeper,
        case_type_id=surgical.pk,
        expected_revision=retired_type.revision,
        reason="Restore",
        is_active=True,
        name="New label",
    )
    with pytest.raises(ValidationError, match="list changed"):
        edit(keeper, retired)
    with pytest.raises(ValidationError, match="list changed"):
        templates.preview_template(
            actor=keeper,
            template_id=retired.pk,
            expected_revision=retired.revision,
            **published_fields(frozen),
        )
    assert offered(surgical) == set()
    reviewed = edit(keeper, retired, case_types={surgical.pk: restored_type.revision})
    assert offered(surgical) == {template.pk}
    assert latest(reviewed).case_types[0].name == "New label"
    with django_assert_num_queries(0):
        assert templates.frozen_template(original) == frozen
    with pytest.raises(ValidationError, match="selection changed"):
        templates.hold_template_revision(original.pk, case_type_id=surgical.pk)


def test_references_require_exact_positive_integer_evidence_and_bounded_sets(
    keeper, surgical, punch
):
    for values in (
        {"case_types": {}},
        {"case_types": []},
        {"procedures": None},
        {"case_types": {surgical.pk: 2}},
        {"procedures": {punch.pk: 2}},
        {"procedures": {punch.pk + 1: 1}},
    ):
        with pytest.raises(ValidationError):
            templates.create_template(actor=keeper, **fields(surgical, **values))
    for bad in (False, True, 0, -1, None, 1.0, "1", 2**63):
        for key, rev in ((bad, 1), (surgical.pk, bad)):
            with pytest.raises(ValidationError):
                templates.preview_template(actor=keeper, **fields(surgical, case_types={key: rev}))
        assert not templates.offered_template_revisions(bad).exists()
        if bad is not None:
            assert not templates.offered_template_revisions(surgical.pk, bad).exists()
        with pytest.raises(ValidationError):
            templates.hold_template_revision(bad, case_type_id=surgical.pk)
    assert not ReportTemplate.objects.exists()
    extra = Procedure.objects.bulk_create(
        [Procedure(code=f"P{n}", name=f"Paper {n}") for n in range(199)]
    )
    choices = {row.pk: row.revision for row in extra}
    all_choices = {**choices, punch.pk: punch.revision}
    with pytest.raises(ValidationError, match="at most 200"):
        templates.create_template(actor=keeper, **fields(surgical, procedures=all_choices))
    created = templates.create_template(actor=keeper, **fields(surgical, procedures=choices))
    assert len(latest(created).procedures) == 199
    assert offered(surgical, extra[-1]) == {created.pk}


def test_summary_and_offer_queries_do_not_grow_with_the_page(
    keeper, surgical, django_assert_num_queries
):
    for n in range(105):
        templates.create_template(
            actor=keeper,
            **fields(
                surgical,
                code=f"EX{n}",
                name=f"Paper {n}",
                sections=[templates.Section("Paper", [templates.Item("Size", "text", True)])],
            ),
        )
    for size in (25, 100):
        with django_assert_num_queries(1):
            page = list(templates.template_summaries()[:size])
            assert len(page) == size and all(row.scope_current for row in page)
        with django_assert_num_queries(1):
            choices = list(templates.offered_template_revisions(surgical.pk)[:size])
            assert len(choices) == size
            assert all(templates.frozen_template(row).sections for row in choices)


@pytest.mark.django_db(transaction=True)
def test_waiting_selection_and_edit_recheck_the_reviewed_rows(keeper, surgical, punch):
    selected = templates.create_template(
        actor=keeper, **fields(surgical, procedures={punch.pk: punch.revision})
    )
    revision = templates.current_template(selected)
    with pytest.raises(RuntimeError, match="transaction"):
        templates.hold_template_revision(
            revision.pk, case_type_id=surgical.pk, procedure_id=punch.pk
        )

    def change_procedure():
        return services.update_procedure(
            actor=keeper,
            procedure_id=punch.pk,
            expected_revision=1,
            reason="Retire",
            is_active=False,
        )

    def hold():
        return templates.hold_template_revision(
            revision.pk, case_type_id=surgical.pk, procedure_id=punch.pk
        )

    with pytest.raises(ValidationError, match="selection changed"):
        after_wait(change_procedure, hold)
    assert selected.revisions.count() == 1
    unrestricted = templates.create_template(
        actor=keeper, **fields(surgical, code="SECOND", name="Second template")
    )
    base = templates.current_template(unrestricted)
    with pytest.raises(ValidationError, match="selection changed"):
        after_wait(
            lambda: retire(keeper, unrestricted),
            lambda: templates.hold_template_revision(base.pk, case_type_id=surgical.pk),
        )
    with pytest.raises(ValidationError, match="list changed"):
        after_wait(
            lambda: services.update_case_type(
                actor=keeper,
                case_type_id=surgical.pk,
                expected_revision=surgical.revision,
                reason="Rename",
                name="Revised",
            ),
            lambda: edit(keeper, selected, name="Too late", procedures={}),
        )
    with pytest.raises(PermissionDenied):
        after_wait(keeper.groups.clear, lambda: retire(keeper, selected))
    assert selected.revisions.count() == 1
