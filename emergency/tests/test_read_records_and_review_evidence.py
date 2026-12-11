"""The two contracts of emergency access's second fix round (EA-14, EA-15, EA-16), with the
independent verification's reproductions adopted. Synthetic data only.

1. The record of an emergency read is the record of the decision: written in the deciding
   transaction while the use is held, dated by the decision's own clock, and the answer produced
   inside that transaction on all four routes, so a failure producing it rolls the record back.
   What remains, by design: a failure after the view returned its answer (the session layer
   replacing it) leaves the read recorded. The history may show a read the browser did not
   receive, never the reverse. Reads by holders of Can view patient information keep the frame's
   rule (recorded with the answer that is sent).
2. A review is of what the reviewer was shown: the form carries the reads listed and how the use
   had ended, compared under the use's lock; when anything changed, nothing is recorded and the
   form comes back with the current list and the note kept.
"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from queue import Queue

import pytest
from django.contrib.sessions.backends.base import UpdateError
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.test import Client
from django.urls import reverse

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, Part
from cases.services import accession_case
from core import access as records
from core.models import AccessRecord
from emergency import access as grants
from emergency import selectors, services
from emergency.models import EmergencyReview, EmergencyUseEnd, EndCause
from emergency.tests.conftest import emergency_permission, name_reveal, shown

LABEL = "Invented verification label"
SCAN = b"synthetic scan"


def _routes(case):
    return {
        "name": ("post", name_reveal(case), "patients.views._revealed"),
        "download": (
            "get",
            reverse("attachments:download", args=[Attachment.objects.get().pk]),
            "attachments.views.file_response",
        ),
        "age": ("post", reverse("cases:collection-age", args=[case.pk]), "cases.views.render"),
        "label": (
            "post",
            reverse("cases:container-label", args=[case.pk, Part.objects.get().pk]),
            "cases.views.render",
        ),
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ["name", "download", "age", "label"])
@pytest.mark.parametrize("basis", ["emergency", "ordinary"])
@pytest.mark.parametrize("failure", ["builder", "session", "record"])
def test_a_failed_answer_and_the_read_record(
    route,
    basis,
    failure,
    client,
    settings,
    monkeypatch,
    accessioner,
    accession_args,
    user_with_emergency,
    make_user,
    make_use,
):
    """Builder: the answer fails while the view produces it: no record on any route. Record: the
    record cannot be written: the answer is not sent (never an answer without its record).
    Session: the answer is replaced after the view returned it: an emergency read stays recorded
    (the documented remainder: a read the browser did not receive), an ordinary one does not."""
    args = accession_args()
    args["parts"][0]["container_label"] = LABEL
    case = accession_case(actor=accessioner, files=[inspect_bytes("test.txt", SCAN)], **args)
    if basis == "emergency":
        actor = user_with_emergency
        use = make_use(actor, case)
    else:
        actor = make_user("ordinary-reader", "client_services", grant=True)
    client.force_login(actor)
    client.raise_request_exception = False
    settings.DEBUG = False
    method, url, builder = _routes(case)[route]

    def unavailable(*args, **kwargs):
        raise RuntimeError("Synthetic response builder unavailable")

    if failure == "builder":
        monkeypatch.setattr(builder, unavailable)
    if failure == "session":

        def session_ended(*args, **kwargs):
            raise UpdateError("Synthetic session ended")

        settings.SESSION_SAVE_EVERY_REQUEST = True
        monkeypatch.setattr(
            import_module(settings.SESSION_ENGINE).SessionStore, "save", session_ended
        )

    def instrument(execute, sql, params, many, context):
        if failure == "record" and sql.startswith('INSERT INTO "core_accessrecord"'):
            raise DatabaseError("Synthetic access-record write unavailable")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(instrument):
        response = getattr(client, method)(url)
    assert response.status_code == (400 if failure == "session" else 500)
    for value in (SCAN, b"Qqcasegiven", LABEL.encode()):
        assert value not in response.content
    kept = AccessRecord.objects.filter(account_id=actor.pk)
    if basis == "emergency" and failure == "session":
        # The documented remainder: the history shows a read the browser did not receive.
        (record,) = kept
        assert record.emergency_use_id == use.pk
    else:
        assert not kept.exists()


@pytest.mark.parametrize("route", ["name", "download", "age", "label"])
def test_an_emergency_read_is_dated_by_its_decision(
    route, client, accessioner, accession_args, user_with_emergency, make_use, monkeypatch
):
    """The record carries the clock the locked decision read, not the insert's."""
    args = accession_args()
    args["parts"][0]["container_label"] = LABEL
    case = accession_case(actor=accessioner, files=[inspect_bytes("test.txt", SCAN)], **args)
    use = make_use(user_with_emergency, case)
    decisions = []
    decision_time = grants.decision_time

    def observed():
        instant = decision_time() - timedelta(milliseconds=250)  # unmistakably not the insert's
        decisions.append(instant)
        return instant

    monkeypatch.setattr(grants, "decision_time", observed)
    client.force_login(user_with_emergency)
    method, url, _builder = _routes(case)[route]
    assert getattr(client, method)(url).status_code == 200
    (record,) = AccessRecord.objects.filter(emergency_use_id=use.pk)
    assert decisions and record.occurred_at == decisions[-1]


def test_record_now_needs_the_decisions_clock(rf, user_with_emergency, a_case, make_use):
    use = make_use(user_with_emergency, a_case)
    request = rf.get("/")
    request.user = user_with_emergency
    target = Case.objects.get(pk=a_case.pk)
    with transaction.atomic(), pytest.raises(TypeError):
        records.record_now(
            request, "revealed", target=target, emergency_use=use.pk, decided_at=None
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["end", "review"])
def test_lifecycle_waits_for_the_read_dated_at_its_decision(
    action, client, monkeypatch, reviewer, user_with_emergency, a_case, make_use
):
    """A read decided before the limit, whose record write is held past the limit: End waits and
    then sees it; a review waits, then finds the reads changed from what its form showed and
    records nothing; the record is dated by the decision, before the limit."""
    import time

    client.force_login(user_with_emergency)
    url = name_reveal(a_case)
    if action == "review":
        deadline = grants.decision_time() + timedelta(seconds=4)
        started = deadline - timedelta(minutes=30)
        use = make_use(user_with_emergency, a_case, started_at=started, ends_at=deadline)
    else:
        use = make_use(user_with_emergency, a_case)
    before = shown(use, reviewer)  # what the reviewer's page showed before the read
    ready = Queue()
    work = []
    decisions = []
    decision_time = grants.decision_time
    record_now = records.record_now

    def observe_time():
        instant = decision_time()
        decisions.append(instant)
        return instant

    def finish():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                ready.put(cursor.fetchone()[0])
            if action == "end":
                result = services.end(actor=user_with_emergency, use_id=use.pk).ended_at
            else:
                try:
                    services.record_review(
                        actor=reviewer,
                        use_id=use.pk,
                        outcome="appropriate",
                        note="Reviewed exercise.",
                        shown=before,
                    )
                    result = "recorded"
                except ValidationError as refused:
                    result = refused.error_list[0].code
            return result, AccessRecord.objects.filter(emergency_use_id=use.pk).count()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:

        def while_held(*args, **kwargs):
            work.append(worker.submit(finish))
            peer = ready.get(timeout=15)
            with connection.cursor() as cursor:
                timeout = time.monotonic() + 15
                while True:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [peer])
                    if cursor.fetchone()[0]:
                        break
                    assert time.monotonic() < timeout, "Expected the lifecycle operation to wait"
                    time.sleep(0.01)
                if action == "review":
                    cursor.execute(
                        "SELECT pg_sleep(GREATEST(0, "
                        "EXTRACT(epoch FROM (%s - clock_timestamp()))))",
                        [use.ends_at + timedelta(seconds=1)],
                    )
            return record_now(*args, **kwargs)

        monkeypatch.setattr(grants, "decision_time", observe_time)
        monkeypatch.setattr(records, "record_now", while_held)
        assert client.post(url).status_code == 200
        finished, count = work[0].result(timeout=30)
    entry = AccessRecord.objects.get(emergency_use_id=use.pk)
    assert count == 1
    read_decision = decisions[0]
    assert use.started_at <= read_decision < use.ends_at
    assert entry.occurred_at == read_decision < use.ends_at
    if action == "end":
        assert entry.occurred_at <= finished
    else:
        assert finished == "changed"
        assert not EmergencyReview.objects.filter(use=use).exists()
        review = services.record_review(
            actor=reviewer,
            use_id=use.pk,
            outcome="appropriate",
            note="Reviewed with the read listed.",
            shown=shown(use, reviewer),
        )
        assert entry.occurred_at < review.reviewed_at


def _opened_form(client, url):
    opened = client.get(url)
    assert opened.status_code == 200
    form = opened.context["form"]
    assert form is not None
    return opened, {field.name: field.value() for field in form.hidden_fields()}


def test_review_is_refreshed_when_the_evidence_on_the_form_changed(
    client, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    permission = emergency_permission()
    user_with_emergency.user_permissions.remove(permission)
    client.force_login(reviewer)
    url = reverse("emergency:use", args=[use.pk])
    opened, submitted = _opened_form(client, url)
    assert opened.context["reveals"] == []
    note = "Reviewed the empty reading list as displayed."
    submitted.update(outcome="appropriate", note=note)

    # Authority given back, a read, and the owner's End, while the form was open.
    user_with_emergency.user_permissions.add(permission)
    owner = Client()
    owner.force_login(user_with_emergency)
    assert owner.post(name_reveal(a_case)).status_code == 200
    assert owner.post(reverse("emergency:end", args=[use.pk])).status_code == 302
    assert AccessRecord.objects.filter(emergency_use_id=use.pk).count() == 1
    answer = client.post(url, submitted)
    assert not EmergencyReview.objects.filter(use=use).exists()
    assert answer.status_code == 200 and note.encode() in answer.content
    assert services.EVIDENCE_CHANGED.encode() in answer.content.replace(b"&#x27;", b"'")
    assert len(answer.context["reveals"]) == 1  # the current list, with the read

    # The form drawn again carries what the page shows now: sent as it is, it is recorded.
    again = {field.name: field.value() for field in answer.context["form"].hidden_fields()}
    again.update(outcome="appropriate", note=note)
    assert client.post(url, again).status_code == 302
    review = EmergencyReview.objects.get(use=use)
    assert review.note == note
    # The person's own end stands; the review recorded none of its own.
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.PERSON


def test_a_review_form_opened_while_authority_was_lost_is_refused_once_it_gives_again(
    client, reviewer, user_with_emergency, a_case, make_use
):
    """The kept rule: given back before the time limit and before a review, the use gives again
    until its time limit; the review form opened meanwhile records nothing."""
    use = make_use(user_with_emergency, a_case)
    permission = emergency_permission()
    user_with_emergency.user_permissions.remove(permission)
    client.force_login(reviewer)
    url = reverse("emergency:use", args=[use.pk])
    _opened, submitted = _opened_form(client, url)
    note = "Asked the ward while the account had no permission."
    submitted.update(outcome="appropriate", note=note)
    user_with_emergency.user_permissions.add(permission)
    answer = client.post(url, submitted)
    assert answer.status_code == 200 and note.encode() in answer.content
    assert answer.context["form"] is None  # in force again: nothing to review yet
    assert not EmergencyReview.objects.filter(use=use).exists()
    assert not EmergencyUseEnd.objects.filter(use=use).exists()
    with transaction.atomic():
        assert grants.locked_grant(user_with_emergency, a_case.pk) == use


def test_a_review_is_refused_when_the_way_the_use_ended_changed(
    reviewer, user_with_emergency, a_case, make_use
):
    """Shown while the account could not use emergency access (the review would record an
    authority end); meanwhile the person ended it. Nothing is recorded, no authority end either."""
    use = make_use(user_with_emergency, a_case)
    user_with_emergency.user_permissions.remove(emergency_permission())
    seen = shown(use, reviewer)
    assert selectors.shown_to_reviewer(use) == ([], "authority")
    services.end(actor=user_with_emergency, use_id=use.pk)
    with pytest.raises(ValidationError) as refused:
        services.record_review(
            actor=reviewer, use_id=use.pk, outcome="appropriate", note="Checked.", shown=seen
        )
    assert refused.value.error_list[0].code == "changed"
    assert not EmergencyReview.objects.filter(use=use).exists()
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.PERSON


@pytest.mark.parametrize("sent", ["", None, "reads:;end:limit", 7])
def test_a_review_without_what_was_shown_is_refused(
    reviewer, user_with_emergency, a_case, make_use, sent
):
    use = make_use(user_with_emergency, a_case, over=True)
    assert selectors.shown_to_reviewer(use) == ([], "limit")
    with pytest.raises(ValidationError) as refused:
        services.record_review(
            actor=reviewer, use_id=use.pk, outcome="appropriate", note="Checked.", shown=sent
        )
    assert refused.value.error_list[0].code == "changed"
    assert not EmergencyReview.objects.filter(use=use).exists()


def test_what_the_reviewer_is_issued_names_use_reviewer_reads_and_end_only(
    client, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    owner = Client()
    owner.force_login(user_with_emergency)
    assert owner.post(name_reveal(a_case)).status_code == 200
    services.end(actor=user_with_emergency, use_id=use.pk)
    (read,) = AccessRecord.objects.filter(emergency_use_id=use.pk).values_list("pk", flat=True)
    (end,) = EmergencyUseEnd.objects.filter(use=use).values_list("pk", flat=True)
    assert selectors.shown_to_reviewer(use) == ([read], f"person-{end}")
    client.force_login(reviewer)
    page = client.get(reverse("emergency:use", args=[use.pk]))
    issued = page.context["form"].initial["shown"]
    assert f'value="{issued}"'.encode() in page.content
    claim = signing.loads(issued, salt=services.EVIDENCE_SALT)
    assert claim == {
        "use": use.pk,
        "reviewer": reviewer.pk,
        "reads": hashlib.sha256(str(read).encode()).hexdigest(),
        "end": f"person-{end}",
    }
