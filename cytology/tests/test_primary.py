"""Primary screening history, current authority and private reviewer facts."""

from dataclasses import asdict

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from accounts.models import User
from cases.selectors import open_cases
from core.models import AuditEvent
from cytology.models import GynecologyScreen
from cytology.primary import primary_queue, primary_state, record_primary, review, screening_time
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from reports import calls
from reports.call_selectors import can_log
from reports.models import Report
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_call_history import MESSAGE, recording, voiding

from .primary_helpers import choices, form, grant, ready_case, revise, screen
from .rescreen_helpers import complete_review

pytestmark = pytest.mark.django_db


@pytest.fixture
def marked(accessioner, accession_args, screener, histotechnologist, he):
    return ready_case(accessioner, accession_args, screener, histotechnologist, he)


@pytest.fixture
def offered(supervisor):
    return choices(supervisor)


def events():
    return AuditEvent.objects.filter(object_type="cytology.gynecologyscreen")


def test_primary_records_every_part_and_author_without_issuing(
    marked, offered, screener, supervisor, pathologist, patient, make_user
):
    case = marked
    interpretation, adequacy = offered
    User.objects.filter(pk=screener.pk).update(first_name="Synthetic", last_name="Reader")
    initial = review(screener, case.pk)
    assert len(initial.evidence) == 64 and not initial.current and not initial.reasons
    assert [part.preparation for part in initial.parts] == ["smear", "liquid_based"]
    assert list(open_cases(screener).filter(primary_queue("gynecology"))) == [case.pk]
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    first = screen(screener, case, *offered)
    assert first.recorder == "Synthetic Reader" and first.recorded_by_id == screener.pk
    assert first.patient_id == patient.pk and first.case_revision == case.revision
    assert first.action == "screen" and first.number == 1 and first.previous_id is None
    assert first.interpretation_id == interpretation.pk
    assert first.adequacies == {str(p.part_id): adequacy.pk for p in initial.parts}
    assert list(
        first.slides.order_by("part__sequence").values_list(
            "part_id", "part_revision", "slide_id", "number", "revision"
        )
    ) == [
        (p.part_id, p.part_revision, slide.slide_id, slide.number, slide.revision)
        for p in initial.parts
        for slide in p.slides
    ]
    assert first.recorded_at >= first.history.recorded_at
    event = events().get()
    assert event.action == "cytology.primary_screened" and event.actor_id == screener.pk
    assert event.object_id == str(first.pk) and event.reason == "" and event.before == {}
    assert event.after == {"case": case.pk, "number": 1, "previous": None}
    assert not Report.objects.exists()
    User.objects.filter(pk=screener.pk).update(first_name="Later")
    for reader in (supervisor, pathologist):
        view = review(reader, case.pk)
        assert view.current == view.head == view.history[0]
        assert view.current.recorder == "Synthetic Reader"
        assert view.current.interpretation.pk == interpretation.pk
        assert view.current.parts[0].adequacy.pk == adequacy.pk
        assert view.current.parts[1].slides == initial.parts[1].slides
        assert not view.evidence and not view.correction_evidence and not view.void_evidence
        assert "patient" not in str(asdict(view))
    state = primary_state(case.pk)
    assert state.route == "confirmation" and state.covered and not state.authority_id
    queue = open_cases(pathologist).filter(primary_queue("confirmation"))
    assert not queue.exists() and review(screener, case.pk).route is None
    complete_review(make_user, case)
    assert (
        queue.annotate(at=screening_time()).values_list("at", flat=True).get() == first.recorded_at
    )
    grant(supervisor, screener)
    assert review(screener, case.pk).route == "direct"
    assert list(open_cases(screener).filter(primary_queue("direct", screener.pk))) == [case.pk]
    assert not queue.exists()
    assert GynecologyScreen.objects.count() == 1


def test_review_and_save_require_live_scope_and_never_cross_another_workflow(
    marked,
    offered,
    screener,
    supervisor,
    make_user,
    billing,
    clinic,
    other_clinic,
    cyto_case,
    accessioner,
    accession_args,
):
    data = form(screener, marked, *offered)
    for other in (cyto_case, accession_case(actor=accessioner, **accession_args())):
        assert review(screener, other.pk) is None and primary_state(other.pk) is None
        with pytest.raises(ValidationError):
            record_primary(**(data | {"case_id": other.pk}))
    for denied in (
        billing,
        make_user("same-client", client=clinic),
        make_user("other-client", client=other_clinic),
        make_user("owner-only", is_superuser=True, is_staff=True),
        None,
    ):
        with pytest.raises(PermissionDenied):
            review(denied, marked.pk)
        with pytest.raises(PermissionDenied):
            record_primary(**(data | {"actor": denied}))
    with pytest.raises(PermissionDenied):
        record_primary(**(data | {"actor": supervisor}))
    admin = make_user("admin-user", "admin")
    with pytest.raises(ValidationError):
        record_primary(**(data | {"actor": admin}))
    screener.groups.clear()
    with pytest.raises(PermissionDenied):
        review(screener, marked.pk)
    with pytest.raises(PermissionDenied):
        record_primary(**data)
    saved = screen(admin, marked, *offered)
    assert saved.recorded_by_id == admin.pk and events().count() == 1
    complete_review(make_user, marked)
    assert review(admin, marked.pk).route == "confirmation"


def test_one_exact_revision_per_part_and_permitted_action_only(marked, offered, screener):
    data = form(screener, marked, *offered)
    interpretation, adequacy = offered
    a, b = data["adequacies"]
    for override in (
        {"case_id": True},
        {"case_id": 2**64},
        {"action": []},
        {"action": "correct"},
        {"action": "other"},
        {"evidence": ""},
        {"evidence": None},
        {"evidence": "\ud800" * 64},
        {"evidence": "0" * 64},
        {"interpretation_id": True},
        {"interpretation_id": adequacy.pk},
        {"interpretation_id": 2**62},
        {"interpretation_id": None},
        {"adequacies": None},
        {"adequacies": {}},
        {"adequacies": [a, b]},
        {"adequacies": {a: adequacy.pk}},
        {"adequacies": {a: adequacy.pk, b: interpretation.pk}},
        {"adequacies": {a: True, b: adequacy.pk}},
        {"adequacies": {a: adequacy.pk, True: adequacy.pk}},
        {"adequacies": {a: adequacy.pk, b: 2**63}},
        {"adequacies": {**data["adequacies"], 2**61: adequacy.pk}},
        {"reason": "Unneeded."},
        {"reason": "\x00"},
        {"reason": "\ud800"},
        {"reason": "x" * 1001},
        {"reason": 2},
    ):
        with pytest.raises(ValidationError):
            record_primary(**(data | override))
    assert not events().exists() and not GynecologyScreen.objects.exists()


def test_current_author_correction_void_and_another_screeners_new_work(
    marked, offered, screener, supervisor, make_user
):
    other = make_user("another-reader", "cytotechnologist")
    alternate = choices(supervisor, suffix="B")
    first = screen(screener, marked, *offered)
    own = review(screener, marked.pk)
    theirs = review(other, marked.pk)
    assert own.correction_evidence and own.void_evidence and not own.evidence
    assert theirs.evidence and not theirs.correction_evidence and not theirs.void_evidence
    for invalid in (
        form(screener, marked, *offered, action="correct", reason="No changes."),
        form(screener, marked, *alternate, action="correct"),
        form(screener, marked, action="void", reason=" "),
        form(other, marked, *offered),
        form(screener, marked, action="void", reason="Author only.") | {"actor": other},
        form(screener, marked, action="void", reason="No choices.")
        | {"interpretation_id": offered[0].pk},
    ):
        with pytest.raises(ValidationError):
            record_primary(**invalid)
    stale = form(screener, marked, action="void", reason="Earlier form.")
    changed = form(screener, marked, *offered, action="correct", reason="  Clarified A.  ")
    a, b = changed["adequacies"]
    changed["adequacies"][a] = alternate[1].pk
    second = record_primary(**changed)
    assert second.previous == first and second.number == 2 and second.reason == "Clarified A."
    assert second.adequacies == {str(a): alternate[1].pk, str(b): offered[1].pk}
    with pytest.raises(ValidationError):
        record_primary(**stale)
    void = screen(screener, marked, action="void", reason="Entry in error.")
    assert void.previous == second and void.action == "void"
    assert not void.slides.exists() and void.interpretation is None and void.adequacies == {}
    view = review(screener, marked.pk)
    assert view.current is None and view.evidence and view.head.parts == ()
    assert [entry.pk for entry in view.history] == [void.pk, second.pk, first.pk]
    third = screen(screener, marked, *alternate, reason="New work.")
    latest = screen(other, marked, *offered, reason="Separate review.")
    assert latest.previous == third and latest.recorded_by == other and latest.action == "screen"
    assert latest.number == 5 and latest.recorded_at >= third.recorded_at
    assert list(events().order_by("occurred_at").values_list("action", "reason")) == [
        ("cytology.primary_screened", ""),
        ("cytology.primary_corrected", "Clarified A."),
        ("cytology.primary_voided", "Entry in error."),
        ("cytology.primary_screened", "New work."),
        ("cytology.primary_screened", "Separate review."),
    ]


def test_live_direct_membership_personal_decision_and_printable_call_scope(
    marked, offered, screener, supervisor, accessioner, recipient, make_user
):
    grant(supervisor, screener)
    saved = screen(screener, marked, *offered)

    def route(expected):
        state = primary_state(marked.pk)
        assert state.head_id == saved.pk and state.covered and state.route == expected

    route("direct")
    other = make_user("different", "cytotechnologist")
    assert not open_cases(other).filter(primary_queue("direct", other.pk)).exists()
    withdrawn = grant(supervisor, screener, False)
    route("confirmation")
    assert primary_state(marked.pk).authority_id == withdrawn.pk
    grant(supervisor, screener)
    route("direct")
    call = calls.record_call(**recording(accessioner, marked, recipient))
    route("confirmation")
    assert MESSAGE not in str(asdict(review(screener, marked.pk)))
    for role in ("pathologist", "admin", "supervisor", "client_services", "billing"):
        group = Group.objects.get_or_create(name=role)[0]
        screener.groups.add(group)
        route("direct" if can_log(screener) else "confirmation")
        screener.groups.remove(group)
    calls.void_call(**voiding(accessioner, call))
    route("direct")
    screener.groups.set([Group.objects.get(name="admin")])
    route("confirmation")
    screener.groups.add(Group.objects.get(name="cytotechnologist"))
    route("direct")
    User.objects.filter(pk=screener.pk).update(is_active=False)
    route("confirmation")
    with pytest.raises(PermissionDenied):
        review(screener, marked.pk)


def test_only_explicitly_allowed_original_and_effective_interpretations_release(
    marked, screener, supervisor, make_user
):
    grant(supervisor, screener)
    interpretation, adequacy = choices(supervisor, allow_release=False)
    first = screen(screener, marked, interpretation, adequacy)
    current = revise(supervisor, interpretation, allow_release=True)
    state = primary_state(marked.pk)
    assert state.effective_interpretation_id == current.pk and state.route == "confirmation"
    assert state.head_id == first.pk and state.covered
    retired = revise(supervisor, adequacy, is_active=False)
    assert primary_state(marked.pk).route is None
    resumed = revise(supervisor, retired, is_active=True)
    assert not primary_state(marked.pk).covered
    with pytest.raises(ValidationError):
        screen(screener, marked, current, adequacy, reason="Stale choice.")
    latest = screen(screener, marked, current, resumed, reason="New reading.")
    complete_review(make_user, marked)
    assert review(screener, marked.pk).route == "direct"
    reordered = revise(supervisor, current, position=1)
    assert primary_state(marked.pk).effective_interpretation_id == reordered.pk
    restricted = revise(supervisor, reordered, allow_release=False)
    state = primary_state(marked.pk)
    assert state.head_id == latest.pk and state.covered and state.route == "confirmation"
    assert state.effective_interpretation_id == restricted.pk


@pytest.mark.parametrize("change", ["adequacy", "interpretation", "classification"])
def test_an_undone_change_of_wording_or_classification_still_needs_fresh_selection(
    marked, offered, screener, supervisor, change
):
    screen(screener, marked, *offered)
    item = offered[1] if change == "adequacy" else offered[0]
    if change == "classification":
        revised = revise(supervisor, item, is_negative=False, allow_release=False)
        revise(supervisor, revised, is_negative=True, allow_release=True)
    else:
        revised = revise(supervisor, item, wording="Updated example.")
        revise(supervisor, revised, wording=item.wording)
    view = review(screener, marked.pk)
    assert view.current is None and view.route is None and view.evidence
    assert view.head.interpretation.wording == offered[0].wording
    assert view.head.parts[0].adequacy.wording == offered[1].wording
    with pytest.raises(ValidationError):
        screen(screener, marked, *offered, reason="Expired revision.")
