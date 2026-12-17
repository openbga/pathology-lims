"""PostgreSQL protects each original result, its chronology and its revision chain."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from catalog.selectors import current_marker_choice, current_revision
from catalog.services import update_marker_choice
from core.models import AuditEvent
from further_work import services as orders
from further_work.tests.test_domain import action, placement
from further_work.tests.test_domain_followup import change
from histology.tests.test_staining_services import done
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403
from signout import markers
from signout.marker_values import validate_frozen
from signout.models import MarkerResultRevision

from .test_marker_completions import completed as completed
from .test_marker_results import checked as checked
from .test_marker_results import choice as choice
from .test_marker_results import claim, frozen, more
from .test_marker_results import marker as marker

pytestmark = pytest.mark.django_db
migration = import_module("signout.migrations.0007_marker_results")


def correction(saved):
    values = {
        field.attname: getattr(saved, field.attname)
        for field in MarkerResultRevision._meta.concrete_fields
        if not field.generated and not field.primary_key and field.name != "recorded_at"
    }
    return values | {
        "narrative": "New wording",
        "case_sequence": saved.case_sequence + 1,
        "previous_id": saved.pk,
        "number": saved.number + 1,
        "reason": "New review",
    }


def refused(fields, **changes):
    with pytest.raises(IntegrityError), transaction.atomic():
        MarkerResultRevision.objects.create(**(fields | changes))


def test_insert_checks_scope_authority_history_and_values(
    checked, signer, supervisor, pathologist, slide_case, drafted
):
    case, slide = checked
    _, routine = slide_case
    saved = markers.save_result(**claim(signer, case, slide), narrative="Original")
    proposal = correction(saved)
    for changes in (
        {"case_id": drafted.pk},
        {"part_id": drafted.parts.first().pk},
        {"patient_id": case.patient_id + 1},
        {"case_revision": case.revision + 1},
        {"part_revision": saved.part_revision + 1},
        {"case_sequence": 1},
        {"case_sequence": 3},
        {"number": 1},
        {"number": 3},
        {"previous_id": None},
        {"previous_id": saved.pk + 1},
        {"assignment_id": None},
        {"assignment_id": drafted.assignments.get().pk},
        {"recorded_by_id": pathologist.pk, "recorder": pathologist.username},
        {"recorded_by_id": supervisor.pk, "recorder": supervisor.username},
        {"recorder": "Another person"},
        {"recorded_at": timezone.now() - timedelta(minutes=1)},
        {"target_id": 77},
        {"slide_id": None},
        {"output": f"{case.number}-A1-1"},
        {"stain_revision_id": routine.stain_revision_id},
        {"completion_id": 123},
        {"choice_revision_id": 456},
        {"narrative": saved.narrative},
        {"narrative": "\u00a0"},
        {"narrative": "x" * 4001},
        {"reason": ""},
        {"withdrawn": True},
        {"withdrawn": True, "narrative": "", "intensity": "0"},
        {"intensity": "1.0000001"},
        {"proportion": "-1234567890123"},
        {"proportion": "NaN"},
        {"intensity_unit": "unattached"},
    ):
        refused(proposal, **changes)
    with (
        pytest.raises(IntegrityError, match="attributed history"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        MarkerResultRevision.objects.create(**proposal)
        cursor.execute("SET CONSTRAINTS signout_marker_audited IMMEDIATE")
    assert MarkerResultRevision.objects.get() == saved


def test_database_refuses_foreign_ancestry_even_with_matching_marker_and_part(
    checked, signer, histotechnologist, marker
):
    case, slide = checked
    (other,) = more(case, slide, histotechnologist, marker)
    done(histotechnologist, case, other)
    first = markers.save_result(**claim(signer, case, slide), narrative="Example one")
    second = markers.save_result(**claim(signer, case, other), narrative="Example two")
    refused(correction(second), previous_id=first.pk)
    refused(correction(first), case_sequence=3, slide_id=other.pk, output=second.output)
    assert [row["output"] for row in frozen(case).markers] == [first.output, second.output]


def test_ordinary_link_must_name_its_completion(slide_case, signer, histotechnologist, marker):
    case, source = slide_case
    order = orders.place(
        **placement(case, source, signer, kind=marker.kind, revision_id=current_revision(marker).pk)
    )
    cut = orders.produce(**action(histotechnologist, order, "produce"))
    done(histotechnologist, case, cut.slide)
    result = markers.save_result(**claim(signer, case, cut.slide), narrative="Recorded")
    refused(correction(result), completion_id=None)
    refused(correction(result), completion_id=cut.pk)


def test_newly_selected_choice_must_still_be_active(checked, signer, supervisor, choice):
    case, slide = checked
    offered = current_marker_choice(choice)
    saved = markers.save_result(**claim(signer, case, slide), narrative="Recorded")
    stale = claim(signer, case, slide)
    update_marker_choice(
        actor=supervisor,
        choice_id=choice.pk,
        expected_revision=choice.revision,
        reason="Retire choice.",
        is_active=False,
    )
    with pytest.raises(ValidationError):
        markers.save_result(**stale, choice_revision_id=offered.pk, reason="Change")
    for selected in (offered, current_marker_choice(choice)):
        refused(correction(saved), choice_revision_id=selected.pk)


def test_signed_completion_target_and_invalidation_checked_independently(
    completed, signer, pathologist
):
    case, target, event = completed
    saved = markers.save_result(**claim(signer, case, completion=event), narrative="Recorded")
    proposed = correction(saved)
    refused(proposed, recorded_by_id=pathologist.pk, recorder=pathologist.username)
    refused(proposed, completion_id=None)
    refused(proposed, target_id=None)
    replacement = amendment(signer, case, target)
    refused(proposed)
    change(signer, event.order, "invalidate", reason="Withdrawn example.")
    refused(proposed, target_id=replacement.pk)


def test_empty_reversal_and_protected_history(checked, signer):
    case, slide = checked
    with connection.cursor() as cursor:
        cursor.execute(migration.DROP)
        cursor.execute(migration.CREATE)
    saved = markers.save_result(**claim(signer, case, slide), narrative="Retain this entry")
    rows = MarkerResultRevision.objects.filter(pk=saved.pk)
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        rows.update(narrative="Rewrite")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        rows.delete()
    with (
        pytest.raises(DatabaseError, match="history must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.DROP)
    assert frozen(case).markers[0]["narrative"] == saved.narrative


def test_audit_history_alone_blocks_reversal(signer):
    AuditEvent.objects.create(
        actor=signer,
        action="marker.recorded",
        object_type="signout.markerresultrevision",
        object_id="43",
    )
    with (
        pytest.raises(DatabaseError, match="history must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.DROP)


def test_exact_generated_numeric_and_quantity_grammar(checked, signer):
    case, slide = checked
    good = [
        ("", ""),
        ("+000.000000", "μ-test"),
        ("-999999999999.999999", "単位"),
        ("0", "z" * 40),
    ]
    bad = [
        (None, ""),
        ("", None),
        ("", "x"),
        ("1000000000000", ""),
        ("1.0000001", ""),
        ("+1.0", "x\ny"),
        ("2", "x\u2028y"),
        ("2", "x" * 41),
        ("−1", ""),
        ("NaN", ""),
        ("1e7", ""),
        ("1_2", ""),
        ("-1", "  "),
        ("1", "   unit"),
    ]
    with connection.cursor() as cursor:
        for value, unit in good + bad:
            cursor.execute("SELECT signout_marker_quantity_valid(%s,%s)", [value, unit])
            assert cursor.fetchone()[0] == ((value, unit) in good)
            fields = dict(
                has_choice=True,
                narrative="",
                intensity=value,
                intensity_unit=unit,
                proportion="",
                proportion_unit="",
            )
            if (value, unit) in good:
                assert validate_frozen(**fields)["intensity"] == value
            elif unit and unit != unit.strip():
                assert validate_frozen(**fields)["intensity_unit"] == unit.strip()
            else:
                with pytest.raises(ValidationError):
                    validate_frozen(**fields)
        saved = markers.save_result(
            **claim(signer, case, slide),
            intensity=good[1][0],
            intensity_unit=good[1][1],
            proportion=good[2][0],
            proportion_unit=good[2][1],
            narrative="Exact spelling",
        )
        cursor.execute(
            """
            SELECT intensity::numeric = intensity_value, proportion::numeric = proportion_value
            FROM signout_markerresultrevision WHERE id = %s
            """,
            [saved.pk],
        )
        assert cursor.fetchone() == (True, True)
    assert frozen(case).markers[0]["intensity"] == good[1][0]


def test_clock_refusal_rolls_back_the_whole_correction(checked, signer):
    case, slide = checked
    # Simulate a later clock step in this rolled-back synthetic transaction.
    with connection.cursor() as cursor:
        cursor.execute("""
            CREATE FUNCTION pg_temp.future_marker() RETURNS trigger AS $$
            BEGIN
                NEW.recorded_at := NEW.recorded_at + interval '10 minutes';
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER test_future_marker BEFORE INSERT ON signout_markerresultrevision
            FOR EACH ROW EXECUTE FUNCTION pg_temp.future_marker();
        """)
    saved = markers.save_result(**claim(signer, case, slide), narrative="Example")
    assert saved.recorded_at > timezone.now()
    with pytest.raises(ValidationError) as refused_clock:
        markers.withdraw_result(**claim(signer, case, slide), reason="Later revision")
    assert refused_clock.value.code == "time_order"
    assert MarkerResultRevision.objects.get() == saved
    assert not AuditEvent.objects.filter(action="marker.withdrawn").exists()
