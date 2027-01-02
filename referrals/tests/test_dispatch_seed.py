"""The partial-return example belongs to this sealed seed and uses the bench services."""

import secrets

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from cases import seed as case_seed
from cases.seed import demo_cases
from cases.status import status_of
from catalog.models import CaseKind, CaseType
from catalog.tests.kinds import CASE_TYPE
from consultations.models import Consultation, ReceiptLine
from core import demo
from core.models import AuditEvent, Lab
from custody.models import Action, CustodyEvent
from histology import seed as histology_seed
from histology.status import IN_HISTOLOGY
from referrals import dispatch_selectors, returns, seed
from referrals.models import Dispatch, DispatchAction, ReturnAttempt, ReturnOutcome
from reports.models import ReportVersion
from stations.models import Kind

pytestmark = pytest.mark.django_db


@pytest.fixture
def demo_passwords(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", secrets.token_urlsafe(24))


def partial_return():
    """The walkthrough's send-out. The demonstration also has one that waits past its limit."""
    return Dispatch.objects.get(case=demo_cases((seed.DEMO_CASE,))[seed.DEMO_CASE])


@pytest.fixture
def dispatch_example(demo_passwords):
    call_command("seed_demo", verbosity=0)
    return partial_return()


def assert_only_intake_custody(case):
    initial = set(
        ReceiptLine.objects.filter(consultation_id=case.pk).values_list("placement_id", flat=True)
    )
    assert len(initial) == 2
    events = CustodyEvent.objects.filter(case_id=case.pk).values_list("pk", "action", "previous_id")
    assert set(events) == {(pk, Action.PLACED, None) for pk in initial}


def test_demo_send_out_records_a_partial_return_through_custody(dispatch_example, client):
    sent = dispatch_example
    case = demo_cases(("DEMO-REQ-020",))["DEMO-REQ-020"]
    actor = User.objects.get(username="demo_histotechnologist")
    original = sent.revisions.get()
    assert sent.case == case and sent.sequence == 1 and sent.item_count == 2
    assert sent.laboratory_revision.laboratory.code == "DEMO-REFERRAL"
    assert original.action == DispatchAction.SENT and original.actor == actor
    assert original.tracking_number == "000-DEMO-020" and not original.target_id
    assert demo.is_sealed(Lab.objects.get())
    assert status_of(actor, case.pk) == IN_HISTOLOGY
    assert not ReportVersion.objects.exists()
    assert dispatch_selectors.reportable().get(pk=sent.pk) == sent

    block = sent.lines.get(kind=Kind.BLOCK)
    slide = sent.lines.get(kind=Kind.SLIDE)
    assert dispatch_selectors.outstanding().get(dispatch=sent) == block
    assert not block.attempts.exists()
    for line in (block, slide):
        assert line.sent.action == Action.SENT
        assert line.sent.destination == sent.laboratory_revision.location_revision
        assert line.sent.actor == line.sent.handler == line.sent.relinquished_by == actor

    attempt = slide.attempts.get()
    assert attempt.outcome == ReturnOutcome.MATCHED and attempt.actor == actor
    assert attempt.returned.action == Action.RETURNED
    assert attempt.returned.destination.code == "DEMO-CABINET"
    assert attempt.returned.previous_id == slide.sent_id
    assert attempt.returned.actor == attempt.returned.received_by == actor
    related = AuditEvent.objects.filter(
        object_type__in=("referrals.dispatchrevision", "referrals.returnattempt"),
        after__case=case.pk,
    )
    assert set(related.values_list("action", "object_id", "actor_id")) == {
        ("referrals.sent", str(original.pk), actor.pk),
        ("referrals.matched", str(attempt.pk), actor.pk),
    }
    assert f"{case.number}-A1-1" not in str(list(related.values("before", "after")))

    detail = dispatch_selectors.detail(actor, case.pk, sent.pk)
    assert detail.row.number == f"{case.number}-SEND-1"
    assert [(row.identifier, row.out) for row in detail.lines] == [
        (f"{case.number}-A1", True),
        (f"{case.number}-A1-1", False),
    ]
    assert detail.lines[0].return_token and not detail.lines[1].return_token
    client.force_login(actor)
    case_page = client.get(reverse("cases:detail", args=[case.pk]))
    href = reverse("referrals:dispatch-detail", args=[case.pk, sent.pk])
    assert case_page.status_code == 200 and href.encode() in case_page.content
    page = client.get(href)
    assert page.status_code == 200
    assert "2 sent · 1 still out".encode() in page.content
    assert b"Demo slide cabinet" in page.content


def test_reentry_keeps_original_send_and_return_history(dispatch_example):
    dispatch_rows = list(Dispatch.objects.values())
    attempts = list(ReturnAttempt.objects.values())
    events = list(CustodyEvent.objects.filter(case_id=dispatch_example.case_id).values())
    call_command("seed_demo", verbosity=0)
    assert list(Dispatch.objects.values()) == dispatch_rows
    assert list(ReturnAttempt.objects.values()) == attempts
    assert list(CustodyEvent.objects.filter(case_id=dispatch_example.case_id).values()) == events


@pytest.mark.parametrize("unmarked", [False, True], ids=["consultation", "prior-case"])
def test_seed_does_not_backfill_a_sealed_installation(demo_passwords, monkeypatch, unmarked):
    seed_cases = case_seed.seed_records

    def seed_ordinary_cases(ctx):
        supervisor = User.objects.get(username="demo_supervisor")
        case_type = CaseType.objects.get(code="CONSULT")
        ordinary = CASE_TYPE.change(supervisor, case_type, kind=CaseKind.SURGICAL)
        seed_cases(ctx)
        CASE_TYPE.change(supervisor, ordinary, kind=CaseKind.CONSULTATION)

    with monkeypatch.context() as earlier:
        earlier.setattr(seed, "seed_records", lambda ctx: None)
        if unmarked:
            earlier.setattr(case_seed, "seed_records", seed_ordinary_cases)
        call_command("seed_demo", verbosity=0)
    assert demo.is_sealed(Lab.objects.get())
    case = demo_cases((seed.DEMO_CASE,))[seed.DEMO_CASE]
    assert not Dispatch.objects.exists()
    assert Consultation.objects.filter(pk=case.pk).exists() is not unmarked
    if unmarked:
        assert not CustodyEvent.objects.filter(case_id=case.pk).exists()

    call_command("seed_demo", verbosity=0)
    assert not Dispatch.objects.exists()
    assert Consultation.objects.filter(pk=case.pk).exists() is not unmarked
    if unmarked:
        assert not CustodyEvent.objects.filter(case_id=case.pk).exists()
    else:
        assert_only_intake_custody(case)


def test_seed_does_not_dispatch_from_an_unsealed_installation(demo_passwords):
    owner = User.objects.create_user("installation_owner", email="fixture@example.invalid")
    call_command("seed_demo", verbosity=0)
    assert User.objects.filter(pk=owner.pk).exists()
    assert not demo.is_sealed(Lab.objects.get())
    case = demo_cases((seed.DEMO_CASE,))[seed.DEMO_CASE]
    assert not Dispatch.objects.exists()
    assert_only_intake_custody(case)


@pytest.mark.parametrize("missing", ["slide", "inactive", "role", "return"])
def test_incomplete_or_refused_seed_leaves_no_dispatch_or_custody(
    demo_passwords, monkeypatch, missing
):
    if missing == "slide":
        monkeypatch.delitem(histology_seed.DEMO_SLIDES, seed.DEMO_CASE)
    elif missing == "return":

        def refuse_return(**_kwargs):
            raise PermissionDenied

        monkeypatch.setattr(returns, "scan", refuse_return)
    else:
        original = histology_seed.seed_records

        def lose_staff_access(ctx):
            original(ctx)
            actor = User.objects.get(username="demo_histotechnologist")
            if missing == "inactive":
                actor.is_active = False
                actor.save(update_fields=["is_active"])
            else:
                actor.groups.clear()

        monkeypatch.setattr(histology_seed, "seed_records", lose_staff_access)

    call_command("seed_demo", verbosity=0)
    case = demo_cases((seed.DEMO_CASE,))[seed.DEMO_CASE]
    assert not Dispatch.objects.filter(case=case).exists()
    assert not ReturnAttempt.objects.exists()
    assert_only_intake_custody(case)
    assert not AuditEvent.objects.filter(
        action__in=("referrals.sent", "referrals.matched"), after__case=case.pk
    ).exists()
    # The late send-out is made on its own, unless the bench account may not send anything.
    refused = missing in ("inactive", "role")
    assert Dispatch.objects.exists() is not refused


@pytest.mark.django_db(transaction=True)
def test_reset_restores_the_same_partial_return(dispatch_example, monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    actor = User.objects.get(username="demo_histotechnologist")
    page = dispatch_selectors.detail(actor, dispatch_example.case_id, dispatch_example.pk)
    block = next(line for line in page.lines if line.kind == Kind.BLOCK)
    returns.scan(
        actor=actor,
        case_id=page.case_id,
        dispatch_id=page.row.pk,
        line_id=block.pk,
        token=block.return_token,
        identifier=block.identifier,
        location_revision_id=next(
            place.pk for place in page.locations if place.code == "DEMO-CABINET"
        ),
    )
    assert not dispatch_selectors.outstanding().filter(dispatch=dispatch_example).exists()

    for _ in range(2):
        call_command("reset_demo", interactive=False, verbosity=0)
        fresh = partial_return()
        assert Dispatch.objects.count() == 2
        assert fresh.case.number == page.number and fresh.sequence == 1
        assert dispatch_selectors.outstanding().get(dispatch=fresh).kind == Kind.BLOCK
        assert ReturnAttempt.objects.get().line.kind == Kind.SLIDE
        assert not ReportVersion.objects.exists()
