"""Charge rules and a case's charge lines: made from the rules, added, reviewed, voided and
exported (billing.rules, billing.charges). Synthetic data and invented codes only."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from billing import charges, rules
from billing.models import ChargeEvent, ChargeLine, LineState
from cases.days import laboratory_date
from cases.tests.issued import cancel_case
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 12, 1)  # any date: service dates of added lines only


def rule(actor, event, code, **extra):
    return rules.create_rule(
        actor=actor, event=event, code=code, description=f"Demo {code} charge", **extra
    )


@pytest.fixture
def every_rule(supervisor, he, punch):
    """One rule for each event, with invented codes."""
    return {
        event: rule(supervisor, event, f"ZZ-{index}", **extra)
        for index, (event, extra) in enumerate(
            (
                (ChargeEvent.PART_GROSSED, {}),
                (ChargeEvent.BLOCK, {}),
                (ChargeEvent.SLIDE, {}),
                (ChargeEvent.STAIN, {"stain": he.pk}),
                (ChargeEvent.PROCEDURE, {"procedure": punch.pk}),
                (ChargeEvent.SIGNED_OUT, {"units": 2, "component": "Professional"}),
            )
        )
    }


def events(action):
    return list(AuditEvent.objects.filter(action=action).order_by("occurred_at", "id"))


# --- Rules --------------------------------------------------------------------------------------


def test_a_keeper_adds_and_changes_a_rule_with_its_history(supervisor, he):
    made = rule(supervisor, ChargeEvent.STAIN, "ZZ-PAS", stain=he.pk)
    assert made.charged_for == "Stain: Hematoxylin and eosin" and made.units == 1
    [created] = events("chargerule.created")
    assert created.actor == supervisor and created.after["code"] == "ZZ-PAS"
    changed = rules.update_rule(
        actor=supervisor,
        rule_id=made.pk,
        expected_revision=1,
        reason="New code from the billing system",
        code="ZZ-PAS2",
        units=3,
    )
    assert (changed.code, changed.units, changed.revision) == ("ZZ-PAS2", 3, 2)
    [updated] = events("chargerule.updated")
    assert (
        updated.before["code"] == "ZZ-PAS" and updated.reason == "New code from the billing system"
    )
    with pytest.raises(ValidationError, match="changed"):
        rules.update_rule(
            actor=supervisor, rule_id=made.pk, expected_revision=1, reason="Again", units=4
        )
    with pytest.raises(ValidationError, match="Change at least one"):
        rules.update_rule(actor=supervisor, rule_id=made.pk, expected_revision=2, reason="Same")
    with pytest.raises(ValidationError) as refused:
        rules.update_rule(actor=supervisor, rule_id=made.pk, expected_revision=2, reason=" ")
    assert "reason" in refused.value.message_dict


def test_only_a_keeper_sets_rules_and_each_event_takes_its_own_target(
    supervisor, biller, he, punch
):
    with pytest.raises(PermissionDenied):
        rule(biller, ChargeEvent.BLOCK, "ZZ-B")
    with pytest.raises(ValidationError) as refused:
        rule(supervisor, ChargeEvent.STAIN, "ZZ-S")
    assert "stain" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        rule(supervisor, ChargeEvent.BLOCK, "ZZ-B", procedure=punch.pk)
    assert "procedure" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        rule(supervisor, ChargeEvent.BLOCK, "ZZ-B", units=0)
    assert "units" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        rule(supervisor, "lunch", "ZZ-B")
    assert "event" in refused.value.message_dict
    assert not AuditEvent.objects.filter(action="chargerule.created").exists()


# --- Making lines -------------------------------------------------------------------------------


def test_each_event_finds_its_items_once_and_a_line_copies_its_rule(
    every_rule, signed, biller, supervisor
):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    by_code = {line.code: line for line in made}
    number = case.number
    assert {code: line.item for code, line in by_code.items()} == {
        "ZZ-0": f"{number}-A",  # part grossed
        "ZZ-1": f"{number}-A1",  # block
        "ZZ-2": f"{number}-A1-1",  # slide
        "ZZ-3": f"{number}-A1-1",  # its H&E stain
        "ZZ-4": f"{number}-A",  # punch biopsy
        "ZZ-5": number,  # signed out
    }
    signed_line = by_code["ZZ-5"]
    version = case.report.versions.get()
    assert signed_line.service_date == laboratory_date(version.signed_at)
    assert (signed_line.units, signed_line.component) == (2, "Professional")
    assert by_code["ZZ-0"].service_date == laboratory_date(signed.part.grossing.grossed_at)
    assert by_code["ZZ-3"].service_date == laboratory_date(signed.slide.stained_at)
    assert by_code["ZZ-4"].service_date == laboratory_date(case.received_at)
    assert all(line.state == LineState.TO_REVIEW and line.created_by == biller for line in made)
    assert len(events("chargeline.created")) == 6

    # A second press makes nothing; a changed rule leaves its line as made.
    assert charges.make_lines(actor=biller, case_id=case.pk) == []
    rules.update_rule(
        actor=supervisor,
        rule_id=every_rule[ChargeEvent.BLOCK].pk,
        expected_revision=1,
        reason="Renamed",
        description="Renamed block charge",
    )
    assert ChargeLine.objects.get(code="ZZ-1").description == "Demo ZZ-1 charge"


def test_a_voided_line_is_not_made_again_and_a_retired_rule_makes_none(
    every_rule, signed, biller, supervisor
):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    block_line = next(line for line in made if line.code == "ZZ-1")
    charges.void_line(
        actor=biller, case_id=case.pk, line_id=block_line.pk, reason="Block charged in error"
    )
    rules.update_rule(
        actor=supervisor,
        rule_id=every_rule[ChargeEvent.SLIDE].pk,
        expected_revision=1,
        reason="Slides no longer charged",
        is_active=False,
    )
    added = rule(supervisor, ChargeEvent.BLOCK, "ZZ-NEW")
    again = charges.make_lines(actor=biller, case_id=case.pk)
    assert [line.rule_id for line in again] == [added.pk]
    assert ChargeLine.objects.filter(case=case).count() == 7


def test_lines_need_billing_and_an_open_case(every_rule, signed, case, biller, supervisor):
    with pytest.raises(PermissionDenied):
        charges.make_lines(actor=supervisor, case_id=signed.case.pk)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate requisition")
    with pytest.raises(ValidationError, match="cancelled"):
        charges.make_lines(actor=biller, case_id=case.pk)
    with pytest.raises(ValidationError, match="cancelled"):
        charges.add_line(
            actor=biller,
            case_id=case.pk,
            code="ZZ-X",
            description="Extra",
            units=1,
            component="",
            service_date=TODAY,
            reason="Courier",
        )
    with pytest.raises(ValidationError, match="Choose a case"):
        charges.make_lines(actor=biller, case_id=0)
    assert not ChargeLine.objects.exists()


def test_the_database_keeps_one_line_per_rule_and_item(every_rule, signed, biller):
    [line, *_] = charges.make_lines(actor=biller, case_id=signed.case.pk)
    with pytest.raises(IntegrityError), transaction.atomic():
        ChargeLine.objects.create(
            case=line.case,
            rule=line.rule,
            source_kind=line.source_kind,
            source_id=line.source_id,
            code=line.code,
            description=line.description,
            units=1,
            service_date=line.service_date,
            created_by=biller,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        ChargeLine.objects.create(
            case=line.case,
            code="ZZ-X",
            description="Added without a reason",
            units=1,
            service_date=TODAY,
            created_by=biller,
        )


# --- Adding, reviewing and voiding --------------------------------------------------------------


def test_billing_adds_a_line_with_a_reason(signed, biller):
    line = charges.add_line(
        actor=biller,
        case_id=signed.case.pk,
        code=" ZZ-COURIER ",
        description="Courier pickup",
        units=1,
        component="",
        service_date=TODAY,
        reason="Pickup requested by the clinic",
    )
    assert (line.code, line.rule_id, line.item) == ("ZZ-COURIER", None, "")
    [added] = events("chargeline.added")
    assert added.reason == "Pickup requested by the clinic" and added.actor == biller
    with pytest.raises(ValidationError) as refused:
        charges.add_line(
            actor=biller,
            case_id=signed.case.pk,
            code="ZZ-COURIER",
            description="Courier pickup",
            units=1,
            component="",
            service_date=TODAY,
            reason="",
        )
    assert "reason" in refused.value.message_dict


def test_reviewing_takes_the_lines_shown_and_refuses_any_that_changed(every_rule, signed, biller):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    ids = [line.pk for line in made]
    charges.void_line(actor=biller, case_id=case.pk, line_id=ids[0], reason="Not done here")
    with pytest.raises(ValidationError, match="changed"):
        charges.review_lines(actor=biller, case_id=case.pk, line_ids=ids)
    assert not ChargeLine.objects.filter(reviewed_at__isnull=False).exists()
    reviewed = charges.review_lines(actor=biller, case_id=case.pk, line_ids=ids[1:])
    assert {line.state for line in reviewed} == {LineState.READY}
    assert len(events("chargeline.reviewed")) == 5
    with pytest.raises(ValidationError, match="changed"):
        charges.review_lines(actor=biller, case_id=case.pk, line_ids=ids[1:2])
    with pytest.raises(ValidationError, match="Choose at least one"):
        charges.review_lines(actor=biller, case_id=case.pk, line_ids=[])


def test_voiding_needs_a_reason_and_never_touches_an_exported_line(
    every_rule, signed, biller, viewer_biller
):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    first, second = made[0], made[1]
    with pytest.raises(ValidationError) as refused:
        charges.void_line(actor=biller, case_id=case.pk, line_id=first.pk, reason="")
    assert "reason" in refused.value.message_dict
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[first.pk])
    day = first.service_date
    charges.export_lines(actor=viewer_biller, period_from=day, period_to=day)
    with pytest.raises(ValidationError, match="exported"):
        charges.void_line(actor=biller, case_id=case.pk, line_id=first.pk, reason="Wrong")
    voided = charges.void_line(actor=biller, case_id=case.pk, line_id=second.pk, reason="Wrong")
    assert voided.state == LineState.VOIDED and voided.voided_by == biller
    [event] = events("chargeline.voided")
    assert event.reason == "Wrong"
    with pytest.raises(ValidationError, match="already voided"):
        charges.void_line(actor=biller, case_id=case.pk, line_id=second.pk, reason="Again")


# --- Exporting ----------------------------------------------------------------------------------


def test_an_export_takes_each_ready_line_of_its_period_once(
    every_rule, signed, biller, viewer_biller
):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[line.pk for line in made[:4]])
    late = charges.add_line(
        actor=biller,
        case_id=case.pk,
        code="ZZ-LATE",
        description="Later service",
        units=1,
        component="",
        service_date=max(line.service_date for line in made) + datetime.timedelta(days=30),
        reason="Recut for teaching",
    )
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[late.pk])
    start = min(line.service_date for line in made)
    end = max(line.service_date for line in made)

    with pytest.raises(PermissionDenied):
        charges.export_lines(actor=biller, period_from=start, period_to=end)
    with pytest.raises(ValidationError) as refused:
        charges.export_lines(
            actor=viewer_biller, period_from=end + datetime.timedelta(days=1), period_to=start
        )
    assert "period_to" in refused.value.message_dict

    export = charges.export_lines(actor=viewer_biller, period_from=start, period_to=end)
    assert export.line_count == 4 and export.exported_by == viewer_biller
    assert set(export.lines.values_list("pk", flat=True)) == {line.pk for line in made[:4]}
    late.refresh_from_db()
    assert late.state == LineState.READY  # outside the period
    [event] = events("chargeexport.created")
    assert sorted(event.after["lines"]) == sorted(line.pk for line in made[:4])
    with pytest.raises(ValidationError, match="No ready lines"):
        charges.export_lines(actor=viewer_biller, period_from=start, period_to=end)


# --- Review fixes: a cancelled case's lines, rejected parts, demonstration cases ------------------


def test_lines_made_before_a_cancellation_can_still_be_reviewed(
    supervisor, biller, case, parts, punch
):
    rule(supervisor, ChargeEvent.PROCEDURE, "ZZ-P", procedure=punch.pk)
    made = charges.make_lines(actor=biller, case_id=case.pk)
    assert made
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate requisition")
    reviewed = charges.review_lines(
        actor=biller, case_id=case.pk, line_ids=[line.pk for line in made]
    )
    assert {line.state for line in reviewed} == {LineState.READY}


def test_a_procedure_rule_leaves_out_a_part_rejected_at_receipt(
    supervisor, biller, accessioner, accession_args, punch, formalin
):
    from catalog.services import create_reason
    from histology.tests.helpers import accession_case
    from requisitions.tests.helpers import decided, raised

    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {"site_text": f"Skin {n}", "procedure": punch, "fixative": formalin}
                for n in range(2)
            ]
        ),
    )
    first, second = case.parts.order_by("sequence")
    reason = create_reason(actor=supervisor, code="LEAK", name="Leaking container")
    issue = raised(accessioner, case, reason, first)
    decided(accessioner, issue, "reject", reviewed_material=True)
    rule(supervisor, ChargeEvent.PROCEDURE, "ZZ-P", procedure=punch.pk)
    made = charges.make_lines(actor=biller, case_id=case.pk)
    assert [line.source_id for line in made] == [second.pk]


def test_a_demonstration_case_is_charged_only_in_the_sealed_demonstration(
    supervisor,
    biller,
    viewer_biller,
    accessioner,
    accession_args,
    punch,
    formalin,
    demonstration_patient,
    monkeypatch,
):
    from histology.tests.helpers import accession_case

    rule(supervisor, ChargeEvent.PROCEDURE, "ZZ-P", procedure=punch.pk)
    cases = [
        accession_case(
            actor=accessioner,
            **accession_args(
                parts=[{"site_text": "Skin", "procedure": punch, "fixative": formalin}], **extra
            ),
        )
        for extra in ({}, {"patient": demonstration_patient, "demonstration": True})
    ]
    real, demonstration = cases
    with pytest.raises(ValidationError, match="demonstration case"):
        charges.make_lines(actor=biller, case_id=demonstration.pk)
    with pytest.raises(ValidationError, match="demonstration case"):
        charges.add_line(
            actor=biller,
            case_id=demonstration.pk,
            code="ZZ-X",
            description="Extra",
            units=1,
            component="",
            service_date=TODAY,
            reason="Testing",
        )
    assert not ChargeLine.objects.filter(case=demonstration).exists()

    # In the sealed demonstration its cases take lines and an export takes them.
    monkeypatch.setattr(charges, "sealed_demonstration", lambda: True)
    days = []
    for case in cases:
        [line] = charges.make_lines(actor=biller, case_id=case.pk)
        charges.review_lines(actor=biller, case_id=case.pk, line_ids=[line.pk])
        days.append(line.service_date)
    monkeypatch.undo()
    # Lines made while sealed never reach a laboratory's own export.
    export = charges.export_lines(actor=viewer_biller, period_from=min(days), period_to=max(days))
    assert [line.case_id for line in export.lines.all()] == [real.pk]
    monkeypatch.setattr(charges, "sealed_demonstration", lambda: True)
    export = charges.export_lines(actor=viewer_biller, period_from=min(days), period_to=max(days))
    assert [line.case_id for line in export.lines.all()] == [demonstration.pk]
