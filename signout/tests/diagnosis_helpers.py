"""Helpers and fixtures of the diagnosis tests: a case assigned to a pathologist, its part ids and
drafts. Synthetic data only."""

import bisect
from contextlib import contextmanager
from urllib.parse import urlsplit

import pytest
from django.contrib.auth import SESSION_KEY
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.urls import resolve

from cases import status
from core.models import AuditEvent
from signout.diagnosis import patient_context, remove_diagnosis, save_diagnosis
from signout.models import DiagnosisPart, DiagnosisRevision
from signout.services import assign_case

FAMILY_NAME = "Zzcasefamily"

# The columns migration 0005 adds to the tables 0003 made.
COLUMNS_OF_0005 = {
    DiagnosisPart: ("linked_in", "released_in"),
    DiagnosisRevision: ("case", "case_sequence"),
}


@contextmanager
def columns_before_0005():
    """The current models as the tables were before migration 0005: its columns left out of what
    the models write and read, so that rows are written and compared on schema 0003 or 0004 (by
    the service of that time, say) as they were then. Test use only: it changes the models'
    _meta for the block."""
    hidden = []
    try:
        for model, names in COLUMNS_OF_0005.items():
            for name in names:
                field = model._meta.get_field(name)
                model._meta.local_fields.remove(field)
                hidden.append((model, field))
            model._meta._expire_cache()
        yield
    finally:
        for model, field in hidden:
            bisect.insort(model._meta.local_fields, field)
        for model in COLUMNS_OF_0005:
            model._meta._expire_cache()


@pytest.fixture
def mine(supervisor, ready_case, pathologist):
    """`ready_case` (parts A and B), assigned to `pathologist`."""
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    return ready_case


@pytest.fixture
def ids(mine):
    """The ids of the parts of `mine`, in letter order."""
    return list(mine.parts.order_by("sequence").values_list("pk", flat=True))


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal-dg", client=clinic)


@pytest.fixture
def later_stage(ready_case):
    """A stage registered after Ready for review that `ready_case` has reached."""
    saved = list(status.STAGES)
    status.register_stage("signed_out_test_dg", "Signed out (test)", Q(pk=ready_case.pk))
    yield "signed_out_test_dg"
    status.STAGES[:] = saved


def draft(actor, case, parts, text="Benign nevus.", **kwargs):
    """Draft a diagnosis of `case` for `parts` (ids)."""
    return save_diagnosis(actor=actor, case_id=case.pk, parts=parts, text=text, **kwargs)


def change(actor, made, parts, text="Benign nevus.", **kwargs):
    """Change draft `made` (its case, with its revision as saved unless `expected_revision`)."""
    kwargs.setdefault("expected_revision", made.revision)
    return save_diagnosis(
        actor=actor,
        case_id=made.case_id,
        parts=parts,
        text=text,
        diagnosis_id=made.pk,
        **kwargs,
    )


def remove(actor, made, **kwargs):
    kwargs.setdefault("expected_revision", made.revision)
    return remove_diagnosis(actor=actor, case_id=made.case_id, diagnosis_id=made.pk, **kwargs)


def refused(message, call, error=ValidationError):
    with pytest.raises(error) as caught:
        call()
    assert message in " ".join(caught.value.messages)
    return caught.value


def events(*actions):
    found = AuditEvent.objects.filter(object_type="signout.diagnosis")
    if actions:
        found = found.filter(action__in=actions)
    return found


def post_diagnosis(client, url, data=None, **kwargs):
    """Supply the identity claim for tests of the editor's other, independent checks.

    Tests of stale patient evidence post the token captured from the original editor instead.
    """
    route = resolve(urlsplit(url).path)
    if route.view_name in {"signout:diagnosis-new", "signout:diagnosis-edit"}:
        user_id = client.session.get(SESSION_KEY)
        data = data.copy() if data is not None else {}
        if user_id is not None and "patient_context" not in data:
            data["patient_context"] = patient_context(
                int(user_id), route.kwargs["pk"], route.kwargs.get("draft_pk")
            )
    return client.post(url, data, **kwargs)
