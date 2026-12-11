"""Helpers and fixtures of the diagnosis tests: a case assigned to a pathologist, its part ids and
drafts. Synthetic data only."""

import pytest
from django.core.exceptions import ValidationError
from django.db.models import Q

from cases import status
from core.models import AuditEvent
from signout.diagnosis import remove_diagnosis, save_diagnosis
from signout.services import assign_case

FAMILY_NAME = "Zzcasefamily"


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
