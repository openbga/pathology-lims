"""A sign page signs only what its operator reviewed (reports.seen, .services and .views): the page
carries a claim of the reader, the case's revision, its assignment, its draft history's
latest case sequence, its histology handoffs and work, and a keyed digest of the content, signed
by the server; the sign-out compares each under its locks. Every way the page can be out of date
is refused with nothing signed, including a change undone before the post (a draft saved and saved
back, removed and drafted again, a reassignment and its reversal, a send-back and ready-again). A
refused page is drawn again from one reading taken after the attempt and from nothing else: each
test puts two successive changes in between, the first while the signature is attempted and the
second just before the redraw, and the redraw says only what that reading implies, with a new
claim, no password and no message left from the attempt. Synthetic data only."""

import re
from html import unescape

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Q
from django.urls import reverse

from accounts.roles import SIGN_OUT_CAPABILITY
from cases import status
from cases.tests.conftest import PASSWORD
from histology.checking import handoffs, mark_ready_again, reject_slide, send_back
from histology.microtomy import cut_again
from histology.models import SendBack, Slide
from reports import rules, seen, services, views
from reports.models import ReportVersion
from reports.selectors import preview_content
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import nothing_signed, seen_by, sign
from signout.diagnosis import remove_diagnosis, save_diagnosis
from signout.models import Diagnosis
from signout.services import assign_case

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]

WRONG = "wrong-guess-729"


# --- Changes, as the services make them ---------------------------------------------------------


def first_draft(case):
    return Diagnosis.objects.filter(case=case, removed_at__isnull=True).order_by("pk").first()


def save_text(signer, case, text):
    """Save the case's first draft with another diagnosis, its parts and other texts kept."""
    draft = first_draft(case)
    save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=list(draft.links.filter(released_at__isnull=True).values_list("part_id", flat=True)),
        text=text,
        microscopic=draft.microscopic,
        comment=draft.comment,
        diagnosis_id=draft.pk,
        expected_revision=draft.revision,
    )


def remove_first(signer, case):
    draft = first_draft(case)
    parts = list(draft.links.filter(released_at__isnull=True).values_list("part_id", flat=True))
    remove_diagnosis(
        actor=signer, case_id=case.pk, diagnosis_id=draft.pk, expected_revision=draft.revision
    )
    return parts, draft.text


def handover(supervisor, case, to):
    current = case.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor, case_id=case.pk, pathologist=to.pk, seen=current.pk, reason="Coverage."
    )


def sent_back(signer, case):
    send_back(actor=signer, case_id=case.pk, reason="Recut A.", seen_handoffs=handoffs(case.pk))


def ready_again(histotechnologist, case):
    open_one = SendBack.objects.get(case=case, resolved_at__isnull=True)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=open_one.pk)


def rejected(histotechnologist, case, slide, *, to_cut_again):
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=Slide.objects.get(pk=slide.pk).revision,
        reason="Folded section.",
        to_cut_again=to_cut_again,
    )


def capability(user):
    return Permission.objects.get(codename=SIGN_OUT_CAPABILITY, content_type__app_label="accounts")


def pathologist_role():
    return Group.objects.get(name="pathologist")


def cancelled(monkeypatch, case):
    """`case` reads Cancelled: a closed stage tested before every other, as pull request #19
    registers it (cases.status, `first=True`). Until that is merged, a stage of that code is
    registered for this case alone, last, which this registry tests first."""
    if hasattr(status, "PRECEDING"):
        stage = status.Stage("cancelled", "Cancelled", Q(pk=case.pk), closed=True, first=True)
        monkeypatch.setattr(status, "PRECEDING", [stage])
    else:
        stage = status.Stage("cancelled", "Cancelled", Q(pk=case.pk), closed=True)
        monkeypatch.setattr(status, "STAGES", [*status.STAGES, stage])


def refused_as_changed(call):
    with pytest.raises(ValidationError) as caught:
        call()
    assert caught.value.messages == [services.CHANGED]
    assert nothing_signed()


# --- The service: what the page showed, compared under the locks ---------------------------------


def test_a_draft_saved_and_saved_back_is_a_change(signer, drafted):
    shown = seen_by(signer, drafted)
    text = first_draft(drafted).text
    save_text(signer, drafted, "Dysplastic nevus.")
    save_text(signer, drafted, text)
    # The report reads as the page showed it; the draft history does not.
    assert seen.read(seen_by(signer, drafted)).content == seen.read(shown).content
    refused_as_changed(lambda: sign(signer, drafted, seen=shown))


def test_a_draft_removed_and_drafted_again_is_a_change(signer, drafted):
    shown = seen_by(signer, drafted)
    parts, text = remove_first(signer, drafted)
    save_diagnosis(actor=signer, case_id=drafted.pk, parts=parts, text=text)
    refused_as_changed(lambda: sign(signer, drafted, seen=shown))


def test_a_reassignment_and_its_reversal_is_a_change(signer, supervisor, drafted, pathologist_two):
    shown = seen_by(signer, drafted)
    handover(supervisor, drafted, pathologist_two)
    handover(supervisor, drafted, signer)
    refused_as_changed(lambda: sign(signer, drafted, seen=shown))


def test_a_send_back_and_ready_again_is_a_change(signer, histotechnologist, drafted):
    shown = seen_by(signer, drafted)
    sent_back(signer, drafted)
    ready_again(histotechnologist, drafted)
    refused_as_changed(lambda: sign(signer, drafted, seen=shown))


def test_a_slide_rejected_while_the_case_stays_ready_is_a_change(
    slide_case, signer, histotechnologist
):
    case, slide = slide_case
    shown = seen_by(signer, case)
    rejected(histotechnologist, case, slide, to_cut_again=False)
    assert status.status_of(signer, case) == "ready_for_review"
    refused_as_changed(lambda: sign(signer, case, seen=shown))


def test_a_correction_of_the_case_is_a_change(signer, drafted):
    shown = seen_by(signer, drafted)
    with connection.cursor() as cursor:  # a correction's revision (cases.corrections, PR #19)
        cursor.execute("UPDATE cases_case SET revision = revision + 1 WHERE id = %s", [drafted.pk])
    refused_as_changed(lambda: sign(signer, drafted, seen=shown))


def test_a_claim_of_another_reader_or_case_or_changed_in_the_browser_is_refused(
    signer, drafted, viewer_pathologist, another_case
):
    another_reader = seen_by(viewer_pathologist, drafted)
    another_case_claim = seen_by(signer, another_case)
    shown = seen_by(signer, drafted)
    altered = shown[:-1] + ("A" if shown[-1] != "A" else "B")
    for claim in (another_reader, another_case_claim, altered, shown.replace(":", ";", 1)):
        refused_as_changed(lambda claim=claim: sign(signer, drafted, seen=claim))
    sign(signer, drafted, seen=shown)
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("what", ["capability", "role"])
def test_a_permission_removed_is_refused_and_given_back_signs(signer, drafted, what):
    shown = seen_by(signer, drafted)
    held = signer.user_permissions if what == "capability" else signer.groups
    grant = capability(signer) if what == "capability" else pathologist_role()
    held.remove(grant)
    message = rules.NO_CAPABILITY if what == "capability" else rules.NOT_ALLOWED
    with pytest.raises(Exception) as caught:
        sign(signer, drafted, seen=shown)
    assert message in str(getattr(caught.value, "messages", caught.value))
    assert nothing_signed()
    # Given back: the page showed nothing that changed, and the signer holds it as it signs.
    held.add(grant)
    sign(signer, drafted, seen=shown)
    assert ReportVersion.objects.count() == 1


def test_a_cancelled_case_is_not_signed_out(signer, drafted, monkeypatch):
    """Sign-out refuses any case whose status is not exactly Ready for review: a cancelled case
    reads Cancelled, a closed stage tested before the others."""
    shown = seen_by(signer, drafted)
    cancelled(monkeypatch, drafted)
    assert status.status_of(signer, drafted) == "cancelled"
    with pytest.raises(ValidationError) as caught:
        sign(signer, drafted, seen=shown)
    assert caught.value.messages == [rules.NOT_READY.format(status="Cancelled")]
    assert nothing_signed()
    assert (
        rules.NOT_READY.format(status="Cancelled") in preview_content(signer, drafted.pk).blockers
    )


# --- The page: refused, and drawn again from one reading after the attempt -----------------------


def sign_url(case):
    return reverse("reports:sign", args=[case.pk])


def claim_on(response):
    return re.search(r'name="seen" value="([^"]*)"', response.content.decode()).group(1)


def between(monkeypatch, *, during=None, before_redraw=None):
    """Run `during` as the signature is attempted (before the service reads anything) and
    `before_redraw` after the refusal, before the redraw's reading."""
    if during is not None:
        attempt = views.sign_out

        def attempted(**values):
            during()
            return attempt(**values)

        monkeypatch.setattr(views, "sign_out", attempted)
    if before_redraw is not None:
        redraw = views._sign_context

        def redrawn(*args, **kwargs):
            before_redraw()
            return redraw(*args, **kwargs)

        monkeypatch.setattr(views, "_sign_context", redrawn)


def attempt(client, user, case, monkeypatch, *, password=PASSWORD, **changes):
    client.force_login(user)
    shown = claim_on(client.get(sign_url(case)))
    between(monkeypatch, **changes)
    response = client.post(sign_url(case), {"seen": shown, "confirm_password": password})
    assert response.status_code == 200
    return response, shown


def said(response):
    """The redrawn page's notices: (Not signed, Changed, Cannot sign yet) messages."""
    context = response.context
    return list(context["refusal"]), list(context["changes"]), list(context["preview"].blockers)


def redrawn_from_now(response, shown, user, case):
    """The redraw carries a new claim, this reading's, and nothing typed."""
    text = unescape(response.content.decode())
    claim = response.context["form"]["seen"].value()
    assert claim != shown and claim == preview_content(user, case.pk).seen
    assert PASSWORD not in text and WRONG not in text
    assert nothing_signed()
    return text


def test_two_saves_meanwhile_redraw_the_latest(client, signer, drafted, monkeypatch):
    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        during=lambda: save_text(signer, drafted, "Dysplastic nevus."),
        before_redraw=lambda: save_text(signer, drafted, "Dysplastic nevus, mild atypia."),
    )
    refusal, changes, blockers = said(response)
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["history"]]
    assert blockers == []
    text = redrawn_from_now(response, shown, signer, drafted)
    assert "Dysplastic nevus, mild atypia." in text and "Dysplastic nevus.<" not in text


def test_a_removal_and_a_new_draft_meanwhile_leave_no_part_named(
    client, signer, drafted, monkeypatch
):
    removed = {}

    def remove():
        removed["parts"], removed["text"] = remove_first(signer, drafted)

    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        during=remove,
        before_redraw=lambda: save_diagnosis(
            actor=signer, case_id=drafted.pk, parts=removed["parts"], text=removed["text"]
        ),
    )
    refusal, changes, blockers = said(response)
    # The attempt was refused for part A without a diagnosis; the redraw's reading covers it.
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["history"]]
    assert blockers == []
    assert "without one" not in redrawn_from_now(response, shown, signer, drafted).lower()


def test_a_reassignment_and_its_reversal_meanwhile_name_no_other_pathologist(
    client, signer, supervisor, drafted, pathologist_two, monkeypatch
):
    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        during=lambda: handover(supervisor, drafted, pathologist_two),
        before_redraw=lambda: handover(supervisor, drafted, signer),
    )
    refusal, changes, blockers = said(response)
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["assignment"]]
    assert blockers == []
    text = redrawn_from_now(response, shown, signer, drafted)
    assert pathologist_two.username not in text
    assert rules.NOT_YOURS.split("{person}")[1] not in text


def test_a_send_back_and_ready_again_meanwhile_say_no_stage_of_the_attempt(
    client, signer, histotechnologist, drafted, monkeypatch
):
    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        during=lambda: sent_back(signer, drafted),
        before_redraw=lambda: ready_again(histotechnologist, drafted),
    )
    refusal, changes, blockers = said(response)
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["handoffs"]]
    assert blockers == []
    assert "In histology" not in redrawn_from_now(response, shown, signer, drafted)


def test_a_slide_rejected_and_cut_again_meanwhile_say_the_case_as_it_is(
    client, slide_case, signer, histotechnologist, he, monkeypatch
):
    case, slide = slide_case

    def recut():
        cut_again(
            actor=histotechnologist,
            case_id=case.pk,
            slide_id=slide.pk,
            first=Slide.objects.filter(block_id=slide.block_id).count() + 1,
            stain=he.pk,
        )

    response, shown = attempt(
        client,
        signer,
        case,
        monkeypatch,
        during=lambda: rejected(histotechnologist, case, slide, to_cut_again=True),
        before_redraw=recut,
    )
    refusal, changes, blockers = said(response)
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["work"]]
    assert blockers == [rules.NOT_READY.format(status="In histology")]
    redrawn_from_now(response, shown, signer, case)


@pytest.mark.parametrize("what", ["capability", "role"])
def test_a_permission_removed_and_given_back_meanwhile_is_said_as_changed_back(
    client, signer, drafted, monkeypatch, what
):
    held = signer.user_permissions if what == "capability" else signer.groups
    grant = capability(signer) if what == "capability" else pathologist_role()
    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        during=lambda: held.remove(grant),
        before_redraw=lambda: held.add(grant),
    )
    refusal, changes, blockers = said(response)
    assert refusal == [views.CHANGED_BACK] and changes == [] and blockers == []
    text = unescape(response.content.decode())
    assert rules.NO_CAPABILITY not in text and rules.NOT_ALLOWED not in text
    assert 'name="confirm_password"' in text
    # The claim is the page's own still: signing again signs.
    assert claim_on(response) == shown
    assert nothing_signed()


def test_a_case_cancelled_meanwhile_says_so_and_offers_no_signature(
    client, signer, drafted, monkeypatch
):
    response, shown = attempt(
        client, signer, drafted, monkeypatch, during=lambda: cancelled(monkeypatch, drafted)
    )
    refusal, changes, blockers = said(response)
    assert refusal == [] and changes == []
    assert blockers == [rules.NOT_READY.format(status="Cancelled")]
    assert 'name="confirm_password"' not in response.content.decode()
    assert nothing_signed()


def test_a_wrong_password_and_a_change_meanwhile_say_both(client, signer, drafted, monkeypatch):
    response, shown = attempt(
        client,
        signer,
        drafted,
        monkeypatch,
        password=WRONG,
        during=lambda: save_text(signer, drafted, "Dysplastic nevus."),
    )
    refusal, changes, _blockers = said(response)
    assert refusal == [services.CHANGED] and changes == [views.CHANGES["history"]]
    assert response.context["form"].errors["confirm_password"] == ["Incorrect password."]
    redrawn_from_now(response, shown, signer, drafted)
