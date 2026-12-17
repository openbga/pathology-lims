"""Case links from requisition follow-up, written authorizations and label issues."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from access_review import activity, selectors, services
from access_review.models import Finding
from attachments.services import withdraw_attachment
from cases.models import CaseCorrection
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import access
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.microtomy import Cut, cut_slides
from histology.models import Block
from labels.models import LabelIssue, LabelKind
from labels.services import ISSUED, REPRINTED, issue_labels
from labels.tests.helpers import configure, selected
from requisitions.models import Deficiency
from requisitions.services import attach_authorization
from requisitions.tests.conftest import *  # noqa: F403 - accession, grossing and PDF fixtures
from requisitions.tests.helpers import authorizing, contact, decided, oral, raised, withdrawing

from .test_activity import DEFAULT, read
from .test_merges import entries, event_key
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db


def test_case_activity_follows_the_patient_at_each_change_across_a_move_and_merge(
    reader,
    supervisor,
    accessioner,
    participant,
    patient,
    other_patient,
    duplicate,
    case,
    parts,
    grossed,
    he,
    reason,
    renderer,
):
    block = Block.objects.get(part=parts[0], number=1)
    cut_slides(
        actor=supervisor, case_id=case.pk, cuts=[Cut(block.pk, 1, 1)], kind="initial", stain=he.pk
    )
    issue = raised(accessioner, case, reason, parts[0])
    call = contact(accessioner, issue, participant)
    request = oral(accessioner, case)
    (file,) = attach_authorization(**authorizing(supervisor, request))
    for kind in LabelKind:
        configure(supervisor, kind)
        issue_labels(**selected(supervisor, case, kind))
    first = {
        event_key("deficiency.raised", issue),
        event_key("requisition.contact", call),
        event_key("oral_request.recorded", request),
        event_key("attachment.added", file),
        *(event_key(ISSUED, row) for row in LabelIssue.objects.all()),
    }
    assert len(first) == 7

    move(supervisor, case.pk, other_patient)
    first_move = event_key("case.moved", case)
    # This later entry records an earlier conversation. The reviewer sees who recorded it,
    # at the time of the change, even though a colleague placed the call before the move.
    effort = contact(supervisor, request, staff_id=accessioner.pk, occurred_at=case.received_at)
    withdraw_attachment(**withdrawing(supervisor, request, file))
    reprint = "Synthetic reprint after checking the case."
    for kind in LabelKind:
        issue_labels(**selected(supervisor, case, kind), reason=reprint)
    middle = {
        event_key("requisition.contact", effort),
        event_key("attachment.withdrawn", file),
        *(event_key(REPRINTED, row) for row in LabelIssue.objects.filter(ordinal=2)),
    }
    assert len(middle) == 5

    joined = merge(supervisor, duplicate, other_patient)
    second_move = event_key("case.moved", case, after__merge=joined.pk)
    decision = decided(accessioner, issue, "reject", reviewed_material=True)
    last = {
        event_key("deficiency.decided", decision),
        event_key("part.rejected", decision.rejections.get()),
    }
    reports = [
        entries(reader, patient=p.pk, source="change") for p in (patient, other_patient, duplicate)
    ]
    for report, expected in zip(reports, (first, middle, last), strict=True):
        assert report.keys() & (first | middle | last) == expected
        for key in expected:
            assert report[key]["case_id"] == case.pk
            assert report[key]["case_number"] == case.number and report[key]["inferred"]
    before, between, after = reports
    assert between[event_key("requisition.contact", effort)]["person_id"] == supervisor.pk
    assert before[first_move] == between[first_move] and first_move not in after
    assert between[second_move] == after[second_move] and second_move not in before
    for secret in (
        participant.name,
        patient.family_name,
        issue.note,
        decision.note,
        file.original_name,
        file.sha256,
        reprint,
    ):
        assert secret not in str(reports)


def test_changes_stay_on_the_right_side_of_a_move_when_the_application_clock_is_wrong(
    reader, supervisor, patient, other_patient, case, reason, renderer, monkeypatch
):
    configure(supervisor)
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        (now,) = cursor.fetchone()
    with monkeypatch.context() as ahead:
        ahead.setattr(timezone, "now", lambda: now + timedelta(minutes=5))
        issue = raised(supervisor, case, reason)
        issue_labels(**selected(supervisor, case))
    moved = move(supervisor, case.pk, other_patient)
    with monkeypatch.context() as behind:
        behind.setattr(timezone, "now", lambda: now - timedelta(minutes=5))
        decision = decided(supervisor, issue)
        issue_labels(**selected(supervisor, case), reason="Synthetic correction after the move.")

    first, second = LabelIssue.objects.order_by("ordinal")
    assert first.issued_at > moved.recorded_at > second.issued_at
    before = {event_key("deficiency.raised", issue), event_key(ISSUED, first)}
    after = {event_key("deficiency.decided", decision), event_key(REPRINTED, second)}
    for owner, expected in ((patient, before), (other_patient, after)):
        report = entries(reader, patient=owner.pk, source="change")
        assert report.keys() & (before | after) == expected
        assert all(report[key]["inferred"] for key in expected)


def test_follow_up_and_bench_pages_keep_the_patient_seen_before_the_response_write(
    client,
    supervisor,
    reader,
    patient,
    other_patient,
    case,
    grossed,
    monkeypatch,
):
    request = oral(supervisor, case)
    (file,) = attach_authorization(**authorizing(supervisor, request))
    block = Block.objects.get(number=1)
    paths = (
        reverse("requisitions:solicit", args=[case.pk, request.pk]),
        reverse("requisitions:authorization-withdraw", args=[case.pk, request.pk, file.pk]),
        reverse("histology:withdraw", args=[case.pk, block.pk]),
        reverse("labels:print", args=[case.pk, "cassette"]),
        reverse("attachments:download", args=[file.pk]),
    )
    client.force_login(supervisor)
    write = access.write
    expected = {patient.pk: set(), other_patient.pk: set()}
    for i, path in enumerate(paths):
        current, following = (patient, other_patient) if i % 2 == 0 else (other_patient, patient)

        def move_then_write(request, records, destination=following):
            move(supervisor, case.pk, destination)
            write(request, records)

        monkeypatch.setattr(access, "write", move_then_write)
        response = client.get(path)
        assert response.status_code == 200
        note = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
        assert note.patient_at_read_id == current.pk
        assert note.kind == (AccessKind.FILE if path == paths[-1] else AccessKind.RECORD)
        expected[current.pk].add(("read", str(note.pk)))
    for pk, keys in expected.items():
        report = entries(reader, patient=pk, source="read")
        assert report.keys() == keys
        assert all(row["case_id"] == case.pk and not row["inferred"] for row in report.values())


def test_ambiguous_activity_stays_out_of_patient_reports_and_setup_has_no_case(
    supervisor,
    reader,
    case,
    patient,
    other_patient,
    reason,
):
    issue = raised(supervisor, case, reason)
    configure(supervisor)
    move(supervisor, case.pk, other_patient)
    instant = CaseCorrection.objects.get(case=case).recorded_at
    # An older writer supplied this exact timestamp. The tie gives no reliable ordering.
    tied = AuditEvent.objects.create(
        actor=supervisor,
        occurred_at=instant,
        object_type="requisitions.deficiency",
        object_id=str(issue.pk),
        action="deficiency.synthetic",
        after={"case": case.pk, "patient": patient.pk},
    )
    assert tied.occurred_at == instant
    uncertain = read(reader, issue)
    unknown = {("change", str(tied.pk)), ("read", str(uncertain.pk))}
    all_rows = entries(reader)
    for key in unknown:
        assert all_rows[key]["case_number"] == case.number and all_rows[key]["patient"] is None
    for person in (patient, other_patient):
        assert not unknown.intersection(entries(reader, patient=person.pk))
    setup_types = {"labels.labellayout", "requisitions.deficiencyreason"}
    setup = [row for row in all_rows.values() if row["type"] in setup_types]
    assert len(setup) == 2
    assert all(row["patient"] is None and row["case_id"] is None for row in setup)


@pytest.mark.confirmation
def test_reviewer_must_see_changed_attribution_again_before_signing(
    client,
    reader,
    supervisor,
    patient,
    other_patient,
    case,
    other_case,
    reason,
):
    issue = raised(supervisor, case, reason)
    client.force_login(reader)
    path = url("patient", patient.pk) + "?record_type=requisitions.deficiency"
    address, stale, initial = form_for(client, path)
    assert initial["rows"][0]["key"] == str(issue.pk) and not initial["rows"][0]["inferred"]
    move(supervisor, case.pk, other_patient)
    assert services.STALE.encode() in main(client.post(address, stale))
    assert not Finding.objects.exists()
    address, valid, current = form_for(client, path)
    assert current["rows"][0]["inferred"]
    # A later matching entry on another case is outside the page the reviewer signed.
    raised(supervisor, other_case, reason)
    assert len(entries(reader, patient=patient.pk, record_type="requisitions.deficiency")) == 2
    assert client.post(address, valid).status_code == 302
    assert selectors.signed_facts(reader, Finding.objects.get())["rows"] == current["rows"]


def test_contact_filter_follows_only_its_own_subject_on_different_cases(
    reader, supervisor, case, other_case, patient, other_patient, reason
):
    move(supervisor, case.pk, other_patient)
    issue = raised(supervisor, other_case, reason)
    request = oral(supervisor, case)
    for subject, expected, unrelated in (
        (issue, patient, other_patient),
        (request, other_patient, patient),
    ):
        call = contact(supervisor, subject)
        filters = {"record_type": "requisitions.contact", "record": str(call.pk)}
        (row,) = entries(reader, patient=expected.pk, **filters).values()
        assert row["case_id"] == subject.case_id and row["patient"]["pk"] == expected.pk
        assert not entries(reader, patient=unrelated.pk, **filters)


def test_case_activity_only_for_reviewers_and_bounded_on_a_full_page(
    reader,
    supervisor,
    review_grant,
    make_user,
    clinic,
    case,
    patient,
    reason,
):
    scope = DEFAULT | {
        "record_type": "requisitions.deficiency",
        "patient": patient.pk,
        "per_page": 100,
    }
    portal = make_user("portal-review", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    for denied in (supervisor, portal):
        with pytest.raises(PermissionDenied):
            activity.count(denied, scope)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, scope)
    issues = Deficiency.objects.bulk_create(
        [
            Deficiency(
                case=case,
                reason=reason,
                reason_name=reason.name,
                reason_revision=reason.revision,
                note="Private synthetic note.",
                holding=False,
                specimen_failure=False,
                raised_by=supervisor,
            )
            for _ in range(103)
        ]
    )
    AuditEvent.objects.bulk_create(
        [
            AuditEvent(
                actor=supervisor,
                object_type="requisitions.deficiency",
                object_id=str(issue.pk),
                action="deficiency.raised",
                after={"note": issue.note},
            )
            for issue in issues
        ]
    )
    assert activity.count(reader, scope) == len(issues)
    with CaptureQueriesContext(connection) as queries:
        rows = selectors.selection(reader, scope)["rows"]
    assert len(queries) <= 10
    assert len({row["key"] for row in rows}) == 100
    assert all(row["patient"]["pk"] == patient.pk and row["case_id"] == case.pk for row in rows)
    assert issues[0].note not in str(rows)
    sql = " ".join(query["sql"] for query in queries)
    for field in ("family_name", "given_names", "birth_date", "client_name", "container_label"):
        assert field not in sql
