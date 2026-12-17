"""A signed-case result stays on its exact unissued completion."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from catalog.selectors import current_revision
from catalog.services import create_stain
from further_work import services as orders
from further_work.tests.test_domain import placement
from further_work.tests.test_domain_followup import change
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import grant_sign_out, sign
from signout import markers
from signout.marker_selectors import editor, outputs
from signout.models import MarkerResultRevision

from .test_marker_results import claim, frozen


def complete(user, order):
    change(user, order, "produce")
    change(user, order, "stain")
    return change(user, order, "check")


@pytest.fixture
def completed(slide_case, synthetic_pdf, supervisor, signer, histotechnologist):
    case, slide = slide_case
    target = sign(signer, case)
    marker = create_stain(actor=supervisor, code="EXISH", name="Second example", kind="ish")
    order = orders.place(
        **placement(
            case,
            slide,
            signer,
            kind=marker.kind,
            revision_id=current_revision(marker).pk,
            target_id=target.pk,
        )
    )
    return case, target, complete(histotechnologist, order)


def test_current_successor_and_issuance(completed, signer, pathologist, viewer_signer):
    case, target, event = completed
    stale = claim(signer, case, completion=event)
    assert editor(pathologist, case.pk, completion_id=event.pk) is None
    with pytest.raises(PermissionDenied):
        markers.save_result(**(stale | {"actor": pathologist}), narrative="No grant")
    second = amendment(viewer_signer, case, target)
    with pytest.raises(ValidationError) as denied:
        markers.save_result(**stale, narrative="Wrong target")
    assert denied.value.code == "changed"
    user = grant_sign_out(pathologist)
    reviewed = editor(user, case.pk, completion_id=event.pk)
    assert reviewed.target_id == second.pk and reviewed.target_number == second.number
    saved = markers.save_result(
        **claim(user, case, completion=event), narrative="Example follow-up"
    )
    assert saved.assignment_id is saved.slide_id is None
    assert saved.target_id == second.pk and saved.completion_id == event.pk
    assert saved.output == f"{case.number}-FWORK-1-1"
    assert not outputs(user, case.pk)
    assert not frozen(case).markers and frozen(case).revision == 0
    result = frozen(case, event)
    assert result.revision == 1 and result.markers[0]["output"] == saved.output
    assert result.markers[0]["kind"] == "ish"
    old = claim(user, case, completion=event)
    addendum(signer, case, second, completion_id=event.pk, results="Example supplement")
    assert editor(user, case.pk, completion_id=event.pk) is None
    with pytest.raises(ValidationError):
        markers.withdraw_result(**old, reason="Late withdrawal")
    assert frozen(case, event) == result
    assert MarkerResultRevision.objects.get() == saved


def test_invalidation_and_new_output_require_a_new_entry(completed, signer, histotechnologist):
    case, _, event = completed
    saved = markers.save_result(**claim(signer, case, completion=event), narrative="First output")
    stale = claim(signer, case, completion=event)
    change(signer, event.order, "invalidate", reason="New output requested.")
    assert editor(signer, case.pk, completion_id=event.pk) is None
    with pytest.raises(ValidationError):
        markers.withdraw_result(**stale, reason="No longer available")
    excluded = frozen(case, event)
    assert not excluded.markers and excluded.revision == saved.case_sequence
    replacement = complete(histotechnologist, event.order)
    assert replacement.output_number == event.output_number + 1
    assert frozen(case, replacement).revision == 0
    assert editor(signer, case.pk, completion_id=replacement.pk).row.history == ()
    new = markers.save_result(**claim(signer, case, completion=replacement), narrative="New output")
    assert new.number == 1 and new.case_sequence == 2 and new.previous_id is None
    assert frozen(case, replacement).markers[0]["narrative"] == new.narrative
    assert frozen(case, event) == excluded


def test_lost_capability_and_unrelated_output(completed, signer, drafted, pathologist):
    case, _, event = completed
    claim_before = claim(signer, case, completion=event)
    assert editor(signer, drafted.pk, completion_id=event.pk) is None
    assert editor(signer, case.pk, completion_id=event.pk, slide_id=event.order.block_id) is None
    for earlier in event.order.events.exclude(pk=event.pk):
        assert editor(signer, case.pk, completion_id=earlier.pk) is None
    grant_sign_out(pathologist)
    with pytest.raises(ValidationError):
        markers.save_result(**(claim_before | {"actor": pathologist}), narrative="Borrowed")
    signer.user_permissions.clear()
    assert editor(signer, case.pk, completion_id=event.pk) is None
    with pytest.raises(PermissionDenied):
        markers.save_result(**claim_before, narrative="Lost grant")
    assert not MarkerResultRevision.objects.exists()


def test_excluded_history_only_for_current_signers_on_one_unreported_order(
    completed, signer, viewer_signer, histotechnologist, pathologist, supervisor, drafted
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from signout.marker_selectors import excluded_completions

    case, target, event = completed
    order = event.order
    key = case.pk, order.pk
    first = markers.save_result(**claim(signer, case, completion=event), narrative="Earlier entry")
    assert not excluded_completions(signer, *key)
    change(signer, order, "invalidate", reason="First synthetic reason.")
    (old,) = excluded_completions(viewer_signer, *key)
    assert not old.may_edit and old.current is None and old.completion_id == event.pk
    assert old.output == first.output and old.history[0].pk == first.pk
    assert "First synthetic reason." in old.excluded
    with CaptureQueriesContext(connection) as queries:
        for denied in (pathologist, supervisor, histotechnologist):
            assert not excluded_completions(denied, *key)
        assert not excluded_completions(signer, drafted.pk, order.pk)
        assert not excluded_completions(signer, case.pk, order.pk + 100)
    assert all("signout_markerresultrevision" not in row["sql"] for row in queries)
    second = complete(histotechnologist, order)
    markers.save_result(**claim(signer, case, completion=second), narrative="Later entry")
    assert excluded_completions(signer, *key) == (old,)
    change(signer, order, "invalidate", reason="Second synthetic reason.")
    newest, earlier = excluded_completions(signer, *key)
    assert earlier == old and newest.completion_id == second.pk
    fresh = complete(histotechnologist, order)
    addendum(signer, case, target, completion_id=fresh.pk, results="Synthetic supplement.")
    assert not excluded_completions(viewer_signer, *key)
