"""Second review of sign-out claims and source locking (review round 2, the reviewer's module
adopted; SO07: a signer's name or a first identifier changed and changed back still refuses the
earlier page), using invented records."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from accounts.tests.test_confirm_identity import account_change, http_for, records
from cases.tests.conftest import PASSWORD
from core import lab_profile
from core.models import AuditEvent
from patients.services import add_identifier, set_identifier_status
from reports import rules, seen
from reports.models import ReportVersion
from reports.tests.conftest import nothing_signed, seen_by, sign
from reports.tests.test_concurrency import held_render  # noqa: F401 - fixture
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("renderer")]


def add_id(case, keeper, scheme, value):
    return add_identifier(
        actor=keeper,
        patient_id=case.patient_id,
        scheme=scheme.pk,
        issuer="Example desk",
        value=value,
    )


def set_active(keeper, ident, active):
    return set_identifier_status(
        actor=keeper,
        identifier_id=ident.pk,
        expected_revision=ident.revision,
        is_active=active,
        reason="Synthetic reconciliation.",
    )


def issued_content(version):
    return json.loads(ReportVersion.objects.with_content().get(pk=version.pk).content)


def test_restoring_signer_name_through_account_admin_requires_another_review(
    client, drafted, signer, make_user
):
    owner = make_user("example-account-owner", "admin", is_staff=True, is_superuser=True)
    console = http_for(owner)
    records(console, owner, "password")
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    page = client.get(url)
    assert page.status_code == 200
    original = page.context["preview"].seen
    initial_name = page.context["signer"]
    original_surname = signer.last_name
    for surname in ("Zzreviewer", original_surname):
        response = account_change(console, signer, last_name=surname, confirm_password=PASSWORD)
        assert response.status_code == 302
        signer.refresh_from_db()
        assert signer.last_name == surname
        if surname != original_surname:
            changed = client.get(url)
            assert changed.context["signer"] != initial_name
            assert "signer" in seen.read(original).differences(
                seen.read(changed.context["preview"].seen)
            )
    assert (
        AuditEvent.objects.filter(action="account.updated", object_id=str(signer.pk)).count() == 2
    )
    assert client.get(url).context["signer"] == initial_name
    result = client.post(url, {"seen": original, "confirm_password": PASSWORD})
    assert result.status_code == 200, (
        f"Old signing page issued R1 after two audited name changes: {result.status_code}"
    )
    assert nothing_signed()
    fresh = result.context["preview"].seen
    assert client.post(url, {"seen": fresh, "confirm_password": PASSWORD}).status_code == 302


@pytest.mark.parametrize("starting_id", [False, True], ids=["absent", "earlier-inactive"])
def test_restoring_the_first_active_identifier_requires_another_review(
    starting_id, drafted, signer, supervisor, mrn
):
    if starting_id:
        earlier = set_active(supervisor, add_id(drafted, supervisor, mrn, "SYN-EARLY"), False)
        add_id(drafted, supervisor, mrn, "SYN-RETAINED")
    original = seen_by(signer, drafted)
    if starting_id:
        transient = set_active(supervisor, earlier, True)
    else:
        transient = add_id(drafted, supervisor, mrn, "SYN-TRANSIENT")
    intermediate = seen_by(signer, drafted)
    assert seen.read(original).content != seen.read(intermediate).content
    set_active(supervisor, transient, False)
    restored = seen_by(signer, drafted)
    assert seen.read(original).content == seen.read(restored).content
    with pytest.raises(ValidationError) as stale:
        sign(signer, drafted, seen=original)
    assert stale.value.code == "changed" and nothing_signed()
    issued = issued_content(sign(signer, drafted, seen=restored))
    assert (issued["patient"]["identifier"] or {}).get("value") == (
        "SYN-RETAINED" if starting_id else None
    )


@pytest.mark.parametrize("commit", [True, False], ids=["commit", "rollback"])
def test_an_open_identifier_edit_blocks_signing_until_its_outcome(
    commit, drafted, signer, supervisor, mrn
):
    original = seen_by(signer, drafted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            add_id(drafted, supervisor, mrn, "SYN-CONTENDED")
            worker_pid, attempt = submit(pool, sign_claim, signer, drafted, original)
            wait_for_block(worker_pid, backend_pid(), attempt)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(ValidationError) as stale:
                attempt.result(timeout=WAIT)
            assert stale.value.code == "changed" and nothing_signed()
            version = sign(signer, drafted)
        else:
            version = attempt.result(timeout=WAIT)
    identifier = issued_content(version)["patient"]["identifier"]
    assert (identifier or {}).get("value") == ("SYN-CONTENDED" if commit else None)


def test_clearing_address_in_profile_refuses_old_page_and_one_restored_line_allows_issue(
    drafted, signer, make_user
):
    admin = make_user("example-profile-keeper", "admin")
    before = seen_by(signer, drafted)
    fields = ("address_line1", "address_line2", "city", "region", "postal_code", "country")
    lab, changed = lab_profile.save_identity(
        actor=admin, values=dict.fromkeys(fields, " \t\u00a0 ")
    )
    assert changed and lab.address_lines == []
    with pytest.raises(ValidationError) as blank:
        sign(signer, drafted, seen=before)
    assert blank.value.messages == [rules.NO_ADDRESS] and nothing_signed()
    lab_profile.save_identity(actor=admin, values={"address_line2": "Example Building C"})
    with pytest.raises(ValidationError) as stale:
        sign(signer, drafted, seen=before)
    assert stale.value.code == "changed" and nothing_signed()
    issued = issued_content(sign(signer, drafted))
    assert issued["laboratory"]["address"] == ["Example Building C"]


def test_reactivating_an_earlier_identifier_waits_until_the_reviewed_report_commits(
    drafted,
    signer,
    supervisor,
    mrn,
    held_render,  # noqa: F811 - imported pytest fixture
):
    earlier = set_active(supervisor, add_id(drafted, supervisor, mrn, "SYN-EARLIER"), False)
    add_id(drafted, supervisor, mrn, "SYN-REVIEWED")
    claim = seen_by(signer, drafted)
    rendering, finish = held_render
    with ThreadPoolExecutor(max_workers=2) as pool:
        signer_pid, signing = submit(pool, sign_claim, signer, drafted, claim)
        try:
            assert rendering.wait(timeout=WAIT)
            editor_pid, editing = submit(pool, set_active, supervisor, earlier, True)
            wait_for_block(editor_pid, signer_pid, editing)
        finally:
            finish.set()
        version = signing.result(timeout=WAIT)
        assert editing.result(timeout=WAIT).is_active
    assert issued_content(version)["patient"]["identifier"]["value"] == "SYN-REVIEWED"
    assert drafted.patient.identifiers.filter(is_active=True).earliest("pk").value == "SYN-EARLIER"
