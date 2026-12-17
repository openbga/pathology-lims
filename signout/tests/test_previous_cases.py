"""Previous-case readings, protected signed text, and attributed link changes."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.tests.conftest import PASSWORD
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.helpers import accession_case
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import grant_sign_out, sign
from signout.case_relations import change_relation, evidence, read_relation
from signout.diagnosis import save_diagnosis
from signout.models import PreviousCaseRelation
from signout.services import assign_case
from signout.tests.conftest import gross_all

pytestmark = pytest.mark.django_db


@pytest.fixture
def peers(accessioner, accession_args, assistant, received):
    def make(*, hours=-12, ready=False, **overrides):
        at = received + timedelta(hours=hours)
        case = accession_case(
            actor=accessioner,
            **accession_args(received_at=at, collected_on=timezone.localdate(at), **overrides),
        )
        if ready:
            gross_all(assistant, case)
        return case

    return make


@pytest.fixture
def editor(supervisor, viewer_pathologist, lab):
    def assign(case):
        assign_case(actor=supervisor, case_id=case.pk, pathologist=viewer_pathologist.pk, seen=None)
        return viewer_pathologist

    return assign


def _new(case):
    return reverse("signout:diagnosis-new", args=[case.pk])


def _case_reads(actor):
    return set(
        AccessRecord.objects.filter(
            account=actor, kind=AccessKind.RECORD, object_type="cases.case"
        ).values_list("object_id", "patient_at_read_id", "capacity")
    )


def _sign(actor, case, text, **details):
    grant_sign_out(actor)
    save_diagnosis(
        actor=actor,
        case_id=case.pk,
        parts=list(case.parts.values_list("pk", flat=True)),
        text=text,
        **details,
    )
    return sign(actor, case)


def test_signed_wording_uses_current_amendment_and_current_supplements(
    client,
    editor,
    peers,
    ready_case,
    synthetic_pdf,
    accession_args,
):
    prior = peers(ready=True, parts=accession_args()["parts"] * 2)
    other = peers(hours=-13, ready=True)
    later = peers(hours=0)
    actor = editor(ready_case)
    editor(prior)
    editor(other)
    original = _sign(
        actor,
        prior,
        "Synthetic original group",
        microscopic="PRIVATE MICRO",
        comment="PRIVATE COMMENT",
    )
    added = addendum(
        actor, prior, original, text="Synthetic signed supplement", results="Added result"
    )
    corrected = amendment(
        actor,
        prior,
        added,
        values=(
            ("diagnosis:A,B", "Synthetic amended group"),
            ("family_name", "ZzFictionalCorrectedName"),
        ),
    )
    save_diagnosis(
        actor=actor,
        case_id=other.pk,
        parts=list(other.parts.values_list("pk", flat=True)),
        text="PRIVATE UNSIGNED DRAFT",
    )
    client.force_login(actor)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(_new(ready_case))
    assert response.status_code == 200
    body = response.content.decode()
    for text in (
        prior.number,
        other.number,
        "Parts A, B",
        corrected.number,
        added.number,
        "Synthetic amended group",
        "Synthetic signed supplement",
        "Added result",
        "No signed report",
    ):
        assert text in body
    for text in (
        later.number,
        "Synthetic original group",
        "PRIVATE MICRO",
        "PRIVATE COMMENT",
        "ZzFictionalCorrectedName",
        "PRIVATE UNSIGNED DRAFT",
        "ZZ-ID-90417",
    ):
        assert text not in body
    assert response.context["previous_state"] == "shown"
    assert "no-store" in response["Cache-Control"]
    assert _case_reads(actor) == {
        (str(c.pk), c.patient_id, "laboratory") for c in (ready_case, prior, other)
    }
    assert list(
        AccessRecord.objects.filter(account=actor, object_type="reports.reportversion").values_list(
            "object_id", "patient_at_read_id"
        )
    ) == [(str(corrected.pk), prior.patient_id)]
    statement = next(q["sql"] for q in queries if "jsonb_array_elements" in q["sql"])
    assert "jsonb_build_array" in statement and "microscopic" not in statement
    assert "'patient'" not in statement and "'gross'" not in statement
    assert original.pk != corrected.pk
    [unsigned] = [row for row in response.context["previous_cases"] if not row["signed"]]
    # The editor extracts issued facts only. An explicit case open uses ordinary review access.
    accessed = client.get(unsigned["url"])
    assert b"PRIVATE UNSIGNED DRAFT" in accessed.content
    assert AccessRecord.objects.filter(
        request_ref=accessed["X-Request-ID"],
        object_id=str(other.pk),
        patient_at_read_id=other.patient_id,
        kind=AccessKind.RECORD,
    ).exists()


def test_numbers_and_direct_open_work_without_a_grant(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    pathologist,
    synthetic_pdf,
):
    prior = peers(ready=True)
    signer = editor(prior)
    _sign(signer, prior, "PRIVATE SIGNED TEXT")
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    client.force_login(pathologist)
    response = client.get(_new(ready_case))
    [shown] = response.context["previous_cases"]
    assert shown["number"] == prior.number
    assert shown["relation_url"] is None
    assert b"PRIVATE SIGNED TEXT" not in response.content
    assert not AccessRecord.objects.filter(object_type="reports.reportversion", account=pathologist)
    before = AccessRecord.objects.filter(account=pathologist, object_id=str(prior.pk)).count()
    assert client.get(shown["url"]).status_code == 200
    assert (
        AccessRecord.objects.filter(account=pathologist, object_id=str(prior.pk)).count()
        == before + 1
    )


@pytest.mark.confirmation
def test_confirm_before_selecting_any_signed_wording(
    client,
    editor,
    peers,
    ready_case,
    synthetic_pdf,
):
    prior = peers(ready=True)
    actor = editor(ready_case)
    editor(prior)
    _sign(actor, prior, "PRIVATE UNTIL CONFIRMED")
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    login = client.post(reverse("account_login"), {"login": actor.username, "password": PASSWORD})
    assert login.status_code == 302
    with CaptureQueriesContext(connection) as queries:
        response = client.get(_new(ready_case))
    assert response.context["previous_state"] == "confirm"
    assert b"PRIVATE UNTIL CONFIRMED" not in response.content
    assert not any("jsonb_array_elements" in q["sql"] for q in queries)
    assert not AccessRecord.objects.filter(object_type="reports.reportversion", account=actor)
    confirm = reverse("account-confirm-reveal")
    opened = client.post(confirm, {"next": _new(ready_case), "confirm_password": PASSWORD})
    assert opened.url == _new(ready_case)
    assert b"PRIVATE UNTIL CONFIRMED" in client.get(opened.url).content


def test_direct_previous_relation_marks_worklist_current(client, editor, peers, ready_case):
    prior = peers()
    actor = editor(ready_case)
    client.force_login(actor)

    response = client.get(reverse("signout:previous-relation", args=[ready_case.pk, prior.pk]))

    worklist_url = reverse("signout:worklist")
    assert response.status_code == 200
    assert (
        f'<a class="vr-navlink" href="{worklist_url}" aria-current="page">'.encode()
        in response.content
    )


def test_relation_change_and_withdrawal_keep_private_reason_and_exact_event(
    client,
    editor,
    peers,
    ready_case,
):
    prior = peers()
    actor = editor(ready_case)
    client.force_login(actor)
    [shown] = client.get(_new(ready_case)).context["previous_cases"]
    page = client.get(shown["relation_url"])
    assert page.status_code == 200
    initial = page.context["form"].initial
    plain = reverse("signout:previous-relation", args=[ready_case.pk, prior.pk])
    bad = client.post(plain, initial | {"reason": " "})
    assert bad.context["form"].errors["reason"]
    assert not PreviousCaseRelation.objects.exists()
    posted = client.post(plain, initial | {"reason": "Compare this synthetic accession."})
    assert posted.status_code == 302
    first = PreviousCaseRelation.objects.get()
    assert first.recorded_by_id == actor.pk
    assert first.case_patient_id == ready_case.patient_id
    assert first.prior_patient_id == prior.patient_id
    assert first.reason == "Compare this synthetic accession."
    event = AuditEvent.objects.get(object_type="signout.previouscaserelation")
    assert event.after == {"case": ready_case.pk, "prior_case": prior.pk} and event.reason == ""
    assert "no-store" in client.get(plain)["Cache-Control"]
    stale = client.post(plain, initial | {"reason": "Try the old action."})
    assert stale.status_code == 200
    assert b"The cases or their link changed" in stale.content
    assert PreviousCaseRelation.objects.count() == 1
    withdraw = client.get(plain).context["form"].initial
    assert withdraw["action"] == "withdraw"
    assert (
        client.post(plain, withdraw | {"reason": "Correct the selected association."}).status_code
        == 302
    )
    second = first.successor
    assert second.action == "withdraw" and second.previous_id == first.pk
    assert second.recorded_at >= first.recorded_at
    assert AccessRecord.objects.filter(
        object_type="signout.previouscaserelation",
        object_id=str(first.pk),
        kind=AccessKind.HISTORY,
        patient_at_read_id=first.case_patient_id,
    ).exists()


def test_relation_refuses_role_wrong_order_and_stale_claim(
    editor,
    peers,
    ready_case,
    make_user,
):
    prior = peers()
    actor = editor(ready_case)
    reading = read_relation(actor, ready_case.pk, prior.pk)
    with pytest.raises(ValidationError):
        read_relation(actor, ready_case.pk, peers(hours=0).pk)
    with pytest.raises(PermissionDenied):
        read_relation(make_user("rel-denied", "pathologist"), ready_case.pk, prior.pk)
    with pytest.raises(ValidationError, match="link changed"):
        change_relation(
            actor=actor,
            case_id=ready_case.pk,
            prior_id=prior.pk,
            reason="Example.",
            seen=evidence(actor, reading),
            action="withdraw",
        )
    assert not PreviousCaseRelation.objects.exists()


def _change(actor, case, prior, *, reason="Reviewed synthetic relation."):
    reading = read_relation(actor, case.pk, prior.pk)
    return change_relation(
        actor=actor,
        case_id=case.pk,
        prior_id=prior.pk,
        action=reading.action,
        reason=reason,
        seen=evidence(actor, reading),
    )


def test_merge_keeps_signed_identity_and_attributes_each_case_read(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    patient,
    other_patient,
    synthetic_pdf,
):
    from cases.tests.test_patient_merges import merge
    from reports.models import ReportFile

    prior = peers(patient=other_patient, ready=True)
    actor = editor(ready_case)
    editor(prior)
    issue = _sign(actor, prior, "Signed under earlier patient number.")
    original_checksum = ReportFile.objects.get(version_id=issue.pk).pdf_sha256
    client.force_login(actor)
    assert client.get(_new(ready_case)).context["previous_cases"] == []
    merge(supervisor, patient, other_patient)
    response = client.get(_new(ready_case))
    assert b"Signed under earlier patient number." in response.content
    assert other_patient.family_name.encode() not in response.content
    assert _case_reads(actor) == {
        (str(ready_case.pk), patient.pk, "laboratory"),
        (str(prior.pk), other_patient.pk, "laboratory"),
    }
    assert (
        AccessRecord.objects.get(
            object_type="reports.reportversion", object_id=str(issue.pk)
        ).patient_at_read_id
        == other_patient.pk
    )
    assert ReportFile.objects.get(version_id=issue.pk).pdf_sha256 == original_checksum
    assert _change(actor, ready_case, prior)
    assert PreviousCaseRelation.objects.get().prior_patient_id == other_patient.pk


def test_moving_both_cases_invalidates_old_links_even_if_they_match_again(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    other_patient,
    patient,
):
    from emergency.tests.test_case_moves_and_cancellations import move

    prior = peers()
    actor = editor(ready_case)
    client.force_login(actor)
    [shown] = client.get(_new(ready_case)).context["previous_cases"]
    first = _change(actor, ready_case, prior, reason="Former identity association.")
    move(supervisor, prior.pk, other_patient)
    assert client.get(shown["url"]).status_code == 404
    assert client.get(shown["relation_url"]).status_code == 404
    assert client.get(_new(ready_case)).context["previous_cases"] == []
    review = client.get(reverse("signout:case", args=[ready_case.pk]))
    assert "recorded_links" not in review.context
    assert b"Former identity association." not in review.content
    with pytest.raises(ValidationError, match="earlier histology or cytology case of this patient"):
        read_relation(actor, ready_case.pk, prior.pk)
    move(supervisor, ready_case.pk, other_patient)
    [fresh] = client.get(_new(ready_case)).context["previous_cases"]
    assert fresh["relation_action"] == "link"
    assert b"Former identity association." not in client.get(fresh["relation_url"]).content
    second = _change(actor, ready_case, prior)
    assert PreviousCaseRelation.objects.get(pk=second).previous_id == first
    assert set(PreviousCaseRelation.objects.values_list("case_patient_id", flat=True)) == {
        patient.pk,
        other_patient.pk,
    }
    for peer in (ready_case, prior):
        assert {(p, cap) for key, p, cap in _case_reads(actor) if key == str(peer.pk)} == {
            (patient.pk, "laboratory"),
            (other_patient.pk, "laboratory"),
        }


def test_audit_failure_rolls_back_the_link(monkeypatch, editor, peers, ready_case):
    from signout import case_relations

    actor = editor(ready_case)
    prior = peers()

    def fail(**kwargs):
        raise RuntimeError("Synthetic audit write failure.")

    monkeypatch.setattr(case_relations, "record_event", fail)
    with pytest.raises(RuntimeError, match="Synthetic audit write failure"):
        _change(actor, ready_case, prior)
    assert not PreviousCaseRelation.objects.exists()


def test_link_constraints_and_reversal_guard(editor, peers, ready_case):
    from importlib import import_module

    from django.db import DatabaseError, IntegrityError, transaction

    migration = import_module("signout.migrations.0006_previous_case_relation")
    actor = editor(ready_case)
    prior = peers()
    # Execute the actual empty reversal, then restore its functions and triggers.
    with connection.cursor() as cursor:
        cursor.execute(migration.REVERSE)
        cursor.execute(migration.RULES)
    saved = PreviousCaseRelation.objects.get(pk=_change(actor, ready_case, prior))
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        PreviousCaseRelation.objects.filter(pk=saved.pk).update(reason="Rewrite the reason.")
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        saved.delete()
    with pytest.raises(IntegrityError, match="current link state"), transaction.atomic():
        PreviousCaseRelation.objects.create(
            case_id=saved.case_id,
            prior_id=saved.prior_id,
            case_patient_id=saved.case_patient_id,
            prior_patient_id=saved.prior_patient_id,
            action="link",
            reason="Duplicate.",
            recorded_by=actor,
            recorded_at=timezone.now(),
        )
    with (
        pytest.raises(DatabaseError, match="recorded previous-case link history"),
        transaction.atomic(),
    ):
        with connection.cursor() as cursor:
            cursor.execute(migration.REVERSE)


@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_record_the_reviewed_link_once(editor, peers, ready_case):
    from signout.tests.test_concurrency import fresh, kinds, race

    actor = editor(ready_case)
    prior = peers()
    selection = read_relation(actor, ready_case.pk, prior.pk)
    seen = evidence(actor, selection)

    def submit():
        return change_relation(
            actor=fresh(actor),
            case_id=ready_case.pk,
            prior_id=prior.pk,
            action="link",
            reason="One reviewed association.",
            seen=seen,
        )

    assert sorted(kinds(race([submit, submit]))) == ["ok", "refused"]
    assert PreviousCaseRelation.objects.count() == 1
    assert AuditEvent.objects.filter(object_type="signout.previouscaserelation").count() == 1


def test_previous_case_queries_stay_flat_at_forty(
    client,
    editor,
    peers,
    ready_case,
    synthetic_pdf,
    make_user,
    supervisor,
):
    actor = editor(ready_case)
    prior = peers(ready=True)
    editor(prior)
    _sign(actor, prior, "Signed comparison.")
    _change(actor, ready_case, prior)
    client.force_login(actor)
    review_url = reverse("signout:case", args=[ready_case.pk])
    assert client.get(_new(ready_case)).status_code == 200
    with CaptureQueriesContext(connection) as one:
        first = client.get(_new(ready_case))
    with CaptureQueriesContext(connection) as one_link:
        first_review = client.get(review_url)
    # Use five signers so each review uses the real sign-out password check within its limit.
    signers = [make_user(f"previous-case-load-{index}", "pathologist") for index in range(5)]
    for index in range(39):
        more = peers(ready=True)
        author = signers[index // 8]
        assign_case(actor=supervisor, case_id=more.pk, pathologist=author.pk, seen=None)
        _sign(author, more, f"Signed synthetic comparison {index}.")
        _change(actor, ready_case, more)
    with CaptureQueriesContext(connection) as forty:
        many = client.get(_new(ready_case))
    with CaptureQueriesContext(connection) as forty_links:
        many_review = client.get(review_url)
    assert len(first.context["previous_cases"]) == 1
    assert len(many.context["previous_cases"]) == 40
    assert len(forty) <= len(one) + 1
    assert len(first_review.context["recorded_links"]) == 1
    assert len(many_review.context["recorded_links"]) == 40
    assert len(forty_links) <= len(one_link) + 1


def test_access_review_keeps_both_original_subjects_after_move(
    editor,
    peers,
    ready_case,
    supervisor,
    patient,
    other_patient,
    make_user,
    synthetic_pdf,
    female,
):
    from datetime import date

    from django.contrib.auth.models import Permission

    from access_review import activity, selectors
    from access_review.tests.test_activity import DEFAULT
    from accounts.roles import REVIEW_ACCESS_CAPABILITY
    from cases.tests.test_patient_merges import merge
    from emergency.tests.test_case_moves_and_cancellations import move
    from patients.models import Patient
    from patients.services import create_patient

    prior = peers(patient=other_patient, ready=True)
    actor = editor(ready_case)
    editor(prior)
    _sign(actor, prior, "Synthetic finding attributed to original case.")
    merge(supervisor, patient, other_patient)
    changed = _change(actor, ready_case, prior, reason="Private reason in signed history test.")
    later_patient = Patient.objects.get(
        pk=create_patient(
            actor=supervisor,
            sex=female,
            family_name="Zzthird",
            given_names="Qqthird",
            birth_date=date(1983, 3, 3),
        ).pk
    )
    move(supervisor, ready_case.pk, later_patient)

    reviewer = make_user("previous-case-reviewer", "billing")
    reviewer.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts",
            codename=REVIEW_ACCESS_CAPABILITY,
        )
    )
    scope = DEFAULT | {"record_type": "signout.previouscaserelation", "record": str(changed)}
    for record in (patient, other_patient):
        ours = scope | {"patient": record.pk}
        [entry] = selectors.selection(reviewer, ours)["rows"]
        assert activity.count(reviewer, ours) == 1
        assert entry["case_number"] == ready_case.number
        assert entry["prior_case_number"] == prior.number
        assert entry["patient"]["number"] == patient.number
        assert entry["prior_case_patient"]["number"] == other_patient.number
        assert entry["previous"] is None
        assert entry["person_id"] == actor.pk
        assert "Private reason" not in str(entry)
    assert not selectors.selection(reviewer, scope | {"patient": later_patient.pk})["rows"]


def test_linked_open_validates_each_claim_value_and_preserves_normal_access(
    client,
    editor,
    peers,
    ready_case,
    make_user,
):
    prior = peers()
    actor = editor(ready_case)
    client.force_login(actor)
    [shown] = client.get(_new(ready_case)).context["previous_cases"]
    link = shown["url"]
    base = reverse("signout:case", args=[prior.pk])
    assert client.get(base).status_code == 200
    assert client.get(link).status_code == 200
    for path in (
        link + "&previous_from=" + str(ready_case.pk),
        link + "&previous_claim=twice",
        base + "?previous_from=bad&previous_claim=bad",
        base + "?previous_claim=missing_source",
        base + "?previous_from=9223372036854775808&previous_claim=bad",
    ):
        assert client.get(path).status_code == 404
    client.force_login(make_user("staff-other-previous", "pathologist", grant=True))
    assert client.get(base).status_code == 200
    assert client.get(link).status_code == 404


@pytest.mark.confirmation
def test_signed_case_link_history_survives_merge_and_signout_with_current_consent(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    patient,
    other_patient,
    synthetic_pdf,
):
    from django.contrib.auth.models import Permission

    from accounts.roles import PATIENT_CAPABILITY
    from cases.tests.test_patient_merges import merge
    from reports.models import ReportFile

    prior = peers(ready=True)
    actor = editor(ready_case)
    editor(prior)
    earlier = _sign(actor, prior, "Earlier synthetic case signed.")
    frozen_prior = ReportFile.objects.get(version_id=earlier.pk).pdf_sha256
    link = _change(actor, ready_case, prior, reason="Private reason recorded before sign-out.")
    anchor_url = reverse("signout:case", args=[ready_case.pk])
    client.force_login(actor)
    [before] = client.get(anchor_url).context["recorded_links"]
    assert before["events"][0].reason == "Private reason recorded before sign-out."
    client.logout()

    merge(supervisor, other_patient, patient)
    signed_anchor = _sign(actor, ready_case, "Current synthetic case signed.")
    frozen_anchor = ReportFile.objects.get(version_id=signed_anchor.pk).pdf_sha256
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    assert (
        client.post(
            reverse("account_login"), {"login": actor.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    with CaptureQueriesContext(connection) as compared:
        limited = client.get(anchor_url)
    assert limited.context["confirm_link_history"]
    assert b"Private reason recorded before sign-out." not in limited.content
    assert not any('"signout_previouscaserelation"."reason"' in query["sql"] for query in compared)
    assert not AccessRecord.objects.filter(
        request_ref=limited["X-Request-ID"], kind=AccessKind.HISTORY
    )
    confirmed = client.post(
        reverse("account-confirm-reveal"), {"next": anchor_url, "confirm_password": PASSWORD}
    )
    assert confirmed.url == anchor_url
    assert client.get(before["url"]).status_code == 404

    shown = client.get(anchor_url)
    [recovered] = shown.context["recorded_links"]
    assert recovered["number"] == prior.number
    assert recovered["state"] == "Linked"
    assert b"Private reason recorded before sign-out." in shown.content
    assert b"Withdraw link" not in shown.content
    assert "no-store" in shown["Cache-Control"]
    assert set(
        AccessRecord.objects.filter(request_ref=shown["X-Request-ID"]).values_list(
            "object_type",
            "object_id",
            "patient_at_read_id",
            "kind",
        )
    ) == {
        ("cases.case", str(ready_case.pk), other_patient.pk, AccessKind.RECORD),
        ("cases.case", str(prior.pk), patient.pk, AccessKind.RECORD),
        ("signout.previouscaserelation", str(link), patient.pk, AccessKind.HISTORY),
    }
    assert client.get(recovered["url"]).status_code == 200
    assert (
        client.get(reverse("signout:previous-relation", args=[ready_case.pk, prior.pk])).status_code
        == 404
    )
    assert ReportFile.objects.get(version_id=earlier.pk).pdf_sha256 == frozen_prior
    assert ReportFile.objects.get(version_id=signed_anchor.pk).pdf_sha256 == frozen_anchor

    grant = Permission.objects.get(content_type__app_label="accounts", codename=PATIENT_CAPABILITY)
    actor.user_permissions.remove(grant)
    denied = client.get(anchor_url)
    assert b'id="previous-case-link-history-heading"' not in denied.content
    assert b"Private reason recorded before sign-out." not in denied.content
    assert client.get(recovered["url"]).status_code == 200
    assert client.get(reverse("signout:case", args=[prior.pk])).status_code == 200


def test_cancelled_prior_disappears_from_readback(
    client,
    editor,
    peers,
    ready_case,
    accessioner,
):
    from emergency.tests.test_case_moves_and_cancellations import cancel

    prior = peers()
    actor = editor(ready_case)
    _change(actor, ready_case, prior, reason="Link before cancellation.")
    client.force_login(actor)
    anchor_url = reverse("signout:case", args=[ready_case.pk])
    [shown] = client.get(anchor_url).context["recorded_links"]
    cancel(accessioner, prior.pk)
    assert b"Link before cancellation." not in client.get(anchor_url).content
    assert client.get(shown["url"]).status_code == 404
    assert PreviousCaseRelation.objects.count() == 1


@pytest.mark.confirmation
def test_relation_entry_needs_no_confirmation_but_existing_history_does(
    client,
    editor,
    peers,
    ready_case,
    monkeypatch,
):
    from core import reveal_confirmation

    prior = peers()
    actor = editor(ready_case)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    seen_calls = []
    decide = reveal_confirmation.may_reveal

    def observed(request):
        seen_calls.append(request.path)
        return decide(request)

    monkeypatch.setattr(reveal_confirmation, "may_reveal", observed)
    assert (
        client.post(
            reverse("account_login"), {"login": actor.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    url = reverse("signout:previous-relation", args=[ready_case.pk, prior.pk])
    empty = client.get(url)
    assert not empty.context["confirm_link_history"]
    assert not seen_calls
    reason = "Private rationale retained after the link."
    assert client.post(url, empty.context["form"].initial | {"reason": reason}).status_code == 302
    pending = client.get(url)
    assert pending.context["confirm_link_history"]
    assert pending.context["form"].initial["action"] == "withdraw"
    assert reason.encode() not in pending.content
    assert seen_calls == [url]
    assert not AccessRecord.objects.filter(
        request_ref=pending["X-Request-ID"], kind=AccessKind.HISTORY
    )

    assert (
        client.post(
            url, pending.context["form"].initial | {"reason": "The intended case was different."}
        ).status_code
        == 302
    )
    confirmed = client.post(
        reverse("account-confirm-reveal"), {"next": url, "confirm_password": PASSWORD}
    )
    assert confirmed.url == url
    shown = client.get(url)
    assert reason.encode() in shown.content
    assert (
        AccessRecord.objects.filter(
            request_ref=shown["X-Request-ID"], kind=AccessKind.HISTORY
        ).count()
        == 2
    )


@pytest.mark.parametrize("editing", [False, True], ids=["add", "change"])
@pytest.mark.parametrize("when", ["move", "return", "merge", "during-save"])
def test_editor_refuses_another_patient_assignment_with_unchanged_draft_and_pathologist(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    patient,
    other_patient,
    editing,
    when,
    monkeypatch,
):
    from cases.tests.test_patient_merges import merge
    from emergency.tests.test_case_moves_and_cancellations import move
    from signout import diagnosis_views
    from signout.models import Assignment, Diagnosis

    old = peers()
    new = peers(patient=other_patient)
    actor = editor(ready_case)
    part_ids = list(ready_case.parts.values_list("pk", flat=True))
    existing = (
        save_diagnosis(
            actor=actor, case_id=ready_case.pk, parts=part_ids, text="Existing synthetic draft."
        )
        if editing
        else None
    )
    url = (
        reverse("signout:diagnosis-edit", args=[ready_case.pk, existing.pk])
        if editing
        else _new(ready_case)
    )
    assignment = Assignment.objects.get(case_id=ready_case.pk).pk
    client.force_login(actor)
    opened = client.get(url)
    assert old.number.encode() in opened.content and new.number.encode() not in opened.content
    original = opened.context["form"].initial
    typed = "Entered against the earlier patient reading."
    posted = {**original, "parts": part_ids, "text": typed}
    if when == "merge":
        merge(supervisor, other_patient, patient)
    elif when == "during-save":
        real = diagnosis_views.save_diagnosis

        def changed_during_save(**data):
            move(supervisor, ready_case.pk, other_patient)
            monkeypatch.setattr(diagnosis_views, "save_diagnosis", real)
            return real(**data)

        monkeypatch.setattr(diagnosis_views, "save_diagnosis", changed_during_save)
    else:
        move(supervisor, ready_case.pk, other_patient)
        if when == "return":
            move(supervisor, ready_case.pk, patient)

    refused = client.post(url, posted)
    assert refused.status_code == 409
    for private in (typed, old.number, new.number, "Existing synthetic draft."):
        assert private.encode() not in refused.content
    assert b"Reopen the diagnosis editor" in refused.content
    assert client.post(url, posted).status_code == 409
    assert Assignment.objects.get(case_id=ready_case.pk).pk == assignment
    if editing:
        existing.refresh_from_db()
        assert existing.revision == 1 and existing.text == "Existing synthetic draft."
    else:
        assert not Diagnosis.objects.filter(case_id=ready_case.pk)

    fresh = client.get(refused.context["restart"])
    refreshed = fresh.context["form"].initial
    assert refreshed["patient_context"] != original["patient_context"]
    assert (
        client.post(
            url, {**refreshed, "parts": part_ids, "text": "Reviewed against the current case."}
        ).status_code
        == 302
    )


@pytest.mark.parametrize("duplicate", [False, True], ids=["missing", "duplicate"])
def test_draft_save_requires_exactly_one_patient_context(
    client, editor, peers, ready_case, synthetic_pdf, duplicate
):
    prior = peers(ready=True)
    actor = editor(ready_case)
    editor(prior)
    signed = "Synthetic wording from the earlier signed case."
    _sign(actor, prior, signed)
    saved = "Synthetic wording already saved in the current draft."
    draft = save_diagnosis(
        actor=actor,
        case_id=ready_case.pk,
        parts=list(ready_case.parts.values_list("pk", flat=True)),
        text=saved,
    )
    client.force_login(actor)
    url = reverse("signout:diagnosis-edit", args=[ready_case.pk, draft.pk])
    opened = client.get(url)
    assert signed.encode() in opened.content and saved.encode() in opened.content
    typed = "Synthetic wording entered for this save."
    posted = opened.context["form"].initial | {"text": typed}
    claim = posted.pop("patient_context")
    if duplicate:
        posted["patient_context"] = [claim, claim]

    refused = client.post(url, posted)

    assert refused.status_code == 409
    assert refused.context["restart"] == url
    for wording in (signed, saved, typed):
        assert wording.encode() not in refused.content
    draft.refresh_from_db()
    assert draft.text == saved and draft.revision == 1
    assert draft.revisions.count() == 1


@pytest.mark.parametrize("damaged", ["source", "supplement"])
def test_one_damaged_current_edition_hides_all_wording_for_that_case(
    client,
    editor,
    peers,
    ready_case,
    synthetic_pdf,
    damaged,
):
    from reports.tests.test_readers import tamper

    prior = peers(ready=True)
    unaffected = peers(hours=-14, ready=True)
    actor = editor(ready_case)
    editor(prior)
    editor(unaffected)
    original = _sign(actor, prior, "Historical original wording.")
    latest = amendment(actor, prior, original, values=(("diagnosis:A", "Latest shared wording."),))
    supplement = addendum(actor, prior, latest, text="Relevant supplemental findings.")
    independent = _sign(actor, unaffected, "Independent signed wording.")
    client.force_login(actor)
    before = client.get(_new(ready_case))
    assert (
        b"Latest shared wording." in before.content
        and b"Relevant supplemental findings." in before.content
    )

    stopped = latest if damaged == "source" else supplement
    # Invalid JSON makes the ordering of checksum verification and parsing observable.
    tamper("UPDATE reports_reportversion SET content = %s WHERE id = %s", ["invalid{", stopped.pk])
    after = client.get(_new(ready_case))
    assert after.status_code == 200
    assert b"Signed wording unavailable for this case." in after.content
    assert b"Independent signed wording." in after.content
    for withheld in (
        b"Historical original wording.",
        b"Latest shared wording.",
        b"Relevant supplemental findings.",
    ):
        assert withheld not in after.content
    assert list(
        AccessRecord.objects.filter(
            request_ref=after["X-Request-ID"], object_type="reports.reportversion"
        ).values_list("object_id", flat=True)
    ) == [str(independent.pk)]


def test_changed_case_kind_requires_review_and_allows_withdrawal_only(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    surgical,
):
    from catalog.models import CaseKind
    from catalog.services import update_case_type

    prior = peers()
    actor = editor(ready_case)
    first = _change(actor, ready_case, prior)
    reviewed = read_relation(actor, ready_case.pk, prior.pk)
    old_claim = evidence(actor, reviewed)
    update_case_type(
        actor=supervisor,
        case_type_id=surgical.pk,
        expected_revision=surgical.revision,
        reason="Change the synthetic case type.",
        kind=CaseKind.CONSULTATION,
    )
    client.force_login(actor)
    [shown] = client.get(_new(ready_case)).context["previous_cases"]
    assert shown["relation_action"] == "withdraw"
    assert shown["relation_url"]
    with pytest.raises(ValidationError, match="link changed"):
        change_relation(
            actor=actor,
            case_id=ready_case.pk,
            prior_id=prior.pk,
            action="withdraw",
            reason="Old review.",
            seen=old_claim,
        )
    withdrawal = client.get(shown["relation_url"])
    response = client.post(
        shown["relation_url"],
        {**withdrawal.context["form"].initial, "reason": "Withdraw after the type changed."},
        follow=True,
    )
    assert response.status_code == 200
    assert response.redirect_chain == [(reverse("signout:case", args=[ready_case.pk]), 302)]
    second = PreviousCaseRelation.objects.get(previous_id=first)
    assert second.action == "withdraw"
    assert b"Withdraw after the type changed." in response.content
    [shown] = client.get(_new(ready_case)).context["previous_cases"]
    assert shown["relation_url"] is None


@pytest.mark.django_db(transaction=True)
def test_catalog_change_committing_before_case_type_lock_invalidates_the_link(
    editor,
    peers,
    ready_case,
    supervisor,
    surgical,
    monkeypatch,
):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    from catalog.models import CaseKind
    from catalog.services import update_case_type
    from signout import case_relations

    prior = peers()
    actor = editor(ready_case)
    reviewed = read_relation(actor, ready_case.pk, prior.pk)
    original = case_relations.share_lock

    def change_type():
        try:
            update_case_type(
                actor=supervisor,
                case_type_id=surgical.pk,
                expected_revision=surgical.revision,
                reason="The synthetic type changed while saving.",
                kind=CaseKind.CONSULTATION,
            )
        finally:
            connections.close_all()

    def before_lock(*args, **kwargs):
        with ThreadPoolExecutor(max_workers=1) as other:
            other.submit(change_type).result(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(case_relations, "share_lock", before_lock)
    with pytest.raises(ValidationError, match="link changed"):
        change_relation(
            actor=actor,
            case_id=ready_case.pk,
            prior_id=prior.pk,
            action="link",
            reason="Reviewed before the type change.",
            seen=evidence(actor, reviewed),
        )
    assert not PreviousCaseRelation.objects.exists()


@pytest.mark.confirmation
def test_confirmation_returns_to_the_guarded_case_open_after_prior_moves(
    client,
    editor,
    peers,
    ready_case,
    supervisor,
    other_patient,
):
    from emergency.tests.test_case_moves_and_cancellations import move

    prior_case = peers(hours=-8)
    older_case = peers(hours=-12)
    actor = editor(ready_case)
    editor(prior_case)
    _change(actor, prior_case, older_case)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    assert (
        client.post(
            reverse("account_login"), {"login": actor.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    shown = client.get(_new(ready_case)).context["previous_cases"]
    guarded = next(row["url"] for row in shown if row["number"] == prior_case.number)
    prior_reading = client.get(guarded)
    confirm = prior_reading.context["confirm_link_history"]
    assert confirm == reverse("account-confirm-reveal", query={"next": guarded})
    move(supervisor, prior_case.pk, other_patient)
    answered = client.post(
        reverse("account-confirm-reveal"), {"next": guarded, "confirm_password": PASSWORD}
    )
    assert answered.url == guarded
    assert client.get(answered.url).status_code == 404
    assert client.get(reverse("signout:case", args=[prior_case.pk])).status_code == 200
