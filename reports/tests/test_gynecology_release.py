"""A reviewed primary screen can issue exactly one protected original."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.utils import timezone

from accounts.models import CapabilityEnd, SignInEvent, SignInFactor, User
from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from cases.models import Case
from cases.status import status_of
from cases.tests.test_correction_services import move
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from catalog.models import GynecologyChoiceRevision
from clients.models import ClientSite
from core.models import AuditEvent, Lab, SignOff
from core.pdf import RenderError
from core.signoffs import name_of
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, ready_case, revise, screen
from cytology.tests.rescreen_helpers import complete_review
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from reports import calls, content, copies, gynecology, rules, seen, selectors, services
from reports.models import GynecologyRelease, Report, ReportDestination, ReportFile, ReportVersion
from reports.selectors import preview_gynecology
from reports.stage import SIGNED_OUT
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, nothing_signed
from reports.tests.gynecology_helpers import issue, supervise
from reports.tests.test_amendment_document import poppler
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording, voiding
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add, affiliation
from reports.tests.test_delivery import link as link
from reports.tests.test_report_call_log import AFTER
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import archive, check_release
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def ready(accessioner, accession_args, screener, histotechnologist, he, lab, fresh_limits):
    return ready_case(accessioner, accession_args, screener, histotechnologist, he)


@pytest.fixture
def direct(ready, supervisor, screener, make_user):
    grant(supervisor, screener)
    primary = screen(screener, ready, *choices(supervisor))
    complete_review(make_user, ready)
    return primary


def assign(case, supervisor, signer):
    return assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)


@pytest.mark.parametrize("route", ["direct", "confirmation"])
def test_original_binds_real_selections_and_checked_slides(
    ready, screener, supervisor, signer, identified, renderer, route, make_user
):
    interpretation, adequacy = choices(supervisor, allow_release=route == "direct")
    primary = screen(screener, ready, interpretation, adequacy)
    review = complete_review(make_user, ready)
    decision = grant(supervisor, screener)
    if route == "confirmation":
        assign(ready, supervisor, supervise(signer))
        author = signer
    else:
        author = screener
    preview = preview_gynecology(author, ready.pk)
    assert not preview.blockers and not preview.revealed
    section = gynecology.project(
        ready.pk, screen_id=primary.pk, route=route, interpretation_id=interpretation.pk
    )
    assert section == preview.content["gynecology"]
    assert section["interpretation"] == gynecology.choice(interpretation)
    assert section["screened_at"] == content.local_instant(primary.recorded_at)
    assert section["screener"] == {"id": screener.pk, "name": primary.recorder}
    a, b = section["parts"]
    assert [a["preparation"], b["preparation"]] == ["Conventional", "Liquid-based"]
    for row in (a, b):
        assert row["adequacy"] == gynecology.choice(adequacy)
        checked = primary.slides.get(part_id=row["part_id"])
        assert row["slides"] == [
            {
                "slide_id": checked.slide_id,
                "number": 1,
                "revision": checked.revision,
                "code": f"{row['designator']}-1",
            }
        ]
    assert preview.content["patient"]["family_name"] is None
    assert preview.content["patient"]["identifier"]["value"] is None
    assert preview.content["patient"]["age"] is None
    assert not Report.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    result = issue(author, ready, seen=preview.seen)
    assert result.number == preview.number and not result.checksums_shown
    assert status_of(author, ready) == SIGNED_OUT
    version = check_release(ready, author)
    link = version.report.gynecology_release
    assert link.case_id == ready.pk and link.screen_id == primary.pk
    assert link.result == review and link.decision is None
    assert link.route == route and link.authority_id == decision.pk
    assert link.effective_interpretation_id == interpretation.pk
    body = selectors.version_content(supervisor, result.number)
    assert body["gynecology"] == section | {
        "review": {
            "signer": body["signature"]["signer"],
            "version": result.number,
            "signed_at": content.local_instant(result.signed_at),
        }
    }
    assert body["diagnoses"] == [
        {"parts": ["A", "B"], "diagnosis": interpretation.wording, "microscopic": "", "comment": ""}
    ]
    assert content.seen_claim(body) == seen.read(preview.seen).content
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    assert event.actor_id == author.pk and event.after["signoff"] == version.signoff_id
    for value in (
        identified.family_name,
        IDENTIFIER_VALUE,
        interpretation.wording,
        adequacy.wording,
    ):
        assert value not in str((event.after, preview.seen))
    with pytest.raises(PermissionDenied):
        selectors.version_content(author, result.number)
    pdf = selectors.version_pdf(supervisor, result.number)[1]
    text = poppler(pdf, "-layout").decode()
    assert text.count(interpretation.wording) == 1
    assert name_of(screener) in text and name_of(author) in text
    with pytest.raises(ValidationError):
        issue(author, ready, seen=preview.seen)
    assert GynecologyRelease.objects.count() == 1
    second = addendum(signer, ready, result)
    assert selectors.version_content(supervisor, second.number)["gynecology"] == body["gynecology"]


def test_authorization_precedes_any_factor_and_requires_the_reviewed_reader(
    ready, direct, case, signer, supervisor, screener, make_user, clinic, monkeypatch
):
    reviewed = preview_gynecology(screener, ready.pk)
    supervise(signer)
    assign(ready, supervisor, signer)
    other = make_user("other-screen", "cytotechnologist")
    grant(supervisor, other)

    def unexpected(*args, **kwargs):
        pytest.fail("An unauthorized request reached the factor check.")

    monkeypatch.setattr(services, "_confirm_signer", unexpected)
    for account in (
        signer,
        other,
        supervisor,
        make_user("client-screen", client=clinic),
        make_user("owner-screen", is_staff=True, is_superuser=True),
        supervise(grant_sign_out(make_user("administrator-screen", "admin", is_superuser=True))),
    ):
        with pytest.raises(PermissionDenied):
            preview_gynecology(account, ready.pk)
        with pytest.raises(PermissionDenied):
            issue(account, ready, seen=reviewed.seen)
    with pytest.raises(PermissionDenied):
        issue(screener, ready, seen=reviewed.seen, request_user=other)
    with pytest.raises(Case.DoesNotExist):
        preview_gynecology(screener, case.pk)
    with pytest.raises(Case.DoesNotExist):
        issue(screener, case, seen=reviewed.seen)
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=reviewed.seen + "changed")
    grant(supervisor, screener, False)
    with pytest.raises(PermissionDenied):
        issue(screener, ready, seen=reviewed.seen)
    with pytest.raises(ValidationError):
        issue(signer, ready, seen=reviewed.seen)
    assert not GynecologyRelease.objects.exists() and nothing_signed()


def test_supervisor_needs_both_live_grants_and_the_current_assignment(
    ready, supervisor, screener, signer, viewer_signer, synthetic_pdf, make_user
):
    screen(screener, ready, *choices(supervisor))
    complete_review(make_user, ready)
    supervise(signer)
    with pytest.raises(PermissionDenied):
        preview_gynecology(signer, ready.pk)
    assignment = assign(ready, supervisor, signer)
    reviewed = preview_gynecology(signer, ready.pk)
    for code in (SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY):
        grant_row = signer.user_permissions.get(codename=code)
        CapabilityEnd.objects.create(
            user=signer, permission=grant_row, ends_at=timezone.now() - timedelta(days=1)
        )
        with pytest.raises(PermissionDenied):
            issue(signer, ready, seen=reviewed.seen)
        signer.groups.get(name="pathologist").permissions.add(grant_row)
    other = assign_case(
        actor=supervisor,
        case_id=ready.pk,
        pathologist=viewer_signer.pk,
        seen=assignment.pk,
        reason="Separate reviewer.",
    )
    with pytest.raises(PermissionDenied):
        issue(signer, ready, seen=reviewed.seen)
    assign_case(
        actor=supervisor,
        case_id=ready.pk,
        pathologist=signer.pk,
        seen=other.pk,
        reason="Changed back.",
    )
    with pytest.raises(ValidationError) as caught:
        issue(signer, ready, seen=reviewed.seen)
    assert caught.value.code == "changed" and nothing_signed()
    result = issue(signer, ready)
    assert result.signed_by_pk == signer.pk
    assert GynecologyRelease.objects.get().authority_id is None


def test_a_dual_role_does_not_authorize_self_confirmation(
    ready, screener, supervisor, signer, synthetic_pdf, make_user
):
    screener.groups.add(signer.groups.get(name="pathologist"))
    supervise(grant_sign_out(screener))
    screen(screener, ready, *choices(supervisor, allow_release=False))
    complete_review(make_user, ready)
    grant(supervisor, screener)
    assign(ready, supervisor, screener)
    with pytest.raises(PermissionDenied):
        preview_gynecology(screener, ready.pk)
    with pytest.raises(PermissionDenied):
        issue(screener, ready, seen="")
    assert nothing_signed()


@pytest.mark.parametrize("change", ["role", "withdraw", "disable", "inactive"])
def test_lost_author_eligibility_requires_a_different_assigned_signer(
    ready, direct, signer, supervisor, screener, synthetic_pdf, change
):
    shown = preview_gynecology(screener, ready.pk)
    assign(ready, supervisor, supervise(signer))
    if change == "role":
        screener.groups.set([Group.objects.get_or_create(name="admin")[0]])
    elif change == "withdraw":
        grant(supervisor, screener, False)
    elif change == "disable":
        revise(supervisor, direct.interpretation, allow_release=False)
    else:
        User.objects.filter(pk=screener.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        issue(screener, ready, seen=shown.seen)
    reviewed = preview_gynecology(signer, ready.pk)
    assert reviewed.content["gynecology"]["route"] == "confirmation"
    issue(signer, ready, seen=reviewed.seen)
    link = GynecologyRelease.objects.get()
    assert link.route == "confirmation" and link.screen_id == direct.pk
    assert link.authority.granted == (change != "withdraw")
    assert link.effective_interpretation.allow_release == (change != "disable")


def test_enabling_a_restricted_interpretation_does_not_promote_an_adequacy_correction(
    ready, screener, signer, supervisor, synthetic_pdf, make_user
):
    original, adequacy = choices(supervisor, allow_release=False)
    screen(screener, ready, original, adequacy)
    grant(supervisor, screener)
    effective = revise(supervisor, original, allow_release=True)
    _, new_adequacy = choices(supervisor, suffix="B")
    corrected = screen(
        screener, ready, effective, new_adequacy, action="correct", reason="Changed description."
    )
    assert corrected.interpretation_id == original.pk
    complete_review(make_user, ready)
    with pytest.raises(PermissionDenied):
        preview_gynecology(screener, ready.pk)
    assign(ready, supervisor, supervise(signer))
    made = issue(signer, ready)
    section = selectors.version_content(supervisor, made.number)["gynecology"]
    assert not section["interpretation"]["allow_release"] and section["route"] == "confirmation"
    link = GynecologyRelease.objects.get()
    assert link.screen_id == corrected.pk and link.effective_interpretation_id == effective.pk


def test_position_and_authority_edits_undone_still_invalidate_the_preview(
    ready, direct, screener, supervisor, synthetic_pdf
):
    def shown():
        return preview_gynecology(screener, ready.pk)

    initial = shown()
    grant(supervisor, screener, False)
    grant(supervisor, screener)
    after_grants = shown()
    adequacy = GynecologyChoiceRevision.objects.get(pk=next(iter(direct.adequacies.values())))
    revised = revise(supervisor, adequacy, position=1)
    revise(supervisor, revised, position=0)
    after_adequacy = shown()
    restricted = revise(supervisor, direct.interpretation, allow_release=False)
    effective = revise(supervisor, restricted, allow_release=True)
    final = shown()
    for old in (initial, after_grants, after_adequacy):
        assert old.content == final.content
        assert seen.read(old.seen).differences(seen.read(final.seen)) == ["sources"]
        with pytest.raises(ValidationError) as failure:
            issue(screener, ready, seen=old.seen)
        assert failure.value.code == "changed" and nothing_signed()
    issue(screener, ready, seen=final.seen)
    assert GynecologyRelease.objects.get().effective_interpretation_id == effective.pk


@pytest.mark.parametrize("change", ["wording", "classification", "retired"])
def test_lost_compatibility_requires_a_new_screen_even_after_a_reversal(
    ready, direct, screener, supervisor, change
):
    reviewed = preview_gynecology(screener, ready.pk)
    row = direct.interpretation
    changes = {
        "wording": {"wording": "Different example."},
        "classification": {"allow_release": False, "is_negative": False},
        "retired": {"is_active": False},
    }[change]
    new = revise(supervisor, row, **changes)
    revise(supervisor, new, **{key: getattr(row, key) for key in changes})
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=reviewed.seen)
    with pytest.raises(ValidationError):
        preview_gynecology(screener, ready.pk)
    assert nothing_signed()


def test_restricted_call_routes_to_confirmation_without_exposing_or_losing_it(
    ready, direct, screener, supervisor, signer, accessioner, recipient, place, synthetic_pdf
):
    place(AFTER)
    shown = preview_gynecology(screener, ready.pk)
    assign(ready, supervisor, supervise(signer))
    call = calls.record_call(**recording(accessioner, ready, recipient))
    with pytest.raises(PermissionDenied):
        preview_gynecology(screener, ready.pk)
    with pytest.raises(PermissionDenied):
        issue(screener, ready, seen=shown.seen)
    reviewed = preview_gynecology(signer, ready.pk)
    assert reviewed.content["call_log"]["entries"][0]["message"] == call.message
    made = issue(signer, ready, seen=reviewed.seen)
    frozen = selectors.version_content(supervisor, made.number)
    assert reviewed.content["call_log"] == frozen["call_log"]


def test_even_a_voided_conversation_changes_the_private_review(
    ready, direct, screener, accessioner, recipient, synthetic_pdf
):
    first = preview_gynecology(screener, ready.pk)
    call = calls.record_call(**recording(accessioner, ready, recipient))
    calls.void_call(**voiding(accessioner, call))
    shown = preview_gynecology(screener, ready.pk)
    assert first.content == shown.content and "call_log" not in shown.content
    assert seen.read(first.seen).differences(seen.read(shown.seen)) == ["sources"]
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=first.seen)
    assert issue(screener, ready, seen=shown.seen).sequence == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.confirmation
def test_real_factors_and_failed_attempts_are_recorded_separately(
    ready, direct, screener, synthetic_pdf
):
    secret = with_authenticator(screener)
    assert preview_gynecology(screener, ready.pk).asks_code
    for field, options in (
        ("password", {"password": ""}),
        ("otp", {}),
        ("password", {"password": "incorrect", "otp": wrong_code(secret)}),
        ("otp", {"otp": wrong_code(secret)}),
    ):
        with pytest.raises(ValidationError) as failure:
            issue(screener, ready, **options)
        assert set(failure.value.message_dict) == {field}
        assert nothing_signed()
    failures = SignInEvent.objects.filter(
        user=screener, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    )
    assert set(failures.values_list("factor", flat=True)) == {
        SignInFactor.PASSWORD,
        SignInFactor.SECOND_FACTOR,
    }
    assert issue(screener, ready, otp=code_for(secret)).sequence == 1


@pytest.mark.parametrize("change", ["role", "authority", "password", "authenticator"])
def test_factors_and_grants_are_rechecked_after_confirmation(
    ready, direct, screener, supervisor, monkeypatch, change
):
    confirm = services._confirm_signer

    def changed(*args, **kwargs):
        verified = confirm(*args, **kwargs)
        if change == "role":
            screener.groups.clear()
        elif change == "authority":
            grant(supervisor, screener, False)
        elif change == "password":
            screener.set_password("changed-example")
            screener.save(update_fields=["password"])
        else:
            with_authenticator(screener)
        return verified

    monkeypatch.setattr(services, "_confirm_signer", changed)
    with pytest.raises((PermissionDenied, ValidationError)) as refused:
        issue(screener, ready)
    if change in ("password", "authenticator"):
        assert refused.value.code == "factors"
    assert nothing_signed()


def test_no_profile_or_address_blocks_both_preview_and_issue(ready, direct, screener, lab):
    prior = preview_gynecology(screener, ready.pk).seen
    Lab.objects.update(
        address_line1="", address_line2="", city="", region="", postal_code="", country=""
    )
    shown = preview_gynecology(screener, ready.pk)
    assert shown.content and shown.blockers == (rules.NO_ADDRESS,)
    with pytest.raises(ValidationError) as refusal:
        issue(screener, ready, seen=prior)
    assert refusal.value.code == "no_address"
    Lab.objects.all().delete()
    missing = preview_gynecology(screener, ready.pk)
    assert (
        missing.blockers == (rules.NO_LABORATORY,) and missing.content is None and not missing.seen
    )
    with pytest.raises(ValidationError) as refusal:
        issue(screener, ready, seen=prior)
    assert refusal.value.code == "no_laboratory"
    assert nothing_signed()


def test_rejected_parts_keep_dispositions_and_lifting_a_hold_needs_a_new_reading(
    ready, direct, screener, supervisor, reason, accessioner, synthetic_pdf, make_user
):
    prior = preview_gynecology(screener, ready.pk).seen
    hold = raised(accessioner, ready, reason, ready.parts.order_by("sequence").last())
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=prior)
    decided(accessioner, hold, "reject", reviewed_material=True)
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=prior)
    assert nothing_signed()
    selected = GynecologyChoiceRevision.objects.get(pk=next(iter(direct.adequacies.values())))
    screen(screener, ready, direct.interpretation, selected, reason="Reviewed remaining work.")
    complete_review(make_user, ready)
    made = issue(screener, ready)
    frozen = selectors.version_content(supervisor, made.number)
    assert frozen["parts"][1]["rejected"] and frozen["parts"][1]["dispositions"]
    assert [part["designator"] for part in frozen["gynecology"]["parts"]] == ["A"]
    assert frozen["diagnoses"][0]["parts"] == ["A"]
    assert "Reviewed remaining work." not in str(frozen)


def test_material_out_and_back_requires_a_new_preview_and_current_clock(
    ready, direct, screener, supervisor, outside, inside, monkeypatch, synthetic_pdf
):
    before = preview_gynecology(screener, ready.pk)
    slide = ready.parts.first().slides.get()
    sent = dispatch.send(**sending(supervisor, ready, outside, slide))
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=before.seen)
    returned = returns.scan(**scanning(supervisor, sent, inside))
    now = preview_gynecology(screener, ready.pk)
    assert before.content == now.content
    assert seen.read(before.seen).differences(seen.read(now.seen)) == ["sources"]
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=before.seen)
    with monkeypatch.context() as patch:
        prior = returned.recorded_at - timedelta(microseconds=1)
        patch.setattr(services, "_database_clock", lambda: prior)
        with pytest.raises(ValidationError) as refused:
            issue(screener, ready, seen=now.seen)
    assert refused.value.code == "clock" and nothing_signed()
    assert issue(screener, ready, seen=now.seen).signed_at >= returned.recorded_at


def test_moves_and_merges_need_new_screening_before_issue(
    ready, direct, screener, supervisor, patient, duplicate, synthetic_pdf, make_user
):
    before = preview_gynecology(screener, ready.pk).seen
    move(supervisor, ready, patient, duplicate)
    move(supervisor, ready, duplicate, patient)
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=before)
    selected = GynecologyChoiceRevision.objects.get(pk=next(iter(direct.adequacies.values())))
    second = screen(screener, ready, direct.interpretation, selected, reason="Updated assignment.")
    complete_review(make_user, ready)
    shown = preview_gynecology(screener, ready.pk)
    merge(supervisor, patient, duplicate)
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=shown.seen)
    third = screen(screener, ready, direct.interpretation, selected, reason="Updated links.")
    complete_review(make_user, ready)
    assert third.merge_sequence > second.merge_sequence
    with pytest.raises(ValidationError):
        issue(screener, ready, seen=shown.seen)
    assert nothing_signed()
    assert issue(screener, ready).sequence == 1
    assert GynecologyRelease.objects.get().screen_id == third.pk


def test_copy_change_and_invalid_directory_entry_block_issue(
    ready, direct, screener, supervisor, accessioner, link, synthetic_pdf
):
    prior = preview_gynecology(screener, ready.pk).seen
    add(accessioner, ready, link)
    with pytest.raises(ValidationError) as stale:
        issue(screener, ready, seen=prior)
    assert stale.value.code == "changed"
    shown = preview_gynecology(screener, ready.pk)
    assert len(shown.destinations) == 1 and not shown.blockers
    affiliation(supervisor, link, False)
    assert copies.INVALID_COPY in preview_gynecology(screener, ready.pk).blockers
    with pytest.raises(ValidationError) as refused:
        issue(screener, ready, seen=shown.seen)
    assert refused.value.code == "invalid_copy"
    assert not Report.objects.exists() and not GynecologyRelease.objects.exists()


def test_portal_only_gets_the_issued_file_and_case_number_notice_for_eligible_sites(
    ready,
    direct,
    screener,
    supervisor,
    accessioner,
    link,
    clinic,
    identified,
    locmem,
    mailoutbox,
    django_capture_on_commit_callbacks,
    synthetic_pdf,
):
    ordering = reader(clinic, "ordering")
    copied = reader(link.client, "eligible", link.site)
    elsewhere = ClientSite.objects.create(client=link.client, name="Another site")
    wrong = reader(link.client, "outside", elsewhere)
    destination = add(accessioner, ready, link)
    with django_capture_on_commit_callbacks(execute=True):
        version = issue(screener, ready)
        assert not mailoutbox
        notices = list(Notice.objects.all())
        assert {row.recipient_id for row in notices} == {ordering.pk, copied.pk}
        assert all(row.reference == ready.number and row.data == {} for row in notices)
    assert ReportDestination.objects.get(version_id=version.pk).recipient_id == destination.pk
    assert len(mailoutbox) == 2
    for message in mailoutbox:
        assert ready.number in message.body and not message.attachments
        for private in (identified.family_name, IDENTIFIER_VALUE, direct.interpretation.wording):
            assert private not in message.body and private not in message.subject
    data = selectors.version_pdf(supervisor, version.number)[1]
    for account in (ordering, copied):
        assert selectors.portal_pdf(account, version.number) == (version.pk, data)
    with pytest.raises(ReportVersion.DoesNotExist):
        selectors.portal_pdf(wrong, version.number)


@pytest.mark.parametrize("failure", ["render", "event", "notice"])
def test_any_failed_issue_rolls_back_link_signature_files_copies_audit_and_notices(
    ready, direct, screener, accessioner, clinic, link, monkeypatch, failure, synthetic_pdf
):
    add(accessioner, ready, link)
    reader(clinic, "example-recipient")
    saved = archive(
        AuditEvent,
        Report,
        ReportVersion,
        SignOff,
        ReportFile,
        GynecologyRelease,
        Notice,
        ReportDestination,
    )
    shown = preview_gynecology(screener, ready.pk)
    notices = services.report_notices.record_notices

    def fail(*args, **kwargs):
        if failure == "render":
            raise RenderError("Synthetic internal error.")
        if failure == "notice":
            notices(*args, **kwargs)
            assert Notice.objects.exists()
        raise RuntimeError("Synthetic internal error.")

    with monkeypatch.context() as patch:
        if failure == "notice":
            patch.setattr(services.report_notices, "record_notices", fail)
        else:
            patch.setattr(services, "render_pdf" if failure == "render" else "record_event", fail)
        with pytest.raises(ValidationError if failure == "render" else RuntimeError) as refused:
            issue(screener, ready, seen=shown.seen)
        if failure == "render":
            assert refused.value.code == "not_rendered" and "internal" not in str(refused.value)
    assert archive(*saved) == saved
    assert issue(screener, ready, seen=shown.seen).sequence == 1


@pytest.mark.parametrize("factor", ["password", "authenticator"])
def test_factor_change_while_acquiring_the_case_invalidates_confirmation(
    ready, direct, screener, monkeypatch, synthetic_pdf, factor
):
    shown = preview_gynecology(screener, ready.pk)
    hold = services.document.hold_sources

    def changed(case_id):
        if factor == "password":
            screener.set_password("updated-example")
            screener.save(update_fields=["password"])
        else:
            with_authenticator(screener)
        return hold(case_id)

    monkeypatch.setattr(services.document, "hold_sources", changed)
    with pytest.raises(ValidationError) as refusal:
        issue(screener, ready, seen=shown.seen)
    assert refusal.value.code == "factors"
    assert nothing_signed() and not GynecologyRelease.objects.exists()
