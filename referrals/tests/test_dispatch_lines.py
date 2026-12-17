"""Textareas may represent one line break as CR, LF or CRLF."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import AuditEvent
from custody.models import CustodyEvent
from referrals import dispatch
from referrals.dispatch_models import REASON_MAX, TEST_MAX
from referrals.models import Dispatch
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, immediate, sending
from .test_dispatch import outside as outside
from .test_dispatch_storage import _entry

pytestmark = pytest.mark.django_db


def test_only_line_ending_encoding_changes_before_retry_or_correction(
    case,
    material,
    outside,
    supervisor,
):
    entered = "  Example\tA \r\n\r\nSecond line\rThird line \t\r"
    expected = "  Example\tA \n\nSecond line\nThird line \t\n"
    fields = sending(supervisor, case, outside, material.block) | {"test": entered}
    request = dispatch.send(**fields)
    assert request.revisions.get().test == expected
    assert dispatch.send(**(fields | {"test": expected})) == request
    with pytest.raises(ValidationError):
        dispatch.send(**(fields | {"test": expected.strip()}))
    with pytest.raises(ValidationError, match="Change at least one detail"):
        dispatch.correct(**correction(supervisor, request, test=entered))

    original = request.revisions.get()
    details = {name: getattr(original, name) for name in dispatch.DETAILS}
    with pytest.raises(IntegrityError, match="Append a change"), transaction.atomic():
        _entry(
            request,
            supervisor,
            action="corrected",
            sequence=2,
            reason="Same wording.",
            **(details | {"test": entered}),
        )
    assert request.revisions.count() == 1
    assert not AuditEvent.objects.filter(action="referrals.corrected").exists()

    updated = correction(supervisor, request, test=entered + " ", reason="Example\r\nsecond\rlast")
    entry = dispatch.correct(**updated)
    assert entry.test == expected + " " and entry.reason == "Example\nsecond\nlast"
    assert dispatch.correct(**(updated | {"test": entry.test, "reason": entry.reason})) == entry
    assert request.revisions.count() == 2
    assert AuditEvent.objects.filter(action="referrals.corrected").count() == 1
    immediate()


def test_limits_count_each_break_once_and_a_void_keeps_the_reason(
    case,
    material,
    outside,
    supervisor,
):
    text = "x" * (TEST_MAX - 2) + "\r\ny"
    fields = sending(supervisor, case, outside, material.direct) | {"test": text}
    for invalid in (text + "!", " \r\n\t", None):
        with pytest.raises(ValidationError) as rejection:
            dispatch.send(**(fields | {"test": invalid}))
        assert "test" in rejection.value.message_dict
    assert not Dispatch.objects.exists()
    request = dispatch.send(**fields)
    assert len(request.revisions.get().test) == TEST_MAX
    reason = "r" * (REASON_MAX - 2) + "\r\n."
    void = decision(supervisor, request, "void") | {"reason": reason}
    for invalid in (reason + "!", "\r\n ", None):
        with pytest.raises(ValidationError) as rejection:
            dispatch.void(**(void | {"reason": invalid}))
        assert "reason" in rejection.value.message_dict
    saved = dispatch.void(**void)
    assert saved.reason == reason.replace("\r\n", "\n")
    assert dispatch.void(**(void | {"reason": saved.reason})) == saved
    assert CustodyEvent.objects.get(action="corrected").reason == saved.reason
    assert request.revisions.count() == 2
    immediate()
