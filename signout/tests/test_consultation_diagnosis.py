"""The referring directory must stay as reviewed through a consultation draft change."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from cases.models import Case
from clients.clinicians import update_affiliation, update_clinician
from clients.models import ClientSite
from clients.services import update_client, update_site
from consultations.reporting import REVIEW_CHANGED
from consultations.selectors import source_party
from consultations.services import correct_source
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import *  # noqa: F403 - synthetic referring directory
from consultations.tests.test_concurrency import waiting
from consultations.tests.test_corrections import REASON, source_details
from histology.tests.helpers import accession_case
from reports.tests.consultations import LOCAL, REVISED, diagnose
from reports.tests.test_review_round1_handoffs import WAIT
from signout.diagnosis import review_evidence
from signout.services import assign_case
from signout.tests.diagnosis_helpers import change, events, remove

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def consultation_draft(consultation_args, accessioner, supervisor, pathologist):
    case = accession_case(actor=accessioner, **consultation_args())
    return case, diagnose(case, pathologist, supervisor)


def revise_site(supervisor, case, **changes):
    return update_site(
        actor=supervisor,
        site_id=case.site_id,
        expected_revision=case.site.revision,
        reason=REASON,
        **changes,
    )


@pytest.mark.parametrize("removing", [False, True], ids=["save", "remove"])
@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_draft_waits_for_the_referring_site_before_locking_the_case(
    consultation_draft, supervisor, pathologist, removing, commit
):
    case, draft = consultation_draft
    claim = review_evidence(pathologist, case.pk, draft.pk, removing=removing)
    act = (
        partial(remove, pathologist, draft, expected_review=claim)
        if removing
        else partial(
            change, pathologist, draft, [case.parts.get().pk], REVISED, expected_review=claim
        )
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            revise_site(supervisor, case, is_active=False)
            attempt = waiting(pool, act)
            Case.objects.select_for_update(nowait=True).get(pk=case.pk)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as stale:
                attempt.result(timeout=WAIT)
            assert stale.value.code == "stale" and stale.value.messages == [REVIEW_CHANGED]
        else:
            assert attempt.result(timeout=WAIT).revision == 2
    draft.refresh_from_db()
    removed = removing and not commit
    assert (draft.removed_at is not None) is removed
    assert (draft.links.get().released_at is not None) is removed
    assert draft.text == (LOCAL if commit or removing else REVISED)
    assert draft.revision == draft.revisions.count() == events().count() == (1 if commit else 2)


@pytest.mark.parametrize(
    ("field", "retire"),
    [
        ("client_id", update_client),
        ("clinician_id", update_clinician),
        ("affiliation_id", update_affiliation),
    ],
)
def test_a_consultation_without_a_site_holds_its_exact_referring_party(
    consultation_args, accessioner, supervisor, pathologist, field, retire
):
    args = consultation_args(site=None)
    party = source_party(accessioner, args["client"].pk, None, args["ordering_clinician"].pk)
    args["consultation"]["party"] = party
    case = accession_case(actor=accessioner, **args)
    draft = diagnose(case, pathologist, supervisor)
    claim = review_evidence(pathologist, case.pk, draft.pk, removing=True)
    act = partial(remove, pathologist, draft, expected_review=claim)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            retire(
                actor=supervisor,
                expected_revision=1,
                reason=REASON,
                is_active=False,
                **{field: party[field]},
            )
            attempt = waiting(pool, act)
        with pytest.raises(ValidationError) as stale:
            attempt.result(timeout=WAIT)
        assert stale.value.code == "stale"
    # Only original signature requires an active party. A new review still allows drafting.
    assert draft.revisions.count() == events().count() == 1
    claim = review_evidence(pathologist, case.pk, draft.pk, removing=True)
    assert remove(pathologist, draft, expected_review=claim).revision == 2


@pytest.mark.parametrize("new_site", [False, True], ids=["same-party", "new-site"])
def test_a_replacement_source_requires_fresh_directory_locks(
    consultation_draft, accessioner, pathologist, new_site
):
    case, draft = consultation_draft
    details = source_details(accessioner, case)
    if new_site:
        site = ClientSite.objects.create(client=case.client, code="RED", name="Red office")
        details["party"] = source_party(
            accessioner, case.client_id, site.pk, case.ordering_clinician_id
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct_source(**details)
            # Deliberately give the worker the *new* token. Only the old source is
            # visible on its connection when it selects which directory rows to hold.
            claim = review_evidence(pathologist, case.pk, draft.pk, removing=True)
            attempt = waiting(pool, partial(remove, pathologist, draft, expected_review=claim))
        with pytest.raises(ValidationError) as stale:
            attempt.result(timeout=WAIT)
        assert stale.value.code == "stale"
    assert draft.revisions.count() == events().count() == 1
    assert remove(pathologist, draft, expected_review=claim).revision == 2


def test_reassignment_during_the_directory_wait_still_refuses_the_previous_pathologist(
    consultation_draft, supervisor, pathologist, pathologist_two
):
    case, draft = consultation_draft
    claim = review_evidence(pathologist, case.pk, draft.pk, removing=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            revise_site(supervisor, case, name="Revised example office")
            attempt = waiting(pool, partial(remove, pathologist, draft, expected_review=claim))
            assign_case(
                actor=supervisor,
                case_id=case.pk,
                pathologist=pathologist_two,
                seen=case.assignments.get().pk,
                reason="Example handoff.",
            )
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
        assert refused.value.code == "not_yours"
    assert draft.revisions.count() == events().count() == 1


def test_a_changed_site_refreshes_the_editor_and_keeps_the_local_diagnosis(
    consultation_args, accessioner, supervisor, pathologist, client
):
    case = accession_case(actor=accessioner, **consultation_args())
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    client.force_login(pathologist)
    url = reverse("signout:diagnosis-new", args=[case.pk])
    opened = client.get(url).context["form"].initial
    data = opened | {"parts": [str(case.parts.get().pk)], "text": LOCAL}
    site = revise_site(supervisor, case, name="Revised example office")
    refused = client.post(url, data)
    form = refused.context["form"]
    assert REVIEW_CHANGED in form.non_field_errors() and site.name.encode() in refused.content
    assert form["text"].value() == LOCAL and form["parts"].value() == data["parts"]
    assert form["review"].value() != opened["review"]
    assert not case.diagnoses.exists() and not events().exists()
    assert client.post(url, data | {"review": form["review"].value()}).status_code == 302
    assert case.diagnoses.get().text == LOCAL and events("diagnosis.drafted").count() == 1
