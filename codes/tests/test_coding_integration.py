"""Coding meets the work #56 added: a rejected part takes no new site code, and the diagnosis of a
case on the cytology route is coded only with Can sign out cases, as it is drafted. Synthetic data
only."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from codes import coding
from codes.models import CodedValue
from codes.tests.coding_fixtures import *  # noqa: F403
from codes.tests.coding_fixtures import concept, parts_of
from requisitions.tests.conftest import *  # noqa: F403 - reason, participant
from requisitions.tests.helpers import contact, decided, raised


def reject(actor, case, part, reason, participant):
    issue = raised(actor, case, reason, part=part, specimen_failure=True)
    contact(actor, issue, participant)
    decided(actor, issue, "reject", reviewed_material=True)


def test_a_rejected_parts_site_takes_no_new_code(
    client, ready_case, accessioner, reason, participant, codes_loaded
):
    first, second = parts_of(ready_case)
    reject(accessioner, ready_case, second, reason, participant)
    with pytest.raises(ValidationError) as refused:
        coding.add_site_code(
            actor=accessioner,
            case_id=ready_case.pk,
            part_id=second.pk,
            concept_id=concept(codes_loaded, "X-1").pk,
        )
    assert coding.PART_REJECTED in refused.value.messages
    assert not CodedValue.objects.exists()
    client.force_login(accessioner)
    body = client.get(reverse("coding:case", args=[ready_case.pk])).content.decode()
    assert reverse("coding:site-add", args=[ready_case.pk, second.pk]) not in body
    assert reverse("coding:site-add", args=[ready_case.pk, first.pk]) in body
    assert "This part was rejected" in body
    assert (
        client.get(reverse("coding:site-add", args=[ready_case.pk, second.pk])).status_code == 404
    )


def test_a_cytology_diagnosis_is_coded_only_with_can_sign_out_cases(
    client, accessioner, accession_args, nongyn, supervisor, pathologist, codes_loaded
):
    from histology.tests.helpers import accession_case
    from signout.services import assign_case

    case = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
    assert hasattr(case, "cytology_workflow")
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    with pytest.raises(PermissionDenied) as refused:
        coding.add_diagnosis_code(
            actor=pathologist,
            case_id=case.pk,
            diagnosis_id=10**9,
            expected_revision=1,
            concept_id=concept(codes_loaded, "X-1").pk,
        )
    assert str(refused.value) == coding.NEEDS_SIGN_OUT
