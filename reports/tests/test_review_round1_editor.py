"""Independent staff workflows at the signing form, case pages and shared confirmation callers
(review round 1, the reviewer's module adopted: SO05, SO07, SO11, SO14)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from allauth.mfa.models import Authenticator
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from django.contrib.auth.models import Group
from django.db import transaction
from django.urls import reverse
from django.utils import timezone as dj_timezone

from accounts import confirmation
from accounts.tests.test_confirm_identity import limits_data, sign_in_failures, with_authenticator
from cases.tests.conftest import PASSWORD
from core import lab_profile, signoffs
from core.models import SignOff, SignOffMeaning
from histology.checking import handoffs, histology_work, mark_ready_again, send_back
from reports import rules
from reports.models import ReportVersion
from reports.tests.conftest import nothing_signed, part_ids
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.test_review_diagnosis_round1_interface import content, descendants, main

pytestmark = pytest.mark.django_db(transaction=True)

MISTYPED = "synthetic-incorrect-entry"


def url(case, route="reports:sign"):
    return reverse(route, args=[case.pk])


def links(response):
    return [
        (content(node).strip(), dict(node.attributes).get("href", ""))
        for node in descendants(main(response), "a")
    ]


def controls(response):
    return {
        attrs["name"]: attrs.get("value", "")
        for node in descendants(main(response), "input")
        if (attrs := dict(node.attributes)).get("name")
        in {"seen", "confirm_password", "confirm_code"}
    }


def post(client, case, shown, **changes):
    return client.post(url(case), {"seen": shown["seen"], "confirm_password": PASSWORD, **changes})


def test_the_name_presented_for_signature_is_the_name_that_will_be_issued(
    client, signer, drafted, renderer
):
    signer.first_name, signer.last_name = "Ira", "Synthetic"
    signer.save(update_fields=["first_name", "last_name"])
    client.force_login(signer)
    opened = client.get(url(drafted))
    assert "Ira Synthetic (you)" in content(main(opened))

    # An ordinary staff account profile correction; assignment, role and password stay the same.
    signer.last_name = "Example"
    signer.save(update_fields=["last_name"])
    response = post(client, drafted, controls(opened))
    issued = list(SignOff.objects.values_list("signer_name", flat=True))
    assert response.status_code == 200 and not issued, (
        "The version was issued under a name the signer had not reviewed.",
        issued,
    )
    assert "Ira Example (you)" in content(main(response))
    assert post(client, drafted, controls(response)).status_code == 302
    assert SignOff.objects.get().signer_name == "Ira Example"


@pytest.mark.parametrize("method", ["return-to-old-page", "submit-second-tab", "another-reader"])
def test_a_case_already_signed_leads_to_the_issued_version_after_a_profile_correction(
    method, client, signer, drafted, supervisor, make_user, renderer
):
    client.force_login(signer)
    opened = client.get(url(drafted))
    shown = controls(opened)
    issued = post(client, drafted, shown)
    assert issued.status_code == 302
    version = ReportVersion.objects.get()
    version_url = reverse("reports:version", args=[version.number])
    assert issued.url == version_url
    extra_address = "91 New Synthetic Avenue"
    lab_profile.save_identity(
        actor=make_user("synthetic-profile-editor", "admin"),
        values={"address_line1": extra_address},
    )

    if method == "another-reader":
        client.force_login(supervisor)
    response = (
        post(client, drafted, shown) if method == "submit-second-tab" else client.get(url(drafted))
    )
    assert ReportVersion.objects.count() == 1
    if response.status_code == 302:
        assert response.url == version_url
        return
    assert not controls(response)
    # A link to the frozen version is usable even for staff who may read only its metadata.
    rendered = content(main(response))
    assert rules.ALREADY.format(number=version.number) in rendered
    if method == "another-reader":
        assert supervisor.username + " (you)" not in rendered, "The reader is labelled as signer."
    assert extra_address not in rendered and any(
        target == version_url for _, target in links(response)
    ), (
        "Closed signing form renders the new laboratory address under the issued version number.",
        extra_address in rendered,
        version_url in dict(links(response)).values(),
    )


@pytest.mark.confirmation
def test_recovery_codes_survive_a_password_typo_and_a_fresh_code_signs_after_handoff(
    client, signer, drafted, histotechnologist, renderer
):
    with_authenticator(signer)
    first, second, *_ = RecoveryCodes.activate(signer).get_unused_codes()

    def unused():
        return RecoveryCodes(
            Authenticator.objects.get(user=signer, type="recovery_codes")
        ).get_unused_codes()

    client.force_login(signer)
    shown = controls(client.get(url(drafted)))
    assert shown["confirm_code"] == shown["confirm_password"] == ""
    typo = post(client, drafted, shown, confirm_password=MISTYPED, confirm_code=first)
    assert "Incorrect password." in content(main(typo))
    assert controls(typo) == shown and first in unused() and nothing_signed()
    sent = send_back(
        actor=signer,
        case_id=drafted.pk,
        reason="Synthetic review request.",
        seen_handoffs=handoffs(drafted.pk),
        seen_work=histology_work(drafted.pk),
    )
    mark_ready_again(actor=histotechnologist, case_id=drafted.pk, send_back_id=sent.pk)
    stale = post(client, drafted, controls(typo), confirm_code=first)
    ready = controls(stale)
    assert (
        ready["seen"] != shown["seen"] and ready["confirm_password"] == ready["confirm_code"] == ""
    )
    assert "sent back to histology, or marked ready again" in content(main(stale))
    assert first not in unused() and second in unused() and nothing_signed()
    assert all(s not in stale.content.decode() for s in [first, second, MISTYPED, PASSWORD])

    success = post(client, drafted, ready, confirm_code=second)
    assert success.status_code == 302 and second not in unused()
    assert success.url == reverse("reports:version", args=[ReportVersion.objects.get().number])
    assert confirmation.PASSWORD_PROOF_KEY not in client.session


@pytest.mark.confirmation
def test_a_signature_and_the_existing_confirmation_form_have_their_own_session_semantics(
    client, signer, drafted, renderer
):
    signer.groups.add(Group.objects.get_or_create(name="admin")[0])
    client.force_login(signer)
    limits = reverse("session-limits-edit", args=["staff"])
    assert "confirm_password" in controls(client.get(limits))
    assert post(client, drafted, controls(client.get(url(drafted)))).status_code == 302
    assert confirmation.PASSWORD_PROOF_KEY not in client.session
    assert "confirm_password" in controls(client.get(limits))
    failed = client.post(limits, limits_data(confirm_password=MISTYPED))
    assert "Incorrect password." in content(main(failed))
    assert confirmation.PASSWORD_PROOF_KEY not in client.session
    assert client.post(limits, limits_data(confirm_password=PASSWORD)).status_code == 302
    assert confirmation.PASSWORD_PROOF_KEY in client.session
    assert "confirm_password" not in controls(client.get(limits))
    assert ReportVersion.objects.count() == SignOff.objects.count() == 1


def test_the_case_actions_follow_the_drafts_and_the_issued_version(
    client, signer, assigned, renderer
):
    client.force_login(signer)
    case_url = url(assigned, "signout:case")
    general = url(assigned, "cases:detail")
    assert ("Pathologist", case_url) in links(client.get(general))
    assert client.get(case_url).context["header_primary"] == "draft"
    save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=part_ids(assigned),
        text="Synthetic grouped wording.",
    )
    ready = client.get(case_url)
    assert ready.context["header_primary"] == "sign" and ("Sign out", url(assigned)) in links(ready)
    assert post(client, assigned, controls(client.get(url(assigned)))).status_code == 302
    version = ReportVersion.objects.get()
    target = reverse("reports:version", args=[version.number])
    for route in (case_url, general):
        page = client.get(route)
        assert ("Sign out", url(assigned)) not in links(page)
        assert (version.number, target) in links(page)
        panels = [
            node
            for node in descendants(main(page), "h2")
            if dict(node.attributes).get("id") == "report-versions-heading"
        ]
        assert len(panels) == 1


def test_old_signoff_meanings_keep_their_clock_and_an_explicit_offset_round_trips(signer):
    stamp = datetime(2026, 8, 2, 8, 1, 2, 543210, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    facts = {"specification": "Synthetic worksheet", "revision": 3}
    before = dj_timezone.now()
    with transaction.atomic():
        rows = [
            signoffs.sign(
                signer=signer,
                meaning=meaning,
                record_type="synthetic.worksheet",
                record_id=7,
                facts=facts,
                **clock,
            )
            for meaning, clock in [
                (SignOffMeaning.APPROVED, {}),
                (SignOffMeaning.ACKNOWLEDGED, {}),
                (SignOffMeaning.REVIEWED, {"signed_at": stamp}),
            ]
        ]
    after = dj_timezone.now()
    for row in rows:
        row.refresh_from_db()
        assert signoffs.intact(row) and signoffs.signed(row)["record"] == facts
        if row.meaning == SignOffMeaning.REVIEWED:
            assert row.signed_at == stamp.astimezone(UTC)
        else:
            assert before <= row.signed_at <= after


def test_case_header_and_signing_page_agree_before_laboratory_setup(
    client, signer, ready_case, supervisor
):
    from core.models import Lab
    from reports.services import NO_LABORATORY

    assert not Lab.objects.filter(pk=1).exists()
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(
        actor=signer,
        case_id=ready_case.pk,
        parts=part_ids(ready_case),
        text="Synthetic grouped wording.",
    )
    client.force_login(signer)
    blocked = client.get(url(ready_case))
    assert NO_LABORATORY in content(main(blocked)) and not controls(blocked)
    review = client.get(url(ready_case, "signout:case"))
    assert ("Sign out", url(ready_case)) not in links(review)
    assert NO_LABORATORY in content(main(review))


@pytest.mark.parametrize("factor", ["password", "second_factor"])
def test_handoff_and_factor_error_are_both_told_to_the_original_signer(
    client, signer, drafted, supervisor, pathologist_two, monkeypatch, factor
):
    from reports import views

    if factor == "second_factor":
        with_authenticator(signer)
    client.force_login(signer)
    shown = controls(client.get(url(drafted)))
    sign = views.sign_out

    def attempt(**values):
        try:
            return sign(**values)
        finally:
            current = drafted.assignments.get(replaced_by__isnull=True)
            assign_case(
                actor=supervisor,
                case_id=drafted.pk,
                seen=current.pk,
                pathologist=pathologist_two.pk,
                reason="Scheduled coverage.",
            )

    monkeypatch.setattr(views, "sign_out", attempt)
    inputs = {"confirm_password" if factor == "password" else "confirm_code": MISTYPED}
    response = post(client, drafted, shown, **inputs)
    assert nothing_signed() and sign_in_failures(signer) == [("reauth_failed", factor)]
    rendered = content(main(response))
    assert not controls(response)
    assert rules.NOT_YOURS.format(person=pathologist_two.username) in rendered
    assert MISTYPED not in rendered and PASSWORD not in rendered
    error = "Incorrect password." if factor == "password" else "Incorrect code."
    assert error in rendered, response.context["form"].errors


def test_a_blocked_writer_can_take_the_documented_cancel_action(client, signer, assigned):
    client.force_login(signer)
    response = client.get(url(assigned))
    assert rules.NOT_COVERED.format(parts="A, B") in content(main(response))
    assert not controls(response) and nothing_signed()
    assert ("Cancel", url(assigned, "signout:case")) in links(response)


def test_an_account_without_a_usable_password_is_told_before_being_asked_to_sign(
    client, signer, drafted
):
    from reports.services import NO_PASSWORD

    signer.set_unusable_password()
    signer.save(update_fields=["password"])
    client.force_login(signer)
    response = client.get(url(drafted))
    assert not controls(response) and NO_PASSWORD in content(main(response)), (
        "A signer without a usable password is offered a password and Sign out."
    )
    review = client.get(url(drafted, "signout:case"))
    assert ("Sign out", url(drafted)) not in links(review)
    assert nothing_signed()


def test_repeating_a_case_panel_registration_does_not_repeat_its_heading(
    client, signer, drafted, renderer, monkeypatch
):
    from django.apps import apps

    from cases import actions

    client.force_login(signer)
    assert post(client, drafted, controls(client.get(url(drafted)))).status_code == 302
    monkeypatch.setattr(actions, "_panels", [])
    for _ in range(2):
        apps.get_app_config("reports").ready()
    page = client.get(url(drafted, "cases:detail"))
    headings = [
        node
        for node in descendants(main(page), "h2")
        if dict(node.attributes).get("id") == "report-versions-heading"
    ]
    assert len(headings) == 1
