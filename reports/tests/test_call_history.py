"""Case communications, distinct flag episodes and their private, durable evidence."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from cases.models import Case
from cases.tests.test_correction_services import cancel, correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from clients.clinicians import update_clinician
from clients.models import ClientSite, ClinicianAffiliation
from clients.services import update_client, update_contact, update_site
from core.models import AuditEvent
from jobs.models import Notice
from reports import call_selectors as read
from reports import calls
from reports.call_models import CallEntry, CallKind
from reports.contact_selectors import amended_versions
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_delivery import add, affiliation
from reports.tests.test_delivery import link as link
from reports.tests.test_review_round1_storage import archive
from requisitions.selectors import available_contacts
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised
from signout.services import assign_case

pytestmark = pytest.mark.django_db

REASON = "Checked the synthetic entry."
MESSAGE = "Shared the recorded finding for part A."
DESCRIPTION = "Synthetic finding on part A."


def raising(actor, case, description=DESCRIPTION):
    return {
        "actor": actor,
        "case_id": case.pk,
        "description": description,
        "seen": read.call_review(actor, case.pk, "raise").seen,
    }


def retracting(actor, flag):
    return {
        "actor": actor,
        "case_id": flag.case_id,
        "finding_id": flag.pk,
        "reason": REASON,
        "seen": read.call_review(actor, flag.case_id, "retract", flag.pk).seen,
    }


def recording(actor, case, recipient=None, *, flag=None, prior=None, **changes):
    review = read.call_review(actor, case.pk, "correct" if prior else "record", prior and prior.pk)
    return {
        "actor": actor,
        "case_id": case.pk,
        "speaker_id": actor.pk,
        "contact_id": recipient and recipient.pk,
        "method": "phone",
        "occurred_at": prior.occurred_at
        if prior
        else flag.recorded_at
        if flag
        else case.received_at,
        "finding_id": prior.finding_id if prior else flag and flag.pk,
        "message": MESSAGE,
        "read_back": False,
        "supersedes_id": prior and prior.pk,
        "reason": REASON if prior else "",
        "seen": review.seen,
    } | changes


def voiding(actor, prior):
    return {
        "actor": actor,
        "case_id": prior.case_id,
        "supersedes_id": prior.pk,
        "reason": REASON,
        "seen": read.call_review(actor, prior.case_id, "void", prior.pk).seen,
    }


def events():
    return AuditEvent.objects.filter(action__in=calls.ACTIONS.values())


def outstanding(actor, case):
    _, rows = read.call_history(actor, case.pk)
    return {row["pk"] for row in rows if row["outstanding"]}


def test_multiple_episodes_require_explicit_links_and_keep_independent_chains(
    assigned, signer, supervisor, accessioner, recipient, clinician, reason, mailoutbox
):
    raised(accessioner, assigned, reason)
    one = calls.raise_finding(**raising(signer, assigned))
    two = calls.raise_finding(**raising(signer, assigned, "Different finding."))
    before = list(Notice.objects.values())
    assert one.assignment.pathologist_id == one.recorded_by_id == signer.pk
    assert one.patient_id == two.patient_id == assigned.patient_id
    assert one.latest_issue_id is None
    ordinary = calls.record_call(**recording(accessioner, assigned, recipient))
    assert ordinary.finding_id is None and ordinary.occurred_at == assigned.received_at
    assert outstanding(supervisor, assigned) == {one.pk, two.pk}
    first = calls.record_call(
        **recording(accessioner, assigned, recipient, flag=one, speaker_id=signer.pk)
    )
    assert first.speaker == signer and first.recorded_by == accessioner
    assert first.recorded_at >= first.occurred_at == one.recorded_at
    assert first.read_back is False
    assert outstanding(supervisor, assigned) == {two.pk}
    link = clinician.affiliations.get()
    second = calls.record_call(
        **recording(
            signer, assigned, flag=one, affiliation_id=link.pk, method="in_person", read_back=True
        )
    )
    assert second.clinician_id == clinician.pk and second.affiliation_revision == link.revision
    assert second.recipient_name == clinician.display_name
    assert second.recipient_revision == clinician.revision
    corrected = calls.record_call(
        **recording(supervisor, assigned, recipient, prior=first, read_back=True)
    )
    assert corrected.supersedes == first and corrected.finding == one
    assert corrected.first_recorded_at == first.recorded_at
    assert corrected.first_sequence == first.sequence
    assert [r["pk"] for r in read.call_review(signer, assigned.pk, "record").findings] == [
        one.pk,
        two.pk,
    ]
    calls.void_call(**voiding(accessioner, corrected))
    assert outstanding(signer, assigned) == {two.pk}
    end = calls.void_call(**voiding(supervisor, second))
    assert end.first_sequence == second.sequence and end.finding == one
    assert outstanding(signer, assigned) == {one.pk, two.pk}
    calls.retract_finding(**retracting(signer, one))
    assert outstanding(supervisor, assigned) == {two.pk}
    case, history = read.call_history(signer, assigned.pk)
    assert case["can_flag"] and case["can_record"] and case["patient_id"] == assigned.patient_id
    assert [row["sequence"] for row in history] == list(range(1, 10))
    assert [row["prior_sequence"] for row in history] == [None] * 5 + [4, 6, 5, 1]
    assert [row["replaced_by"] for row in history] == [9, None, None, 6, 8, 7, None, None, None]
    assert history[1]["can_retract"] and history[2]["can_correct"]
    assert not any(row["can_void"] for row in history[3:])
    assert list(Notice.objects.values()) == before and not mailoutbox
    assert set(events().values_list("action", flat=True)) == set(calls.ACTIONS.values())
    assert events().count() == 9
    for row in history:
        audit = events().get(after__entry=row["pk"])
        assert audit.object_type == "cases.case" and audit.object_id == str(assigned.pk)
        assert audit.actor_id == row["recorded_by_id"] and audit.reason == row["reason"]
        assert audit.action == calls.ACTIONS[row["kind"]]
        assert not audit.before
        assert audit.after.get("description", "") == row["description"]
        assert audit.after.get("message", "") == row["message"]
        for private in (recipient.name, clinician.display_name, recipient.email, signer.username):
            assert private not in str(audit.after)


def test_role_scope_assignment_and_reassignment_have_no_implicit_authority(
    case,
    supervisor,
    accessioner,
    pathologist,
    pathologist_two,
    assistant,
    billing,
    clinic,
    recipient,
    make_user,
):
    admin = make_user("example-admin", "admin")
    portal = make_user("example-portal", "pathologist", client=clinic)
    root = make_user("example-root", is_staff=True, is_superuser=True)
    inactive = make_user("example-inactive", "pathologist", is_active=False)
    for user in (billing, assistant, inactive, portal, root):
        assert not read.can_log(user)
        with pytest.raises(PermissionDenied):
            read.call_history(user, case.pk)
        with pytest.raises(PermissionDenied):
            read.call_review(user, case.pk, "record")
        for select in (read.available_contacts, read.available_affiliations):
            with pytest.raises(PermissionDenied):
                select(user, case.pk)
        with pytest.raises(PermissionDenied):
            calls.record_call(**(recording(accessioner, case, recipient) | {"actor": user}))
    for operator in (pathologist, supervisor, admin, accessioner):
        info, _ = read.call_history(operator, case.pk)
        assert not info["can_flag"] and info["can_record"]
        with pytest.raises(PermissionDenied):
            read.call_review(operator, case.pk, "raise")
        calls.record_call(**recording(operator, case, recipient, speaker_id=billing.pk))
    first = assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    old = raising(pathologist, case)
    flag = calls.raise_finding(**old)
    for user in (admin, supervisor, accessioner, pathologist_two):
        with pytest.raises(PermissionDenied):
            calls.raise_finding(**(old | {"actor": user}))
        with pytest.raises(PermissionDenied):
            read.call_review(user, case.pk, "retract", flag.pk)
    # Permitting a pathologist here does not broaden the older workflows.
    with pytest.raises(PermissionDenied):
        available_contacts(pathologist, case.pk)
    with pytest.raises(PermissionDenied):
        amended_versions(pathologist)
    pending = recording(accessioner, case, recipient)
    retract = retracting(pathologist, flag)
    second = assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist_two.pk,
        seen=first.pk,
        reason=REASON,
    )
    with pytest.raises(PermissionDenied):
        calls.retract_finding(**retract)
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**pending)
    assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist.pk,
        seen=second.pk,
        reason=REASON,
    )
    with pytest.raises(ValidationError, match="out of date"):
        calls.retract_finding(**retract)
    assert flag.recorded_by == pathologist and flag.assignment == first
    request = recording(accessioner, case, recipient)
    User.objects.filter(pk=accessioner.pk).update(is_active=False)
    assert not read.can_log(accessioner)
    with pytest.raises(PermissionDenied):
        read.call_history(accessioner, case.pk)
    with pytest.raises(PermissionDenied):
        calls.record_call(**request)


def test_recorded_order_not_an_old_link_copy_or_responsibility_controls_choices(
    case, supervisor, accessioner, pathologist, clinic, clinic_site, other_clinic, clinician, link
):
    other = ClientSite.objects.create(client=clinic, code="SOUTH", name="South office")
    link_all = clinician.affiliations.get()
    exact = ClinicianAffiliation.objects.create(
        clinician=clinician, client=clinic, site=clinic_site
    )
    wrong = ClinicianAffiliation.objects.create(clinician=clinician, client=clinic, site=other)
    general = person(clinic)
    local = person(clinic, "Local example", site=clinic_site)
    elsewhere = person(clinic, "Another office", site=other)
    departed = person(clinic, "Departed example", active=False)
    remote = person(other_clinic, "Remote example")
    add(accessioner, case, link)
    assert list(read.available_affiliations(pathologist, case.pk)) == [link_all]
    assert list(read.available_contacts(pathologist, case.pk)) == [general]
    for selected in (local, remote, elsewhere, departed):
        with pytest.raises(ValidationError):
            calls.record_call(**recording(accessioner, case, selected))
    for selected in (exact, wrong, link):
        with pytest.raises(ValidationError):
            calls.record_call(**recording(accessioner, case, affiliation_id=selected.pk))
    correct(supervisor, case, details={"site": clinic_site.pk, "ordering_clinician": clinician.pk})
    assert set(read.available_affiliations(pathologist, case.pk)) == {link_all, exact}
    assert set(read.available_contacts(pathologist, case.pk)) == {general, local}
    # The recorded route survives archival. The people must still be eligible today.
    update_site(
        actor=supervisor,
        site_id=clinic_site.pk,
        expected_revision=1,
        reason=REASON,
        is_active=False,
    )
    update_client(
        actor=supervisor, client_id=clinic.pk, expected_revision=1, reason=REASON, is_active=False
    )
    contact = calls.record_call(**recording(accessioner, case, local))
    assert contact.site_id == contact.recipient_site_id == clinic_site.pk
    assert contact.recipient_revision == local.revision and contact.contact == local
    doctor = calls.record_call(**recording(pathologist, case, affiliation_id=exact.pk))
    assert doctor.site_id == doctor.recipient_site_id == clinic_site.pk
    old = recording(accessioner, case, local, prior=contact, method="in_person")
    update_contact(
        actor=supervisor,
        contact_id=local.pk,
        expected_revision=1,
        reason=REASON,
        is_active=False,
        name="Former contact",
    )
    affiliation(supervisor, exact, False)
    update_clinician(
        actor=supervisor,
        clinician_id=clinician.pk,
        expected_revision=1,
        reason=REASON,
        family_name="Changed",
        is_active=False,
    )
    assert not read.available_affiliations(pathologist, case.pk).exists()
    with pytest.raises(ValidationError):
        calls.record_call(**old)
    with pytest.raises(ValidationError):
        calls.record_call(**recording(pathologist, case, affiliation_id=link_all.pk))
    before = read.printable_calls(case.pk)
    assert [item["recipient_name"] for item in before.entries] == [
        local.name,
        clinician.display_name,
    ]
    calls.void_call(**voiding(supervisor, doctor))
    calls.void_call(**voiding(supervisor, contact))
    assert not read.printable_calls(case.pk).entries
    assert not events().filter(action=calls.ACTIONS[CallKind.CORRECTED]).exists()


def test_tokens_are_personal_case_specific_action_specific_and_reject_stale_choices(
    assigned, another_case, signer, pathologist, accessioner, supervisor, recipient, clinic
):
    pending = recording(accessioner, assigned, recipient)
    for changes in [
        {"actor": supervisor},
        {"case_id": another_case.pk},
        {"case_id": True},
        {"seen": None},
        {"seen": "a" * 64},
        {"seen": "ç" * 64},
        {"seen": read.call_review(signer, assigned.pk, "raise").seen},
    ]:
        with pytest.raises(ValidationError):
            calls.record_call(**(pending | changes))
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=1,
        reason=REASON,
        name="Corrected example",
    )
    update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=2,
        reason=REASON,
        name=recipient.name,
    )
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**pending)
    newer = recording(accessioner, assigned, recipient, speaker_id=pathologist.pk)
    pathologist.first_name = "Updated"
    pathologist.save(update_fields=["first_name"])
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**newer)
    initial = raising(signer, assigned)
    flag = calls.raise_finding(**initial)
    with pytest.raises(ValidationError, match="out of date"):
        calls.raise_finding(**initial)
    call = recording(accessioner, assigned, recipient, flag=flag)
    first = calls.record_call(**call)
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**call)
    second = calls.record_call(**recording(accessioner, assigned, recipient))
    wrong_action = read.call_review(accessioner, assigned.pk, "correct", first.pk).seen
    void = voiding(accessioner, first)
    for changes in ({"supersedes_id": second.pk}, {"seen": wrong_action}, {"supersedes_id": True}):
        with pytest.raises(ValidationError, match="out of date"):
            calls.void_call(**(void | changes))
    for action, target in [
        ("retract", first),
        ("void", flag),
        ("correct", flag),
        ("record", first),
        ("new", first),
    ]:
        with pytest.raises(CallEntry.DoesNotExist):
            read.call_review(signer, assigned.pk, action, target.pk)
    assert events().count() == CallEntry.objects.count() == 3


@pytest.mark.parametrize("party", ["speaker", "contact", "clinician"])
def test_correcting_a_name_requires_fresh_choices_and_preserves_the_original_exchange(
    party, assigned, signer, accessioner, supervisor, recipient, clinician, make_user
):
    speaker = make_user("example-speaker", "billing", first_name="Qqcaller")
    choices = {"speaker_id": speaker.pk, "contact_id": recipient.pk}
    if party == "clinician":
        choices = {"speaker_id": speaker.pk, "affiliation_id": clinician.affiliations.get().pk}
    flag = calls.raise_finding(**raising(signer, assigned))
    first = calls.record_call(**recording(accessioner, assigned, flag=flag, **choices))
    original = read.printable_calls(assigned.pk).entries[0]
    stale = recording(accessioner, assigned, prior=first, **choices)
    if party == "speaker":
        speaker.first_name = "Qqcallen"
        speaker.save(update_fields=["first_name"])
        changed = {"speaker_name": speaker.get_full_name()}
    elif party == "contact":
        corrected = update_contact(
            actor=supervisor,
            contact_id=recipient.pk,
            expected_revision=recipient.revision,
            reason=REASON,
            name="Example Clark",
        )
        changed = {"recipient_name": corrected.name}
    else:
        corrected = update_clinician(
            actor=supervisor,
            clinician_id=clinician.pk,
            expected_revision=clinician.revision,
            reason=REASON,
            family_name="Exemplar",
        )
        changed = {"recipient_name": corrected.display_name}

    assert read.printable_calls(assigned.pk).entries == [original]
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**stale)
    proposed = recording(accessioner, assigned, prior=first, **choices)
    with pytest.raises(ValidationError):
        calls.record_call(**(proposed | {"reason": ""}))
    fixed = calls.record_call(**proposed)
    assert fixed.supersedes == first and fixed.finding == flag
    assert fixed.first_sequence == first.sequence
    assert fixed.first_recorded_at == first.recorded_at
    assert fixed.first_received_at == first.first_received_at
    assert fixed.occurred_at == first.occurred_at
    assert not outstanding(signer, assigned)
    assert read.printable_calls(assigned.pk).entries == [original | changed]
    _, history = read.call_history(signer, assigned.pk)
    for key in ("speaker_id", "contact_id", "clinician_id", "affiliation_id"):
        assert history[1][key] == history[2][key] == getattr(first, key)
    for key, name in changed.items():
        assert history[1][key] == original[key] != name
        assert history[2][key] == name
    event = events().get(after__entry=fixed.pk)
    assert event.actor == accessioner and event.reason == fixed.reason == REASON
    assert fixed.speaker_name not in str(event.after) and fixed.recipient_name not in str(
        event.after
    )
    with pytest.raises(ValidationError, match="Change a communication"):
        calls.record_call(**recording(supervisor, assigned, prior=fixed, **choices))


def test_an_email_address_entered_as_a_full_name_still_cannot_print(
    case, accessioner, recipient, make_user
):
    speaker = make_user("example-staff", "billing", first_name="speaker@example.invalid")
    call = calls.record_call(**recording(accessioner, case, recipient, speaker_id=speaker.pk))
    assert call.speaker_has_name and call.speaker_name == speaker.get_full_name()
    assert read.printable_calls(case.pk).entries[0]["speaker_name"] == "Laboratory staff member"


def test_correcting_a_name_to_a_login_fallback_even_when_the_text_matches(
    case, accessioner, recipient, make_user
):
    speaker = make_user("Qqcaller", "billing", first_name="Qqcaller")
    first = calls.record_call(**recording(accessioner, case, recipient, speaker_id=speaker.pk))
    speaker.first_name = ""
    speaker.save(update_fields=["first_name"])
    assert first.speaker_has_name
    assert read.printable_calls(case.pk).entries[0]["speaker_name"] == first.speaker_name
    fixed = calls.record_call(
        **recording(accessioner, case, recipient, speaker_id=speaker.pk, prior=first)
    )
    assert fixed.speaker_name == first.speaker_name and not fixed.speaker_has_name
    assert read.printable_calls(case.pk).entries[0]["speaker_name"] == "Laboratory staff member"


def test_bad_parties_time_and_linkage_or_a_no_op_are_never_observations(
    assigned, another_case, signer, accessioner, recipient, clinician, make_user, clinic
):
    outsider = make_user("no-staff-role", is_superuser=True)
    portal = make_user("client-portal", client=clinic)
    departed = make_user("departed", "billing", is_active=False)
    gap = datetime(2025, 3, 9, 2, 30, tzinfo=ZoneInfo("America/New_York"))
    for bad in ("", " \t", "a" * 501, None, "bad\x00", "\ud800"):
        with pytest.raises(ValidationError):
            calls.raise_finding(**raising(signer, assigned, bad))
    flag = calls.raise_finding(**raising(signer, assigned))
    another = calls.raise_finding(**raising(signer, assigned, "Separate episode."))
    start = recording(accessioner, assigned, recipient, flag=flag)
    for changes in (
        {"contact_id": None},
        {"affiliation_id": clinician.affiliations.get().pk},
        {"contact_id": 2**65},
        {"contact_id": True},
        {"contact_id": "1"},
        {"speaker_id": True},
        {"speaker_id": None},
        {"speaker_id": portal.pk},
        {"speaker_id": departed.pk},
        {"speaker_id": outsider.pk},
        {"method": "fax"},
        {"method": "attempt"},
        {"method": None},
        {"message": ""},
        {"message": "  \n"},
        {"message": "b" * 4001},
        {"message": "x\x00"},
        {"read_back": 1},
        {"read_back": None},
        {"read_back": "False"},
        {"occurred_at": gap},
        {"occurred_at": datetime.max.replace(tzinfo=UTC)},
        {"occurred_at": None},
        {"occurred_at": flag.recorded_at.replace(tzinfo=None)},
        {"occurred_at": timezone.now() + timedelta(days=1)},
        {"occurred_at": flag.recorded_at - timedelta(microseconds=1)},
        {"finding_id": False},
        {"finding_id": "1"},
        {"finding_id": 2**65},
        {"reason": REASON},
    ):
        with pytest.raises(ValidationError):
            calls.record_call(**(start | changes))
    with pytest.raises(ValidationError):
        calls.record_call(**recording(accessioner, another_case, recipient, flag=flag))
    with pytest.raises(ValidationError):
        calls.record_call(
            **recording(
                accessioner,
                assigned,
                recipient,
                occurred_at=assigned.received_at - timedelta(microseconds=1),
            )
        )
    accepted = calls.record_call(**start)
    correction = recording(accessioner, assigned, recipient, prior=accepted)
    void = voiding(accessioner, accepted)
    retract = retracting(signer, flag)
    for bad in ("", " ", "x" * 2001, "\x00", None):
        for action, data in (
            (calls.void_call, void),
            (calls.retract_finding, retract),
            (calls.record_call, correction | {"read_back": True}),
        ):
            with pytest.raises(ValidationError):
                action(**(data | {"reason": bad}))
    with pytest.raises(ValidationError, match="Change a communication"):
        calls.record_call(**correction)
    for wrong in (None, another.pk, accepted.pk):
        with pytest.raises(ValidationError, match="void"):
            calls.record_call(**(correction | {"finding_id": wrong, "read_back": True}))
    with pytest.raises(ValidationError, match="initial recording"):
        calls.record_call(
            **(correction | {"occurred_at": accepted.recorded_at + timedelta(microseconds=1)})
        )
    for wrong in (flag.recorded_at - timedelta(microseconds=1), assigned.received_at):
        with pytest.raises(ValidationError, match="flagged"):
            calls.record_call(**(correction | {"occurred_at": wrong}))
    assert events().count() == 3
    end = calls.void_call(**void)
    for target in (end, accepted):
        for action in ("correct", "void"):
            with pytest.raises(CallEntry.DoesNotExist):
                read.call_review(accessioner, assigned.pk, action, target.pk)


def test_actual_order_stable_ties_retained_recording_and_printable_projection_only(
    assigned, signer, accessioner, supervisor, recipient, make_user, monkeypatch, clinic
):
    at = calls._now()
    monkeypatch.setattr(calls, "_now", lambda: at)
    speaker = make_user("staff@example.invalid", "billing")
    atypical = person(clinic, "example-contact@example.invalid")
    empty = read.printable_calls(assigned.pk)
    assert empty.sequence == 0 and not empty.entries and empty.recorded_at is None
    flag = calls.raise_finding(**raising(signer, assigned))
    late = calls.record_call(
        **recording(accessioner, assigned, recipient, flag=flag, speaker_id=speaker.pk)
    )
    early = calls.record_call(**recording(accessioner, assigned, recipient, message="Early."))
    calls.record_call(**recording(accessioner, assigned, atypical, message="Next."))
    corrected = calls.record_call(
        **recording(
            supervisor, assigned, recipient, prior=early, message="Corrected first conversation."
        )
    )
    assert corrected.first_sequence == early.sequence
    calls.retract_finding(**retracting(signer, flag))
    with pytest.raises(ValidationError):
        calls.record_call(**recording(accessioner, assigned, recipient, flag=flag))
    assert not outstanding(accessioner, assigned)
    printed = read.printable_calls(assigned.pk)
    assert printed.sequence == 6 and printed.recorded_at == at
    assert [row["message"] for row in printed.entries] == [corrected.message, "Next.", late.message]
    assert printed.entries[1]["recipient_name"] == "Client representative"
    assert printed.entries[-1] == {
        "occurred_at": at,
        "speaker_name": "Laboratory staff member",
        "recipient_name": recipient.name,
        "message": MESSAGE,
        "read_back": False,
        "method": "phone",
    }
    assert late.speaker_name == speaker.username
    assert "@" not in str(printed.entries) and DESCRIPTION not in str(printed.entries)
    # A retraction prevents new links. A real conversation can still be corrected or voided.
    fixed = calls.record_call(
        **recording(
            supervisor, assigned, recipient, prior=late, speaker_id=speaker.pk, read_back=True
        )
    )
    assert fixed.finding == flag and read.printable_calls(assigned.pk).entries[-1]["read_back"]
    calls.void_call(**voiding(supervisor, fixed))
    assert not outstanding(accessioner, assigned)
    assert len(read.printable_calls(assigned.pk).entries) == 2


@pytest.mark.parametrize("move_patient", [True, False], ids=["patient", "ordering-site"])
def test_an_earlier_conversation_never_reappears_after_return_to_a_former_route(
    move_patient,
    assigned,
    signer,
    supervisor,
    accessioner,
    recipient,
    patient,
    other_patient,
    clinic_site,
):
    flag = calls.raise_finding(**raising(signer, assigned))
    old = calls.record_call(**recording(accessioner, assigned, recipient, message="Original route"))
    stale = recording(accessioner, assigned, recipient)
    # An unrelated accession correction invalidates the form, not the conversation.
    correct(supervisor, assigned, details={"submitter_reference": "synthetic-21"})
    assert read.printable_calls(assigned.pk).entries[0]["message"] == old.message
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**stale)
    if move_patient:
        boundary = move(supervisor, assigned, patient, other_patient)
    else:
        boundary = correct(supervisor, assigned, details={"site": clinic_site.pk})
    assert not read.printable_calls(assigned.pk).entries
    case, rows = read.call_history(signer, assigned.pk)
    assert case["patient_id"] == (other_patient.pk if move_patient else patient.pk)
    assert rows[0]["patient_id"] == patient.pk
    assert all(row["earlier_scope"] for row in rows)
    assert rows[0]["outstanding"] and rows[0]["can_retract"]
    assert not rows[1]["can_correct"] and rows[1]["can_void"]
    assert not read.call_review(accessioner, assigned.pk, "record").findings
    with pytest.raises(CallEntry.DoesNotExist):
        read.call_review(accessioner, assigned.pk, "correct", old.pk)
    with pytest.raises(ValidationError):
        calls.record_call(**recording(accessioner, assigned, recipient, flag=flag))
    middle = calls.record_call(
        **recording(accessioner, assigned, recipient, message="Second route")
    )
    assert middle.boundary_id == boundary.pk
    assert read.printable_calls(assigned.pk).entries[0]["message"] == middle.message
    if move_patient:
        move(supervisor, assigned, other_patient, patient)
    else:
        correct(supervisor, assigned, details={"site": None})
    assert not read.printable_calls(assigned.pk).entries
    assert outstanding(signer, assigned) == {flag.pk}
    calls.retract_finding(**retracting(signer, flag))
    calls.void_call(**voiding(accessioner, old))
    current = calls.record_call(**recording(accessioner, assigned, recipient, message="Last route"))
    assert current.patient_id == patient.pk and current.site_id == old.site_id
    assert current.boundary_id != old.boundary_id
    printed = read.printable_calls(assigned.pk)
    assert [entry["message"] for entry in printed.entries] == [current.message]
    assert not outstanding(signer, assigned)


def test_cancellation_keeps_history_but_ends_all_choices_and_writes(
    assigned, signer, supervisor, accessioner, recipient, clinician
):
    flag = calls.raise_finding(**raising(signer, assigned))
    call = calls.record_call(**recording(accessioner, assigned, recipient))
    pending = [
        (calls.raise_finding, raising(signer, assigned)),
        (calls.retract_finding, retracting(signer, flag)),
        (calls.record_call, recording(accessioner, assigned, recipient)),
        (
            calls.record_call,
            recording(accessioner, assigned, recipient, prior=call, read_back=True),
        ),
        (calls.void_call, voiding(accessioner, call)),
    ]
    cancel(supervisor, assigned)
    info, rows = read.call_history(signer, assigned.pk)
    assert info["cancelled_at"] and not info["can_flag"] and not info["can_record"]
    assert [row["pk"] for row in rows] == [flag.pk, call.pk]
    assert all(
        not any(row[key] for key in ("outstanding", "can_retract", "can_correct", "can_void"))
        for row in rows
    )
    for select in (read.available_contacts, read.available_affiliations):
        assert not select(accessioner, assigned.pk).exists()
    with pytest.raises(Case.DoesNotExist):
        read.call_review(signer, assigned.pk, "raise")
    for action, request in pending:
        with pytest.raises(ValidationError, match="out of date"):
            action(**request)
    assert events().count() == 2 and not read.printable_calls(assigned.pk).entries


@pytest.mark.usefixtures("synthetic_pdf")
def test_signed_case_retains_its_patient_and_all_issues_across_a_merge(
    drafted, signer, patient, duplicate, supervisor, pathologist, accessioner, recipient
):
    before = recording(accessioner, drafted, recipient)
    first = sign(signer, drafted)
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**before)
    # An actual pathologist without signing capability can flag a signed case.
    flag = calls.raise_finding(**raising(pathologist, drafted))
    assert flag.latest_issue_id == first.pk and flag.recorded_by_id == pathologist.pk
    assert flag.assignment.pathologist_id == signer.pk
    stale = recording(accessioner, drafted, recipient, flag=flag)
    added = addendum(signer, drafted, first)
    with pytest.raises(ValidationError, match="out of date"):
        calls.record_call(**stale)
    amendment_version = amendment(signer, drafted, first)
    assert amended_versions(accessioner).get(client_told=False).pk == amendment_version.pk
    previous = archive(ReportVersion, ReportFile)
    merge(supervisor, duplicate, patient)
    now = calls.record_call(**recording(accessioner, drafted, recipient, flag=flag))
    assert now.latest_issue_id == amendment_version.pk and now.latest_issue_id != added.pk
    assert now.patient_id == patient.pk and now.boundary_id is None
    shown, rows = read.call_history(pathologist, drafted.pk)
    assert shown["latest_number"] == amendment_version.number
    assert shown["can_flag"] and shown["patient_id"] == patient.pk
    assert all(not row["earlier_scope"] for row in rows)
    assert amended_versions(accessioner).get(client_told=False).pk == amendment_version.pk
    assert not outstanding(accessioner, drafted)
    assert archive(*previous) == previous


@pytest.mark.usefixtures("synthetic_pdf")
def test_clock_before_a_signed_issue_or_previous_event_and_failed_audit_leave_nothing(
    drafted, signer, recipient, accessioner, monkeypatch
):
    version = sign(signer, drafted)
    request = raising(signer, drafted)
    before = version.signed_at - timedelta(microseconds=1)
    monkeypatch.setattr(calls, "_now", lambda: before)
    with pytest.raises(ValidationError) as error:
        calls.raise_finding(**request)
    assert error.value.code == "clock"
    monkeypatch.setattr(calls, "_now", lambda: version.signed_at)

    def failed(**kwargs):
        raise RuntimeError("No audit")

    with monkeypatch.context() as patch:
        patch.setattr(calls, "record_event", failed)
        with pytest.raises(RuntimeError, match="No audit"):
            calls.raise_finding(**request)
    assert not events().exists() and not CallEntry.objects.exists()
    flag = calls.raise_finding(**request)
    assert flag.recorded_at == version.signed_at
    later = timezone.now()
    monkeypatch.setattr(calls, "_now", lambda: later)
    row = calls.record_call(**recording(accessioner, drafted, recipient, flag=flag))
    assert row.recorded_at == later and row.occurred_at == flag.recorded_at
    monkeypatch.setattr(calls, "_now", lambda: version.signed_at)
    with pytest.raises(ValidationError) as error:
        calls.void_call(**voiding(accessioner, row))
    assert error.value.code == "clock"
    assert events().count() == 2 and CallEntry.objects.count() == 2


def test_change_of_receipt_does_not_relax_original_communication_bounds(
    case, supervisor, accessioner, recipient
):
    first = calls.record_call(**recording(accessioner, case, recipient))
    earlier = case.received_at - timedelta(minutes=10)
    correct(
        supervisor,
        case,
        details={"collected_on": timezone.localdate(earlier), "received_at": earlier},
    )
    with pytest.raises(ValidationError, match="initial recording"):
        calls.record_call(
            **recording(accessioner, case, recipient, prior=first, occurred_at=earlier)
        )
    changed = calls.record_call(
        **recording(accessioner, case, recipient, prior=first, read_back=True)
    )
    assert changed.first_received_at == first.occurred_at
    assert changed.occurred_at == first.occurred_at


def test_repeated_hour_compares_instants_and_skipped_local_times_are_invalid(
    accession_args, accessioner, recipient
):
    from histology.tests.helpers import accession_case

    zone = ZoneInfo("America/New_York")
    receipt = datetime(2025, 3, 8, 12, tzinfo=UTC)
    case = accession_case(
        actor=accessioner,
        **accession_args(
            collected_on=receipt.date(),
            received_at=receipt,
        ),
    )
    gap = datetime(2025, 3, 9, 2, 30, tzinfo=zone)
    with pytest.raises(ValidationError, match="valid date"):
        calls.record_call(**recording(accessioner, case, recipient, occurred_at=gap))
    first = datetime(2025, 11, 2, 1, 30, 18, 123456, tzinfo=zone)
    second = first.replace(fold=1)
    old = calls.record_call(**recording(accessioner, case, recipient, occurred_at=second))
    fixed = calls.record_call(
        **recording(accessioner, case, recipient, prior=old, occurred_at=first)
    )
    assert old.occurred_at - fixed.occurred_at == timedelta(hours=1)
    assert fixed.occurred_at.microsecond == 123456


def test_call_holds_only_the_case_patient_key(
    assigned, patient, signer, accessioner, recipient, billing
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    request = recording(accessioner, assigned, recipient)
    with CaptureQueriesContext(connection) as refused, pytest.raises(PermissionDenied):
        calls.record_call(**(request | {"actor": billing}))
    assert not any("patients_patient" in query["sql"] for query in refused)
    with CaptureQueriesContext(connection) as allowed:
        entry = calls.record_call(**request)
        shown = read.call_history(signer, assigned.pk)
        printable = read.printable_calls(assigned.pk)
    sql = [query["sql"] for query in allowed if "patients_patient" in query["sql"]]
    assert len(sql) == 1 and 'SELECT "id" FROM "patients_patient"' in sql[0]
    assert "FOR SHARE" in sql[0] and entry.patient_id == patient.pk
    for private in (patient.family_name, patient.given_names, str(patient.birth_date)):
        assert private not in str((shown, printable.entries, events().get().after))
