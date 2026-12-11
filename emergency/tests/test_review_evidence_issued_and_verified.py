"""The review form's evidence is issued by the service for one use and one reviewer, signed, and
verified by the service before the review compares it under the use's lock (EA-15). The
independent verification's checks adopted (the rendered values identify their use and reviewer;
the twenty transitions of a normal form), with the binding's own: a value from another use in the
same state, from another administrator, altered, too old, or not issued by the service at all, is
refused like a changed one. Synthetic data only."""

import time
from datetime import timedelta
from html.parser import HTMLParser

import pytest
from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import DateTimeField, Value
from django.test import Client
from django.urls import reverse

from core.models import AuditEvent
from emergency import access, services
from emergency.models import EmergencyReview, EmergencyUseEnd
from emergency.tests.conftest import emergency_permission, name_reveal, shown


class FormEvidence(HTMLParser):
    def __init__(self, response):
        super().__init__()
        assert response.status_code == 200
        self.claims = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("type") == "hidden" and values.get("name") == "shown":
            self.claims.append(values.get("value", ""))


def claim(response):
    (value,) = FormEvidence(response).claims
    assert value
    return value


# Read-only observations of what the application issues. No evidence is swapped,
# edited or posted in these checks.
@pytest.mark.parametrize("state", ["authority", "limit"])
@pytest.mark.parametrize("difference", ["use", "reviewer"])
def test_rendered_claim_identifies_its_use_and_reviewer(
    state,
    difference,
    client,
    reviewer,
    make_user,
    user_with_emergency,
    a_case,
    other_case,
    make_use,
):
    first = make_use(user_with_emergency, a_case, over=state == "limit")
    second = (
        make_use(user_with_emergency, other_case, over=state == "limit")
        if difference == "use"
        else first
    )
    if state == "authority":
        user_with_emergency.user_permissions.remove(emergency_permission())
    client.force_login(reviewer)
    before = client.get(reverse("emergency:use", args=[first.pk]))
    if difference == "reviewer":
        client.force_login(make_user("second-reviewer", "admin"))
    after = client.get(reverse("emergency:use", args=[second.pk]))
    assert before.context["reveals"] == after.context["reveals"] == []
    assert first.number.encode() in before.content and second.number.encode() in after.content
    assert claim(before) != claim(after), (
        f"Different {difference}, indistinguishable review evidence"
    )


@pytest.mark.parametrize("ended", ["person", "authority"])
def test_claim_for_a_list_with_a_read_identifies_the_reviewer(
    ended,
    client,
    reviewer,
    make_user,
    user_with_emergency,
    a_case,
    make_use,
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    assert client.post(name_reveal(a_case)).status_code == 200
    if ended == "person":
        assert client.post(reverse("emergency:end", args=[use.pk])).status_code == 302
    else:
        user_with_emergency.user_permissions.remove(emergency_permission())
    url = reverse("emergency:use", args=[use.pk])
    client.force_login(reviewer)
    first = client.get(url)
    client.force_login(make_user("second-reviewer", "admin"))
    second = client.get(url)
    assert len(first.context["reveals"]) == len(second.context["reveals"]) == 1
    assert claim(first) != claim(second), "Same review evidence issued to different reviewers"


SCENARIOS = [
    ("in-force", "unchanged", "in-force"),
    ("in-force", "read", "in-force"),
    ("in-force", "lose", "authority"),
    ("in-force", "lose-restore", "in-force"),
    ("in-force", "end", "person"),
    ("in-force", "expire", "limit"),
    ("authority", "unchanged", "authority"),
    ("authority", "restore", "in-force"),
    ("authority", "end", "person"),
    ("authority", "expire", "limit"),
    ("authority", "restore-read-lose", "authority"),
    ("authority", "restore-read-end", "person"),
    ("authority", "restore-read-expire", "limit"),
    ("person", "unchanged", "person"),
    ("person", "lose", "person"),
    ("person", "lose-restore", "person"),
    ("person", "expire", "person"),
    ("limit", "unchanged", "limit"),
    ("limit", "lose", "limit"),
    ("limit", "lose-restore", "limit"),
]


@pytest.mark.parametrize("opened,updates,final", SCENARIOS)
def test_normal_review_form_through_transitions(
    opened,
    updates,
    final,
    client,
    reviewer,
    user_with_emergency,
    a_case,
    make_use,
    monkeypatch,
):
    owner = user_with_emergency
    permission = emergency_permission()
    # Separate immutable timestamps model opening just before the limit and submitting
    # exactly at it. Completed instants keep the real database history rules in force.
    base = access.decision_time() - timedelta(hours=2)
    clock = [base]
    use = make_use(
        owner, a_case, started_at=base - timedelta(minutes=1), ends_at=base + timedelta(minutes=29)
    )
    monkeypatch.setattr(
        access, "TransactionTime", lambda: Value(clock[0], output_field=DateTimeField())
    )
    monkeypatch.setattr(access, "decision_time", lambda: clock[0])
    client.force_login(reviewer)
    reader = Client()
    reader.force_login(owner)
    url = reverse("emergency:use", args=[use.pk])

    def apply(action):
        if action == "lose":
            owner.user_permissions.remove(permission)
        elif action == "restore":
            owner.user_permissions.add(permission)
        elif action == "end":
            assert reader.post(reverse("emergency:end", args=[use.pk])).status_code == 302
        elif action == "expire":
            clock[0] = use.ends_at
        elif action == "read":
            assert reader.post(name_reveal(a_case)).status_code == 200
        else:
            assert action == "unchanged"

    def history():
        return (
            list(EmergencyUseEnd.objects.filter(use=use).values_list("cause", flat=True)),
            EmergencyReview.objects.filter(use=use).count(),
            AuditEvent.objects.filter(action__in=[services.REVIEWED, services.ENDED]).count(),
        )

    if opened in ("authority", "person", "limit"):
        apply({"authority": "lose", "person": "end", "limit": "expire"}[opened])
    page = client.get(url)
    assert page.status_code == 200
    assert page.context["reveals"] == []
    sent = None if opened == "in-force" else claim(page)
    if sent is None:
        assert FormEvidence(page).claims == []
        assert page.context["form"] is None
    for action in updates.split("-"):
        apply(action)
    current = client.get(url)
    assert (current.context["form"] is None) == (final == "in-force")
    assert len(current.context["reveals"]) == int("read" in updates)
    if sent is None:
        assert not EmergencyReview.objects.filter(use=use).exists()
        return

    note = "Checked the synthetic reading list on this form."
    before = history()
    submitted = client.post(url, {"shown": sent, "outcome": "appropriate", "note": note})
    changed = opened != final or "read" in updates
    if changed:
        assert submitted.status_code == 200
        assert history() == before
        assert note.encode() in submitted.content
        assert submitted.context["reveals"] == current.context["reveals"]
        if final == "in-force":
            assert FormEvidence(submitted).claims == []
            return
        revised = claim(submitted)
        assert revised != sent
        submitted = client.post(url, {"shown": revised, "outcome": "appropriate", "note": note})
    assert submitted.status_code == 302
    assert EmergencyReview.objects.get(use=use).note == note
    assert (
        list(EmergencyUseEnd.objects.filter(use=use).values_list("cause", flat=True))
        == {
            "authority": ["authority"],
            "person": ["person"],
            "limit": [],
        }[final]
    )


# The binding: values the service did not issue to this reviewer for this use ----------------------


def _refused(reviewer, use, sent):
    before = (
        EmergencyReview.objects.filter(use=use).count(),
        EmergencyUseEnd.objects.filter(use=use).count(),
        AuditEvent.objects.filter(action__in=[services.REVIEWED, services.ENDED]).count(),
    )
    try:
        services.record_review(
            actor=reviewer, use_id=use.pk, outcome="appropriate", note="Checked.", shown=sent
        )
    except ValidationError as refused:
        assert refused.error_list[0].code == "changed"
    else:
        raise AssertionError("A review was recorded on evidence the service did not issue")
    assert before == (
        EmergencyReview.objects.filter(use=use).count(),
        EmergencyUseEnd.objects.filter(use=use).count(),
        AuditEvent.objects.filter(action__in=[services.REVIEWED, services.ENDED]).count(),
    )


@pytest.mark.parametrize("state", ["authority", "limit"])
def test_evidence_from_another_use_in_the_same_state_is_refused(
    state, reviewer, user_with_emergency, a_case, other_case, make_use
):
    first = make_use(user_with_emergency, a_case, over=state == "limit")
    second = make_use(user_with_emergency, other_case, over=state == "limit")
    if state == "authority":
        user_with_emergency.user_permissions.remove(emergency_permission())
    _refused(reviewer, second, shown(first, reviewer))
    # Its own evidence passes, and an authority end is recorded only then.
    services.record_review(
        actor=reviewer,
        use_id=second.pk,
        outcome="appropriate",
        note="Checked.",
        shown=shown(second, reviewer),
    )


def test_evidence_issued_to_another_administrator_is_refused(
    client, reviewer, make_user, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    user_with_emergency.user_permissions.remove(emergency_permission())
    other = make_user("second-reviewer", "admin")
    client.force_login(other)
    issued_to_other = claim(client.get(reverse("emergency:use", args=[use.pk])))
    _refused(reviewer, use, issued_to_other)
    # Through the page as well: nothing recorded, the note kept, a fresh value issued.
    client.force_login(reviewer)
    note = "Checked with the ward."
    answer = client.post(
        reverse("emergency:use", args=[use.pk]),
        {"shown": issued_to_other, "outcome": "appropriate", "note": note},
    )
    assert answer.status_code == 200 and note.encode() in answer.content
    fresh = claim(answer)
    assert fresh != issued_to_other
    assert signing.loads(fresh, salt=services.EVIDENCE_SALT)["reviewer"] == reviewer.pk
    assert not EmergencyReview.objects.filter(use=use).exists()


def test_altered_evidence_is_refused(reviewer, user_with_emergency, a_case, make_use):
    use = make_use(user_with_emergency, a_case, over=True)
    issued = shown(use, reviewer)
    payload, _, rest = issued.partition(":")
    altered_payload = payload[:-1] + ("A" if payload[-1] != "A" else "B")
    _refused(reviewer, use, f"{altered_payload}:{rest}")
    _refused(reviewer, use, issued[:-1] + ("A" if issued[-1] != "A" else "B"))
    _refused(reviewer, use, issued + "x")


def test_evidence_older_than_the_limit_is_refused(
    monkeypatch, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case, over=True)
    limit = services.EVIDENCE_MAX_AGE.total_seconds()
    with monkeypatch.context() as earlier:
        earlier.setattr(
            signing.TimestampSigner,
            "timestamp",
            lambda self: signing.b62_encode(int(time.time() - limit - 60)),
        )
        stale = shown(use, reviewer)
    with monkeypatch.context() as within:
        within.setattr(
            signing.TimestampSigner,
            "timestamp",
            lambda self: signing.b62_encode(int(time.time() - limit + 60)),
        )
        recent = shown(use, reviewer)
    _refused(reviewer, use, stale)
    services.record_review(
        actor=reviewer, use_id=use.pk, outcome="appropriate", note="Checked.", shown=recent
    )


def test_values_the_service_did_not_issue_are_refused(
    reviewer, user_with_emergency, a_case, make_use
):
    from emergency import selectors
    from emergency.services import _evidence

    use = make_use(user_with_emergency, a_case, over=True)
    true_claim = _evidence(use, reviewer.pk)
    assert selectors.shown_to_reviewer(use) == ([], "limit")
    for sent in (
        None,
        "",
        7,
        "reads:;end:limit",  # the earlier plain description
        signing.dumps(true_claim),  # the right content under another salt
        signing.dumps(true_claim, salt="another.purpose"),
        signing.dumps({**true_claim, "extra": 1}, salt=services.EVIDENCE_SALT),
        signing.dumps([use.pk, reviewer.pk], salt=services.EVIDENCE_SALT),
        signing.dumps(true_claim, salt=services.EVIDENCE_SALT, key="a-key-this-app-never-had"),
    ):
        _refused(reviewer, use, sent)
