"""Ordinary post-release requests at the boundary with case corrections (review round 3, the
reviewer's module adopted; SO04: the four correction writers refuse a closed case through
cases.services.refuse_closed under their own case lock). Synthetic data only."""

import pytest
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.urls import reverse

from cases import status
from cases.models import Case, CaseCorrection, Part
from cases.services import CANCELLED, closed_stage
from cases.tests import issued
from cases.tests.test_correction_pages import details, other, part_details  # noqa: F401 - fixture
from cases.tests.test_correction_services import cancel, correct, correct_part, move
from core.models import AuditEvent, SignOff
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import sign
from signout.models import Assignment, DiagnosisRevision
from signout.tests.diagnosis_helpers import post_diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]
REASON = "Synthetic requisition withdrawn."
ENTERED = "Synthetic correction typed before release."


def snapshot(case):
    version = ReportVersion.objects.with_content().filter(report__case=case).values()
    files = ReportFile.objects.with_pdf().filter(version__report__case=case).values()
    return (
        list(Case.objects.filter(pk=case.pk).values()),
        list(Part.objects.filter(case=case).order_by("pk").values()),
        list(CaseCorrection.objects.filter(case=case).order_by("pk").values()),
        list(Assignment.objects.filter(case=case).order_by("pk").values()),
        list(DiagnosisRevision.objects.filter(diagnosis__case=case).order_by("pk").values()),
        list(version),
        list(files),
        list(SignOff.objects.order_by("pk").values()),
        AuditEvent.objects.count(),
    )


@pytest.mark.parametrize("stage", ["signed_out", "cancelled"])
def test_correction_writers_preserve_closure_and_report_the_stage(
    stage,
    drafted,
    signer,
    supervisor,
    other,  # noqa: F811 - shared fixture
):
    if stage == "signed_out":
        sign(signer, drafted)
    else:
        issued.cancel_case(actor=supervisor, case_id=drafted.pk, reason=REASON)
    part = drafted.parts.order_by("sequence").first()
    frozen = snapshot(drafted)
    observed = {}
    for action, write in {
        "correct details": lambda: correct(
            supervisor, drafted, details={"submitter_reference": "EX-33"}
        ),
        "correct part": lambda: correct_part(supervisor, drafted, part, site_text="Example site"),
        "move": lambda: move(supervisor, drafted, drafted.patient, other),
        "cancel": lambda: cancel(supervisor, drafted),
    }.items():
        with pytest.raises(ValidationError) as refused:
            write()
        assert snapshot(drafted) == frozen, action
        observed[action] = (closed_stage(refused.value), refused.value.messages)
    assert all(actual == stage for actual, words in observed.values()), observed


def opened_pages(client, drafted, supervisor, other):  # noqa: F811 - shared fixture
    """The four correction pages, opened now: (route, args, what each would post)."""
    client.force_login(supervisor)
    part = drafted.parts.order_by("sequence").first()
    requests = [
        (
            "cases:correct",
            [drafted.pk],
            details(drafted, by=supervisor, submitter_reference="EX-33"),
        ),
        (
            "cases:correct-part",
            [drafted.pk, part.pk],
            part_details(part, by=supervisor, site_text="Example site"),
        ),
        ("cases:cancel", [drafted.pk], {"reason": ENTERED, "expected_revision": drafted.revision}),
        ("cases:move", [drafted.pk], {"step": "move", "confirm": "on", "reason": ENTERED}),
    ]
    for route, args, data in requests:
        url = reverse(route, args=args)
        opened = client.get(url)
        assert opened.status_code == 200
        if route == "cases:move":
            opened = client.post(
                url,
                {
                    "step": "choose",
                    "patient_lookup": other.number,
                    "patient": f"{other.pk}.{other.revision}",
                },
            )
        data["shown"] = opened.context["form"]["shown"].value()
        data["reason"] = ENTERED
    return requests


def test_correction_pages_opened_before_release_explain_the_refusal(
    client,
    drafted,
    signer,
    supervisor,
    other,  # noqa: F811 - shared fixture
):
    requests = opened_pages(client, drafted, supervisor, other)
    issued_version = sign(signer, drafted)
    frozen = snapshot(drafted)
    messages = {}
    for route, args, data in requests:
        page = client.post(reverse(route, args=args), data, follow=True)
        assert page.status_code == 200 and snapshot(drafted) == frozen, route
        words = page.content.decode()
        messages[route] = (
            "signed out" in words.lower(),
            ENTERED in words,
            reverse("cases:detail", args=[drafted.pk]) in words,
        )
    assert all(all(result) for result in messages.values()), messages
    assert client.get(reverse("reports:version", args=[issued_version.number])).status_code == 200


def test_correction_pages_opened_before_a_cancellation_answer_as_missing(
    client,
    drafted,
    supervisor,
    other,  # noqa: F811 - shared fixture
):
    # What the case corrections decided for a cancelled case's pages stays: they answer as missing.
    requests = opened_pages(client, drafted, supervisor, other)
    issued.cancel_case(actor=supervisor, case_id=drafted.pk, reason=REASON)
    frozen = snapshot(drafted)
    for route, args, data in requests:
        assert client.post(reverse(route, args=args), data).status_code == 404, route
    assert snapshot(drafted) == frozen


def test_registered_closed_stage_is_named_by_the_correction_page(
    client, drafted, supervisor, monkeypatch
):
    client.force_login(supervisor)
    path = reverse("cases:correct", args=[drafted.pk])
    opened = client.get(path)
    data = details(drafted, by=supervisor, submitter_reference="EX-33")
    data["shown"] = opened.context["form"]["shown"].value()
    # The same stage registration API used by the two shipped clinical stages.
    monkeypatch.setattr(status, "STAGES", list(status.STAGES))
    monkeypatch.setattr(status, "PRECEDING", list(status.PRECEDING))
    status.register_stage("archived", "Archived", Q(pk=drafted.pk), closed=True)
    assert status.status_of(supervisor, drafted) == "archived"
    answer = client.post(path, data)
    assert not CaseCorrection.objects.filter(case=drafted).exists()
    assert not ReportVersion.objects.filter(report__case=drafted).exists()
    notices = " ".join(answer.context["form"].non_field_errors())
    assert answer.status_code == 200 and "Archived" in notices, notices


@pytest.mark.parametrize("stage", ["signed_out", "cancelled"])
def test_draft_change_for_a_missing_draft_is_404_and_a_real_draft_stays_intact(
    client, drafted, signer, supervisor, stage
):
    draft = drafted.diagnoses.order_by("pk").first()
    if stage == "signed_out":
        sign(signer, drafted)
    else:
        issued.cancel_case(actor=supervisor, case_id=drafted.pk, reason=REASON)
    client.force_login(signer)
    frozen = snapshot(drafted)
    posted = {
        "revision": draft.revision,
        "parts": list(draft.links.values_list("part_id", flat=True)),
        "text": ENTERED,
        "microscopic": "",
        "comment": "",
    }
    missing = reverse("signout:diagnosis-edit", args=[drafted.pk, draft.pk + 9999])
    assert client.get(missing).status_code == client.post(missing, posted).status_code == 404
    real = reverse("signout:diagnosis-edit", args=[drafted.pk, draft.pk])
    refusal = post_diagnosis(client, real, posted)
    body = refusal.content.decode()
    assert (
        refusal.status_code == 200 and ENTERED in body and "Save the diagnosis</button>" not in body
    )
    if stage == "cancelled":
        record = reverse("cases:detail", args=[drafted.pk])
        assert CANCELLED in body and record in body
        assert REASON in client.get(record).content.decode()
    assert snapshot(drafted) == frozen
