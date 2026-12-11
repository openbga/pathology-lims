# ruff: noqa: F811 - pytest resolves the imported fixtures by name.
"""Staff workflows across each other's changes, posted only with the controls the rendered HTML
holds (as a browser sends them): four forms against five intervening actions, retries, a session
that timed out, a case moved under an open form, and a move's comparison kept by its own tab. The
independent review's reproductions (CC-01, CC-02, CC-03, CC-17, CC-23), adopted. A comparison is
told by its evidence (cases.corrections.read_evidence) and its address (data-vr-address), which
the page's script puts in the address bar. Synthetic data only."""

from datetime import date, timedelta

import pytest
from django.db.models.functions import Now
from django.test import Client as BrowserClient
from django.test.html import Element, parse_html
from django.urls import reverse

from accounts.models import AccountSession, KeptDraft
from cases import corrections
from cases.models import CaseCorrection
from cases.tests.conftest import PASSWORD
from cases.tests.test_correction_pages import case, other  # noqa: F401
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from patients.models import Patient
from patients.services import create_patient, set_patient_status
from signout.services import assign_case

pytestmark = pytest.mark.django_db
REASON = "The synthetic requisition was checked."


def nodes(node):
    if isinstance(node, Element):
        yield node
        for child in node.children:
            yield from nodes(child)


def contents(node):
    return "".join(
        contents(child) if isinstance(child, Element) else child for child in node.children
    )


def controls(response):
    """Read the controls a browser sends when the staff form is submitted."""
    assert response.status_code == 200
    document = parse_html(response.content.decode())
    forms = [
        node
        for node in nodes(document)
        if node.name == "form" and "vr-form" in dict(node.attributes).get("class", "").split()
    ]
    assert len(forms) == 1, "Expected one full-page staff form"
    data = {}
    for node in nodes(forms[0]):
        attrs = dict(node.attributes)
        name = attrs.get("name")
        if not name or "disabled" in attrs:
            continue
        if node.name == "textarea":
            data[name] = contents(node)
        elif node.name == "select":
            options = [dict(child.attributes) for child in nodes(node) if child.name == "option"]
            if options:
                selected = next((option for option in options if "selected" in option), options[0])
                data[name] = selected.get("value", "")
        elif node.name == "input":
            kind = attrs.get("type", "text")
            if kind in ("button", "submit", "file", "reset"):
                continue
            if kind in ("checkbox", "radio") and "checked" not in attrs:
                continue
            data[name] = attrs.get("value", "on" if kind in ("checkbox", "radio") else "")
    return data


@pytest.fixture
def colleague_user(make_user):
    return make_user("second-review-supervisor", "supervisor", grant=True)


@pytest.fixture
def third(supervisor, female):
    created = create_patient(
        actor=supervisor, sex=female, family_name="Zzreviewnext", birth_date=date(1989, 4, 8)
    )
    return Patient.objects.get(pk=created.pk)


def compare(browser, case, target, first=None):
    url = reverse("cases:move", args=[case.pk])
    # Restart is a link the user can select on a remembered comparison.
    first = browser.get(url) if first is None else first
    if controls(first).get("step") == "move":
        first = browser.get(first.context["restart_url"])
    find_data = controls(first)
    find_data.update(patient_lookup=target.number, find="1")
    found = browser.post(url, find_data)
    choose_data = controls(found)
    assert choose_data.get("patient"), "The exact patient-number match was not selected"
    selected = browser.post(url, choose_data)
    assert selected.status_code == 200 and destination(selected, case) == target.pk
    return selected


def destination(page, case):
    """The patient a drawn comparison moves the case to, as its evidence names it."""
    claim = corrections.read_evidence(
        controls(page).get("shown"), form="move", actor=page.wsgi_request.user, case_id=case.pk
    )
    return claim and claim["to"]


def address(page):
    """The address the page's script shows for a comparison drawn by a post (data-vr-address)."""
    document = parse_html(page.content.decode())
    for node in nodes(document):
        own = dict(node.attributes).get("data-vr-address")
        if own:
            return own
    return page.wsgi_request.get_full_path()


def open_work(browser, case, target, kind, changes=None):
    route = {"case": "correct", "part": "correct-part", "cancel": "cancel", "move": "move"}[kind]
    args = [case.pk, case.parts.get().pk] if kind == "part" else [case.pk]
    url = reverse("cases:" + route, args=args)
    page = compare(browser, case, target) if kind == "move" else browser.get(url)
    data = controls(page)
    data.update(reason=REASON)
    edits = {
        "case": {"clinical_history": "Synthetic history reviewed by operator one."},
        "part": {"containers": "4"},
        "cancel": {},
        "move": {"confirm": "on"},
    }
    data.update(edits[kind] if changes is None else changes)
    return url, data


@pytest.mark.parametrize("opened", ["case", "part", "cancel", "move"])
@pytest.mark.parametrize("intervening", ["case", "part", "move", "cancel", "assignment"])
def test_twenty_interleaved_staff_actions_use_only_rendered_form_controls(
    client, case, other, third, supervisor, colleague_user, pathologist, opened, intervening
):
    client.force_login(supervisor)
    colleague = BrowserClient()
    colleague.force_login(colleague_user)
    url, data = open_work(client, case, other, opened)

    if intervening == "assignment":
        assign_case(actor=colleague_user, case_id=case.pk, pathologist=pathologist, seen=None)
    else:
        changes = {
            "case": {"submitter_reference": "SYNTH-SECOND-51"},
            "part": {"site_text": "Synthetic reviewed site"},
            "move": {"confirm": "on"},
            "cancel": {},
        }[intervening]
        concurrent_path, concurrent_data = open_work(colleague, case, third, intervening, changes)
        assert colleague.post(concurrent_path, concurrent_data).status_code == 302

    prior = set(CaseCorrection.objects.filter(case_id=case.pk).values_list("pk", flat=True))
    count = AuditEvent.objects.count()
    response = client.post(url, data)
    new = CaseCorrection.objects.filter(case_id=case.pk).exclude(pk__in=prior)
    accepted = intervening == "assignment" or (intervening == "part" and opened != "part")
    if accepted:
        assert response.status_code == 302
        row = new.get()
        assert (
            row.kind
            == {"case": "details", "part": "part", "cancel": "cancel", "move": "move"}[opened]
        )
        assert row.reason == REASON and row.recorded_by_id == supervisor.pk
        case.refresh_from_db()
        if opened == "case":
            assert case.clinical_history == data["clinical_history"]
        elif opened == "part":
            assert case.parts.get().containers == 4
        elif opened == "move":
            assert case.patient_id == other.pk
        else:
            assert case.cancelled_at is not None
    else:
        assert response.status_code == (404 if intervening == "cancel" else 200)
        assert not new.exists() and AuditEvent.objects.count() == count
        if response.status_code == 200:
            assert b'role="alert"' in response.content
            if opened == "move":
                assert "confirm" not in controls(response)


@pytest.mark.parametrize("kind", ["case", "part"])
def test_retry_from_the_rendered_reconciliation_form_preserves_both_operators_changes(
    client, case, other, supervisor, colleague_user, kind
):
    client.force_login(supervisor)
    colleague = BrowserClient()
    colleague.force_login(colleague_user)
    path, typed = open_work(client, case, other, kind)
    colleague_edits = {
        "case": {"submitter_reference": "SYNTH-KEPT-63"},
        "part": {"site_text": "Synthetic retained specimen site"},
    }[kind]
    _, concurrent = open_work(colleague, case, other, kind, colleague_edits)
    assert colleague.post(path, concurrent).status_code == 302
    refusal = client.post(path, typed)
    retry = controls(refusal)
    assert all(retry[name] == value for name, value in colleague_edits.items())
    assert client.post(path, retry).status_code == 302
    case.refresh_from_db()
    if kind == "case":
        assert case.submitter_reference == colleague_edits["submitter_reference"]
        assert case.clinical_history == typed["clinical_history"]
    else:
        part = case.parts.get()
        assert part.site_text == colleague_edits["site_text"] and part.containers == 4


def test_actual_session_timeout_restores_cancellation_at_the_reviewed_revision(
    client, case, other, supervisor, colleague_user, accessioner
):
    client.force_login(accessioner)
    url, typed = open_work(client, case, other, "cancel")
    typed["reason"] = "The synthetic referral was withdrawn."
    assert (
        AccountSession.objects.filter(user=accessioner, ended_at__isnull=True).update(
            last_active_at=Now() - timedelta(hours=2)
        )
        == 1
    )
    timed_out = client.post(url, typed)
    assert timed_out.status_code == 302
    copy = KeptDraft.objects.get(user=accessioner, form=f"case-cancel-{case.pk}")
    assert copy.values["reason"] == typed["reason"] and copy.revision == case.revision

    colleague = BrowserClient()
    colleague.force_login(colleague_user)
    corrected_url, changes = open_work(colleague, case, other, "case")
    assert colleague.post(corrected_url, changes).status_code == 302
    original = case.revision
    case.refresh_from_db()
    assert case.revision == original + 1
    client.force_login(accessioner)
    restored = controls(client.get(url))
    assert restored["expected_revision"] == str(original)
    assert restored["reason"] == typed["reason"]
    refused = client.post(url, restored)
    assert refused.status_code == 200
    copy.refresh_from_db()
    case.refresh_from_db()
    assert copy.taken_at is not None and case.cancelled_at is None
    assert not CaseCorrection.objects.filter(case=case, kind="cancel").exists()


@pytest.mark.parametrize("kind", ["case", "part", "cancel"])
def test_redrawn_form_shows_the_new_patient_before_accepting_an_edit_started_for_the_previous_one(
    client, case, supervisor, colleague_user, other, kind
):
    client.force_login(supervisor)
    colleague = BrowserClient()
    colleague.force_login(colleague_user)
    edits = {
        "case": {"clinical_history": "Synthetic first requisition."},
        "part": {"container_label": "Synthetic label for first requisition"},
        "cancel": {},
    }[kind]
    path, old = open_work(client, case, other, kind, edits)
    move_url, move = open_work(colleague, case, other, "move")
    assert colleague.post(move_url, move).status_code == 302
    refused = client.post(path, old)
    assert refused.status_code == 200
    before = CaseCorrection.objects.filter(case=case).count()
    retry = controls(refused)
    if other.number.encode() in refused.content:
        return
    # Without the reviewed patient number, an unchanged retry should send the user to review.
    client.post(path, retry)
    assert CaseCorrection.objects.filter(case=case).count() == before, (
        f"The {kind} form accepted its new patient claim without showing the new patient's number."
    )


@pytest.mark.confirmation
def test_return_from_confirming_a_reveal_restores_the_same_tabs_comparison(
    client, supervisor, case, other, third
):
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    login = client.post(
        reverse("account_login"), {"login": supervisor.username, "password": PASSWORD}
    )
    assert login.status_code == 302
    first = compare(client, case, other)
    first_url = address(first)
    requested = client.post(
        reverse("patients:reveal", args=[other.pk, "name"]),
        headers={"HX-Request": "true", "HX-Current-URL": f"http://testserver{first_url}"},
    )
    assert requested.status_code == 204 and "HX-Redirect" in requested
    prompt = client.get(requested["HX-Redirect"])
    assert prompt.status_code == 200
    # A second tab in this same browser chooses another destination while the first tab is at
    # the confirmation page. The first tab should resume its own original comparison.
    second = compare(client, case, third, first=first)
    assert third.number.encode() in second.content
    confirm = controls(prompt)
    confirm["confirm_password"] = PASSWORD
    restored = client.post(reverse("account-confirm-reveal"), confirm, follow=True)
    assert restored.status_code == 200 and restored.redirect_chain
    assert not AccessRecord.objects.filter(account=supervisor, kind=AccessKind.REVEALED).exists()
    assert destination(restored, case) == other.pk, (
        "The first tab returned from confirmation comparing the second tab's destination."
    )


def test_unavailable_move_target_carries_the_reason_through_a_real_reselection(
    client, supervisor, case, patient, other, third
):
    client.force_login(supervisor)
    url, saved = open_work(client, case, other, "move")
    set_patient_status(
        actor=supervisor,
        patient_id=other.pk,
        expected_revision=other.revision,
        is_active=False,
        reason="Synthetic duplicate was retired.",
    )
    blocked = client.post(url, saved)
    recovered = controls(blocked)
    assert recovered["reason"] == REASON and b'role="alert"' in blocked.content
    reselection = compare(client, case, third, first=blocked)
    reviewed = controls(reselection)
    assert reviewed["reason"] == REASON
    assert "confirm" not in reviewed
    reviewed["confirm"] = "on"
    assert client.post(url, reviewed).status_code == 302
    case.refresh_from_db()
    assert case.patient_id == third.pk
    assert CaseCorrection.objects.filter(case=case, kind="move", reason=REASON).count() == 1


def test_move_confirmation_carries_evidence_of_the_comparison(client, case, other, supervisor):
    client.force_login(supervisor)
    page = compare(client, case, other)
    comparison = controls(page)
    assert bool(comparison.get("shown")), (
        "The comparison form contains only editable revision and patient claims."
    )
    claim = corrections.read_evidence(
        comparison["shown"], form="move", actor=supervisor, case_id=case.pk
    )
    assert (claim["patient"], claim["to"]) == (case.patient_id, other.pk)
    assert not {"from_patient", "to_patient", "expected_revision"}.intersection(comparison)
