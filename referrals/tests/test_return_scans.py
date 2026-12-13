"""Full identifiers, observed attempts, and atomic custody handovers."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import AuditEvent
from custody import events
from custody.models import CustodyEvent
from custody.tests.helpers import edit, location
from referrals import dispatch, returns
from referrals import dispatch_selectors as read
from referrals.models import Dispatch, DispatchRevision, ReturnAttempt
from stations.selectors import lookup_token
from stations.services import lookup
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside

pytestmark = pytest.mark.django_db


def test_only_the_full_expected_identifier_changes_location(
    case, material, supervisor, another_case, outside, inside, caplog
):
    request = dispatch.send(**sending(supervisor, case, outside, material.block, material.slide))
    exact = scanning(supervisor, request, inside)
    label = exact["identifier"]
    other = another_case.number + "-A1"
    for value in (
        other,
        label + "-1",
        label.lower(),
        label + " ",
        " " + label,
        label + "\n",
        "A1",
        "Unrecognized example",
        "x" * 5000,
    ):
        scan = scanning(supervisor, request, inside) | {"identifier": value}
        with CaptureQueriesContext(connection) as queries:
            failure = returns.scan(**scan)
        assert failure.outcome == "mismatch" and not failure.returned_id
        assert returns.scan(**scan) == failure
        literal = f"'{value}'" if value == "A1" else value
        assert all(literal not in query["sql"] for query in queries)
        assert value not in str(failure.__dict__) + caplog.text
        with pytest.raises(ValidationError):
            returns.scan(**(scan | {"identifier": label}))
    attempts = ReturnAttempt.objects.all()
    assert attempts.count() == 9 and CustodyEvent.objects.count() == 2
    assert read.outstanding().count() == 2
    assert other not in str(list(AuditEvent.objects.filter(action="referrals.mismatch").values()))
    assert other not in str(read.detail(supervisor, case.pk, request.pk))
    lookup(actor=supervisor, token=lookup_token(supervisor), identifier=label)
    assert (
        CustodyEvent.objects.get(action="observed").previous_id
        == request.lines.get(kind="block").sent_id
    )
    match = returns.scan(**exact)
    assert match.outcome == "matched" and read.outstanding().count() == 1
    assert not decision(supervisor, request, "void")["token"]
    with pytest.raises(ValidationError):
        returns.scan(**(exact | {"identifier": label.lower()}))
    immediate()


def test_location_changes_and_access_loss_do_not_repeat_handling(
    supervisor, histotechnologist, case, material, outside, inside
):
    alternative = location(supervisor, "OTHER").revisions.get()
    request = dispatch.send(**sending(supervisor, case, outside, material.direct))
    stale = scanning(histotechnologist, request, inside)
    for proposed in (None, True, -1, outside.location_revision_id, 2**63):
        with pytest.raises(ValidationError):
            returns.scan(**(stale | {"location_revision_id": proposed}))
    edit(supervisor, inside.location, is_active=False)
    with pytest.raises(ValidationError):
        returns.scan(**stale)
    fresh = scanning(histotechnologist, request, alternative)
    saved = returns.scan(**fresh)
    assert saved.returned.destination == alternative
    with pytest.raises(ValidationError):
        returns.scan(**(fresh | {"location_revision_id": inside.pk}))
    histotechnologist.groups.clear()
    with pytest.raises(PermissionDenied):
        returns.scan(**fresh)
    assert ReturnAttempt.objects.get() == saved
    immediate()


def test_submission_cannot_cross_lines_users_or_dispatches(
    case, material, supervisor, histotechnologist, outside, inside
):
    first = dispatch.send(**sending(supervisor, case, outside, material.direct, material.block))
    second = dispatch.send(**sending(supervisor, case, outside, material.slide))
    scan = scanning(supervisor, first, inside)
    other = scanning(supervisor, first, inside, position=1)
    for changes in (
        {"actor": histotechnologist},
        {"dispatch_id": second.pk},
        {"line_id": other["line_id"], "identifier": other["identifier"]},
        {"token": decision(supervisor, first, "cancel")["token"]},
        {"line_id": False},
        {"identifier": None},
    ):
        with pytest.raises(ValidationError):
            returns.scan(**(scan | changes))
    assert not ReturnAttempt.objects.exists() and read.outstanding().count() == 3


def test_custody_or_audit_failure_undoes_every_affected_row(
    case,
    material,
    supervisor,
    outside,
    inside,
    monkeypatch,
):
    original = events.record_event
    args = sending(supervisor, case, outside, material.direct, material.slide)

    def fail_second(**fields):
        original(**fields)
        if CustodyEvent.objects.count() % 2 == 0:
            raise ValidationError("Synthetic audit failure.")

    with monkeypatch.context() as patch:
        patch.setattr(events, "record_event", fail_second)
        with pytest.raises(ValidationError, match="audit failure"):
            dispatch.send(**args)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()
    assert not AuditEvent.objects.filter(action="referrals.sent").exists()
    request = dispatch.send(**args)
    with monkeypatch.context() as patch:
        patch.setattr(events, "record_event", fail_second)
        with pytest.raises(ValidationError, match="audit failure"):
            dispatch.void(**decision(supervisor, request, "void"))
    assert DispatchRevision.objects.get().action == "sent"

    def fail_attempt(**fields):
        original(**fields)
        raise ValidationError("Synthetic audit failure.")

    with monkeypatch.context() as patch:
        patch.setattr(returns, "record_event", fail_attempt)
        with pytest.raises(ValidationError, match="audit failure"):
            returns.scan(**scanning(supervisor, request, inside))
    assert read.outstanding().count() == CustodyEvent.objects.count() == 2
    assert not ReturnAttempt.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=("referrals.matched", "referrals.voided")
    ).exists()
    immediate()
