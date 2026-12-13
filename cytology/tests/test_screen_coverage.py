"""The same case predicates serve review, release and the one-row-per-case queue."""

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from cases.selectors import open_cases
from cytology import coverage
from cytology.parts import part_records, record_part
from cytology.screening import preparations, record_screening
from histology.models import SendBack
from histology.services import withdraw_block
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, recut, reject
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .screen_helpers import block, details, direct, form, rows, screen
from .screen_helpers import checked_direct as checked_direct

pytestmark = pytest.mark.django_db


def states(user, case):
    return (
        open_cases(user)
        .annotate(
            workflow=coverage.workflow(),
            started=coverage.in_histology(),
            pending=coverage.pending_screening(),
            complete=coverage.material_complete(),
            current=coverage.screenings_current(),
            ready=coverage.ready_for_review(),
        )
        .values_list("workflow", "started", "pending", "complete", "current", "ready")
        .get(pk=case.pk)
    )


def test_physical_completion_screening_and_handoff_are_distinct(
    screener, cyto_case, cyto_parts, he, histotechnologist, supervisor, accessioner, accession_args
):
    user, case, tech = screener, cyto_case, histotechnologist
    ordinary = accession_case(actor=accessioner, **accession_args())
    assert states(user, ordinary) == (False,) * 6
    assert states(user, case) == (True, False, False, False, False, False)
    a = direct(user, cyto_parts[0], he, kind="liquid_based")
    assert states(user, case) == (True, True, True, False, False, False)
    first = rows(user, case)["A-1"]
    assert first.blocked and first.pending and not first.evidence and len(first.reasons) == 2
    assert first.kind == "liquid_based"
    done(tech, case, a)
    details(user, cyto_parts[0])
    screen(user, case)
    # No active preparation on B yet, so no unscreened preparation, but incomplete.
    assert states(user, case) == (True, True, False, False, False, False)
    b = block(user, cyto_parts[1])
    assert rows(user, case)["B1"].blocked
    cut(tech, case, b, kind="unstained")
    assert states(user, case) == (True, True, True, False, False, False)
    slides = cut(tech, case, b, count=2)
    done(tech, case, *slides)
    record_part(
        actor=user,
        case_id=case.pk,
        part_id=cyto_parts[1].pk,
        volume="12.30",
        evidence=part_records(user, case.pk)[1].evidence,
    )
    assert states(user, case) == (True, True, True, True, False, False)
    b1 = rows(user, case)["B1"]
    assert b1.pending and b1.blocked and not b1.evidence
    assert "adequacy" in b1.reasons[0]
    details(user, cyto_parts[1], reason="Added the missing detail.")
    row = rows(user, case)["B1"]
    assert row.kind == "cell_block" and row.content_note == b.content_note
    assert not row.blocked and row.slide_count == 2
    assert [s.code for s in row.slides] == ["B1-2", "B1-3"]
    assert open_cases(user).filter(coverage.pending_screening()).count() == 1
    record = screen(user, case, "B1")
    assert set(record.slides.values_list("slide_id", flat=True)) == {s.pk for s in slides}
    assert states(user, case) == (True, True, False, True, True, True)
    # The protocol of the histology writer is integrated separately. Set its
    # actual open/closed history here to test the two predicates independently.
    handoff = SendBack.objects.create(case=case, sent_by=supervisor, reason="Additional work.")
    assert states(user, case) == (True, True, False, True, True, False)
    screen(user, case, "B1", action="void", reason="Previously entered in error.")
    assert states(user, case) == (True, True, True, True, False, False)
    old = form(user, case, "B1", reason="New record after void.")
    SendBack.objects.filter(pk=handoff.pk).update(resolved_at=timezone.now(), resolved_by=tech)
    with pytest.raises(ValidationError):
        record_screening(**old)
    screen(user, case, "B1", reason="New record after void.")
    assert states(user, case) == (True, True, False, True, True, True)


def test_exact_block_roster_is_immutable_and_freshness_tracks_real_contributors(
    screener, cyto_case, cyto_parts, he, histotechnologist
):
    user, case, tech = screener, cyto_case, histotechnologist
    first = cyto_parts[0]
    details(user, first)
    target = block(user, first)
    a, b = cut(tech, case, target, count=2)
    done(tech, case, a, b)
    b.refresh_from_db()
    checked_revision = b.revision
    original = screen(user, case, "A1")
    old = form(user, case, "A1", action="correct", notes="A change.", reason="Correction.")
    extra = cut(tech, case, target)[0]
    row = rows(user, case)["A1"]
    assert row.pending and row.blocked and row.changed
    assert not row.evidence and "checks" in row.reasons[0]
    done(tech, case, extra)
    row = rows(user, case)["A1"]
    assert row.pending and row.changed and row.evidence and not row.blocked
    assert row.slide_count == 3 and row.history[0].slide_count == 2
    reject(tech, case, extra, to_cut_again=False)
    # Actual coverage restored. An old submission still cannot be replayed.
    assert rows(user, case)["A1"].current.pk == original.pk
    with pytest.raises(ValidationError) as refused:
        record_screening(**old)
    assert refused.value.code == "stale"
    reject(tech, case, b)
    row = rows(user, case)["A1"]
    assert row.changed and row.blocked and row.pending and not row.current
    assert "replacement" in row.reasons[0] and row.slide_count == 1
    replacement = recut(tech, case, b)
    assert rows(user, case)["A1"].blocked
    done(tech, case, replacement)
    row = rows(user, case)["A1"]
    assert row.pending and not row.blocked and row.changed and row.slide_count == 2
    prior = row.history[0].slides
    assert [s.slide_id for s in prior] == [a.pk, b.pk]
    b.refresh_from_db()
    assert prior[1].revision == checked_revision < b.revision
    assert [s.slide_id for s in row.slides] == [a.pk, replacement.pk]
    latest = screen(user, case, "A1", reason="Replacement reviewed.")
    assert latest.previous_id == original.pk
    assert rows(user, case)["A1"].current.slides == row.slides
    reject(tech, case, a, to_cut_again=False)
    assert rows(user, case)["A1"].pending
    assert list(original.slides.order_by("slide_id").values_list("slide_id", flat=True)) == [
        a.pk,
        b.pk,
    ]


def test_direct_replacement_is_distinct_and_excluded_material_remains_in_history(
    screener,
    cyto_case,
    cyto_parts,
    he,
    histotechnologist,
    checked_direct,
    accessioner,
    reason,
    supervisor,
):
    user, case, tech = screener, cyto_case, histotechnologist
    first = screen(user, case)
    stale = form(user, case, action="void", reason="Prior record.")
    b = block(user, cyto_parts[1])
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=b.pk,
        expected_revision=b.revision,
        reason="Duplicate.",
    )
    assert not rows(user, case)["B1"].active
    issue = raised(accessioner, case, reason, cyto_parts[1])
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert states(user, case) == (True, True, False, True, True, True)
    another = direct(user, cyto_parts[0], he, kind="smear")
    done(tech, case, another)
    screen(user, case, "A-2")
    reject(tech, case, checked_direct)
    # A-2 is fully covered. A-1 is inactive but still owes a replacement.
    assert states(user, case) == (True, True, False, False, False, False)
    historical = rows(user, case)["A-1"]
    assert historical.head.pk == first.pk and not historical.active and not historical.pending
    assert not historical.current and not historical.evidence
    with pytest.raises(ValidationError):
        record_screening(**stale)
    new = recut(tech, case, checked_direct)
    assert states(user, case) == (True, True, True, False, False, False)
    done(tech, case, new)
    assert states(user, case) == (True, True, True, True, False, False)
    replacement = screen(user, case, "A-3")
    assert replacement.previous_id is None and replacement.slide_id == new.pk
    assert states(user, case) == (True, True, False, True, True, True)


def test_rejected_part_no_longer_counts_but_its_work_is_readable(
    screener, cyto_case, cyto_parts, checked_direct, accessioner, reason
):
    user, case = screener, cyto_case
    record = screen(user, case)
    previous = form(user, case, action="void", reason="Former submission.")
    issue = raised(accessioner, case, reason, cyto_parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    row = rows(user, case)["A-1"]
    assert not row.active and row.status == "Part rejected" and row.head.pk == record.pk
    assert not row.evidence and not row.current and not row.pending
    assert states(user, case) == (True, False, False, False, False, False)
    with pytest.raises(ValidationError):
        record_screening(**previous)


@pytest.mark.parametrize("target", ["block", "slide"])
def test_send_out_stales_evidence_and_only_temporarily_blocks_the_selected_material(
    target,
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    supervisor,
    histotechnologist,
    he,
    outside,
    inside,
):
    user, case, tech = screener, cyto_case, histotechnologist
    cell = block(user, cyto_parts[0])
    slide = cut(tech, case, cell)[0]
    done(tech, case, slide)
    material = cell if target == "block" else slide
    before = form(user, case, "A1")
    request = dispatch.send(**sending(supervisor, case, outside, material))
    row = rows(user, case)["A1"]
    assert row.pending and row.blocked and "return" in row.reasons[0] and not row.evidence
    assert rows(user, case)["A-1"].evidence
    with pytest.raises(ValidationError):
        record_screening(**before)
    returns.scan(**scanning(supervisor, request, inside))
    with pytest.raises(ValidationError) as refused:
        record_screening(**before)
    assert refused.value.code == "stale"
    original = screen(user, case, "A1")
    request = dispatch.send(**sending(supervisor, case, outside, material))
    row = rows(user, case)["A1"]
    assert row.blocked and row.current.pk == original.pk and not row.void_evidence
    returns.scan(**scanning(supervisor, request, inside))
    row = rows(user, case)["A1"]
    assert not row.blocked and row.current.pk == original.pk and row.void_evidence


def test_case_predicates_do_not_duplicate_cases_and_detail_queries_do_not_grow(
    screener, checked_direct, cyto_case, cyto_parts, he, histotechnologist
):
    user, case = screener, cyto_case
    screen(user, case)

    def read():
        with CaptureQueriesContext(connection) as queries:
            records = preparations(user, case.pk)
        return records, len(queries)

    original, count = read()
    assert len(original) == 1
    for _ in range(3):
        part = block(user, cyto_parts[0])
        slides = cut(histotechnologist, case, part, count=2)
        done(histotechnologist, case, *slides)
    screen(user, case, "A1")
    screen(user, case, "A1", action="correct", notes="Changed.", reason="Updated note.")
    many, larger = read()
    assert len(many) == 4 and sum(row.pending for row in many) == 2
    assert larger == count
    scoped = open_cases(user)
    with CaptureQueriesContext(connection) as queries:
        assert list(scoped.filter(coverage.pending_screening())) == [case.pk]
    assert len(queries) == 1


def test_set_aside_slide_does_not_count_but_its_requested_replacement_must_be_recorded(
    screener, cyto_case, cyto_parts, checked_direct, histotechnologist, he
):
    user, case, tech = screener, cyto_case, histotechnologist
    screen(user, case)
    details(user, cyto_parts[1])
    target = block(user, cyto_parts[1])
    one = cut(tech, case, target)[0]
    done(tech, case, one)
    spare = cut(tech, case, target, kind="unstained")[0]
    original = screen(user, case, "B1")
    assert states(user, case) == (True, True, False, True, True, True)
    old = form(user, case, "B1", action="void", reason="Stale action.")
    reject(tech, case, spare)
    assert states(user, case) == (True, True, True, False, False, False)
    row = rows(user, case)["B1"]
    assert row.pending and row.blocked and row.changed and row.slide_count == 1
    assert not row.evidence and not row.void_evidence
    assert row.reasons == ("A replacement slide is still due.",)
    with pytest.raises(ValidationError) as refused:
        record_screening(**old)
    assert refused.value.code == "stale"
    recut(tech, case, spare, stain=None)
    assert states(user, case) == (True, True, False, True, True, True)
    current = rows(user, case)["B1"].current
    assert current.pk == original.pk and [s.slide_id for s in current.slides] == [one.pk]
    with pytest.raises(ValidationError):
        record_screening(**old)


def test_correcting_a_source_to_blank_cannot_be_followed_by_screening(
    screener, cyto_case, cyto_parts, checked_direct, accessioner
):
    from cases.models import Part
    from cases.tests import issued

    user, case, part = screener, cyto_case, cyto_parts[0]
    issued.correct_part(
        actor=accessioner,
        case_id=case.pk,
        part_id=part.pk,
        site_text="Revised synthetic source.",
        reason="Corrected the source.",
    )
    claim = form(user, case)
    # A direct writer in the correction's transaction might leave a blank
    # source that the normal correction service would never accept.
    Part.objects.filter(pk=part.pk).update(site_text=" \u00a0 ", revision=F("revision") + 1)
    row = rows(user, case)["A-1"]
    assert row.pending and row.blocked and not row.evidence and "source" in row.reasons[0]
    with pytest.raises(ValidationError) as refused:
        record_screening(**claim)
    assert refused.value.code == "stale"


def test_a_release_trigger_sees_work_appended_earlier_in_the_same_statement(
    screener, cyto_case, cyto_parts, checked_direct, supervisor, histotechnologist, he
):
    user, case = screener, cyto_case
    details(user, cyto_parts[1])
    slide = direct(user, cyto_parts[1], he)
    done(histotechnologist, case, slide)
    screen(user, case)
    screen(user, case, "B-1")
    assert states(user, case)[-1]
    # Use the release trigger's lock followed by a fresh SQL command. The
    # outer write statement itself has an older snapshot than its trigger.
    with connection.cursor() as cursor:
        cursor.execute("""
            CREATE TEMP TABLE release_probe(case_id bigint, ready boolean) ON COMMIT DROP;
            CREATE FUNCTION pg_temp.probe_ready() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM FROM cases_case WHERE id = NEW.case_id FOR UPDATE;
                NEW.ready := cytology_screen_ready(NEW.case_id);
                RETURN NEW;
            END;
            $$;
            CREATE TRIGGER check_ready BEFORE INSERT ON release_probe
                FOR EACH ROW EXECUTE FUNCTION pg_temp.probe_ready();
        """)
        cursor.execute(
            """
            WITH sent AS (
                INSERT INTO histology_sendback(case_id, sent_by_id, sent_at, reason, revision)
                VALUES (%s, %s, statement_timestamp(), 'Synthetic additional work.', 1)
                RETURNING case_id
            )
            INSERT INTO release_probe(case_id) SELECT case_id FROM sent RETURNING ready
        """,
            [case.pk, supervisor.pk],
        )
        assert cursor.fetchone() == (False,)


@pytest.mark.parametrize("direct_slide", [True, False])
def test_the_pending_reasons_include_material_away_even_before_its_check(
    screener,
    cyto_case,
    cyto_parts,
    he,
    histotechnologist,
    supervisor,
    outside,
    inside,
    direct_slide,
):
    user, case, part = screener, cyto_case, cyto_parts[0]
    details(user, part)
    if direct_slide:
        item = direct(user, part, he)
        code = "A-1"
    else:
        item = cut(histotechnologist, case, block(user, part))[0]
        code = "A1"
    request = dispatch.send(**sending(supervisor, case, outside, item))
    row = rows(user, case)[code]
    assert row.blocked and row.pending and not row.evidence
    assert len(row.reasons) == 2 and "checks" in row.reasons[0] and "return" in row.reasons[1]
    returns.scan(**scanning(supervisor, request, inside))
    assert rows(user, case)[code].reasons == row.reasons[:1]
