"""Only current work on the remaining parts participates in a release decision."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, F, Min
from django.test.utils import CaptureQueriesContext

from cases.models import Part
from cases.selectors import open_cases
from cases.tests.test_correction_services import cancel, correct_part, move
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from cytology.gynecology import record_history
from cytology.primary import primary_queue, primary_state, record_primary, review, screening_time
from histology.models import Slide
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done, recut, reject
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .primary_helpers import form, screen
from .rescreen_helpers import complete_review
from .screen_helpers import direct
from .test_gynecology_history import form as history_form
from .test_gynecology_history import gynecology_case as gynecology_case
from .test_primary import marked as marked
from .test_primary import offered as offered

pytestmark = pytest.mark.django_db


def test_empty_optional_answers_and_blockers_by_part(
    gynecology_case, offered, accessioner, screener, he, histotechnologist, reason
):
    case = gynecology_case
    pending = open_cases(screener).filter(primary_queue("gynecology"))
    assert pending.get() == case.pk
    assert set(primary_state(case.pk).blockers) == {"preparation", "slides"}
    assert not review(screener, case.pk).evidence
    record_history(**history_form(accessioner, case))
    assert primary_state(case.pk).blockers == ["slides"]
    first, second = case.parts.order_by("sequence")
    one = direct(screener, first, he, kind="smear")
    assert set(primary_state(case.pk).blockers) == {"slides", "unchecked"}
    done(histotechnologist, case, one)
    assert primary_state(case.pk).blockers == ["slides"]
    issue = raised(accessioner, case, reason, second)
    decided(accessioner, issue, "reject", reviewed_material=True)
    view = review(screener, case.pk)
    assert view.parts[1].rejected and not view.reasons and view.evidence
    saved = screen(screener, case, *offered)
    assert list(saved.adequacies) == [str(first.pk)] and not pending.exists()
    issue = raised(accessioner, case, reason, first)
    decided(accessioner, issue, "reject", reviewed_material=True, cancel=True)
    assert "no_parts" in primary_state(case.pk).blockers
    assert not review(screener, case.pk).evidence and not pending.exists()


def test_hold_steps_history_and_source_edits_never_restore_previous_coverage(
    marked, offered, screener, accessioner, reason
):
    case = marked
    initial = screen(screener, case, *offered)
    old = form(screener, case, action="void", reason="Old form.")
    part = case.parts.first()
    issue = raised(accessioner, case, reason, part)
    assert primary_state(case.pk).blockers == ["held"]
    assert not review(screener, case.pk).evidence
    decided(accessioner, issue)
    state = primary_state(case.pk)
    assert not state.covered and state.hold_sequence == initial.hold_sequence + 2
    with pytest.raises(ValidationError):
        record_primary(**old)
    second = screen(screener, case, *offered, reason="New reading after hold.")
    issue = raised(accessioner, case, reason, holding=False)
    assert primary_state(case.pk).covered
    decided(accessioner, issue)
    assert primary_state(case.pk).covered
    for value in ("Example supplied", ""):
        record_history(**history_form(accessioner, case), biopsy=value, reason="Updated answer.")
        assert not primary_state(case.pk).covered
    latest = screen(screener, case, *offered, reason="Updated history.")
    assert latest.previous == second and latest.history_id != initial.history_id
    correct_part(accessioner, case, part, site_text="Revised source")
    rows = Part.objects.filter(pk=part.pk)
    for invalid in ({"site_text": "Another source"}, {"revision": part.revision}):
        with pytest.raises(IntegrityError, match="part revision"), transaction.atomic():
            rows.update(**invalid)
    correct_part(accessioner, case, part, site_text=part.site_text)
    assert not primary_state(case.pk).covered
    rows.update(site_text="  ", revision=F("revision") + 1)
    assert "source" in primary_state(case.pk).blockers
    assert not review(screener, case.pk).evidence


def test_move_out_and_back_and_a_merge_on_either_side_invalidate_coverage(
    marked, offered, screener, supervisor, patient, duplicate, female
):
    from patients.services import create_patient

    case = marked
    first = screen(screener, case, *offered)
    move(supervisor, case, patient, duplicate)
    assert not primary_state(case.pk).covered
    move(supervisor, case, duplicate, patient)
    assert not primary_state(case.pk).covered
    second = screen(screener, case, *offered, reason="New reading after moves.")
    assert second.move_sequence > first.move_sequence
    merge(supervisor, patient, duplicate)
    assert not primary_state(case.pk).covered
    third = screen(screener, case, *offered, reason="Updated links.")
    assert third.merge_sequence > second.merge_sequence
    kept = create_patient(actor=supervisor, sex=female, family_name="Zzthirdexample")
    merge(supervisor, kept, patient)
    assert not primary_state(case.pk).covered
    latest = screen(screener, case, *offered, reason="New patient link.")
    first.refresh_from_db()
    assert first.patient_id == third.patient_id == patient.pk and latest.patient_id == kept.pk


def test_material_changes_order_replacement_and_closure(
    marked, offered, screener, histotechnologist, he, accessioner
):
    case = marked
    part = case.parts.order_by("sequence").first()
    first = screen(screener, case, *offered)
    extra = direct(screener, part, he, kind="smear")
    assert "unchecked" in primary_state(case.pk).blockers
    done(histotechnologist, case, extra)
    assert not primary_state(case.pk).covered
    reject(histotechnologist, case, extra, to_cut_again=False)
    # Even restoration of exactly the original active list cannot revive an old screen.
    assert not primary_state(case.pk).covered
    second = screen(screener, case, *offered, reason="Extra record excluded.")
    original = Slide.objects.get(part=part, number=1)
    reject(histotechnologist, case, original)
    assert "replacement" in primary_state(case.pk).blockers
    replacement = recut(histotechnologist, case, original, first=3)
    done(histotechnologist, case, replacement)
    assert not primary_state(case.pk).covered
    other = direct(screener, part, he, kind="smear")
    done(histotechnologist, case, other)
    saved = screen(screener, case, *offered, reason="New material.")
    view = review(screener, case.pk)
    assert view.current.pk == saved.pk and saved.previous == second
    assert [s.code for s in view.current.parts[0].slides] == ["A-3", "A-4"]
    assert view.history[-1].pk == first.pk
    assert view.history[-1].parts[0].slides[0].slide_id == original.pk
    Slide.objects.filter(pk=other.pk).update(revision=F("revision") + 1)
    assert not primary_state(case.pk).covered
    data = form(screener, case, *offered, reason="Reviewed revised material.")
    cancel(accessioner, case)
    closed = review(screener, case.pk)
    assert closed.head.pk == saved.pk and closed.route is None and not closed.evidence
    assert "closed" in primary_state(case.pk).blockers
    with pytest.raises(ValidationError) as error:
        record_primary(**data)
    assert error.value.code == "closed"


def test_dispatch_and_return_stale_open_forms_and_set_the_date_floor(
    marked, offered, screener, supervisor, outside, inside
):
    case = marked
    data = form(screener, case, *offered)
    item = Slide.objects.filter(part__case=case).first()
    sent = dispatch.send(**sending(supervisor, case, outside, item))
    state = primary_state(case.pk)
    assert state.blockers == ["away"] and state.dispatch_sequence == 1
    assert not review(screener, case.pk).evidence
    returned = returns.scan(**scanning(supervisor, sent, inside))
    state = primary_state(case.pk)
    assert state.return_sequence == 1 and not state.blockers
    with connection.cursor() as cursor:
        cursor.execute("SELECT reports_cytology_recorded_at(%s)", [case.pk])
        assert cursor.fetchone()[0] == returned.recorded_at
    with pytest.raises(ValidationError):
        record_primary(**data)
    original = screen(screener, case, *offered)
    assert original.recorded_at >= returned.recorded_at
    sent = dispatch.send(**sending(supervisor, case, outside, item))
    assert not primary_state(case.pk).covered
    returns.scan(**scanning(supervisor, sent, inside))
    assert review(screener, case.pk).current.pk == original.pk


def test_queues_do_not_duplicate_cases_or_issue_queries_per_row(
    marked, offered, screener, accessioner, accession_args, cyto_case, make_user
):
    rows = open_cases(screener)
    pending = rows.filter(primary_queue("gynecology"))
    for size in (1, 40):
        if size > 1:
            for _ in range(size - 1):
                accession_case(actor=accessioner, **accession_args(case_type=marked.case_type))
        with CaptureQueriesContext(connection) as queries:
            summary = pending.aggregate(total=Count("pk"), oldest=Min("received_at"))
        assert summary == {"total": size, "oldest": marked.received_at} and len(queries) == 1
    first = screen(screener, marked, *offered)
    assert pending.count() == 39
    complete_review(make_user, marked)
    with CaptureQueriesContext(connection) as queries:
        waiting = rows.filter(primary_queue("confirmation")).annotate(at=screening_time())
        summary = waiting.aggregate(total=Count("pk"), oldest=Min("at"))
    assert summary == {"total": 1, "oldest": first.recorded_at} and len(queries) == 1
    assert not waiting.filter(pk=cyto_case.pk).exists()
    for invalid in ("direct", "other"):
        with pytest.raises(ValueError):
            primary_queue(invalid)
