"""Competing changes must wait for the owning transaction and recheck committed work."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY
from core.models import AuditEvent, SignOff
from reports import amendments, delivery, services
from reports.models import (
    AmendmentCategory,
    AmendmentDraft,
    AmendmentRevision,
    CopyWithdrawal,
    ReportDestination,
    ReportFile,
    ReportVersion,
)
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign, signed_in
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def reviewed(author, case, target, **kwargs):
    saved(author, case, target, **kwargs)
    with signed_in(author):
        seen = review(author, case, target).seen

    def issue():
        return amendment(User.objects.get(pk=author.pk), case, target, seen=seen)

    return issue


def retire():
    AmendmentCategory.objects.update(is_active=False, revision=2)


def test_simultaneous_openings_resume_and_only_one_edit_of_a_revision_wins(signer, drafted):
    first = sign(signer, drafted)
    chosen = opening(signer, drafted, first)

    def open_again():
        return amendments.open_amendment(**(chosen | {"reason": "Second opening."}))

    def save(text):
        return amendments.save_amendment(
            **chosen, expected_revision=1, source_id=first.pk, values=[("site:B", text)]
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            draft = amendments.open_amendment(**chosen)
            pid, competing = submit(pool, open_again)
            wait_for_block(pid, backend_pid(), competing)
        assert competing.result(timeout=WAIT) == draft
        assert draft.revisions.get().reason == chosen["reason"]
        with transaction.atomic():
            accepted = save("Site from the first save")
            pid, competing = submit(pool, save, "Site from the second save")
            wait_for_block(pid, backend_pid(), competing)
        with pytest.raises(ValidationError) as refusal:
            competing.result(timeout=WAIT)
    assert refusal.value.code == "changed"
    assert list(AmendmentRevision.objects.values_list("revision", flat=True)) == [1, 2]
    assert draft.revisions.last() == accepted
    assert AuditEvent.objects.filter(action=amendments.OPENED).count() == 1
    assert AuditEvent.objects.filter(action=amendments.SAVED).count() == 1


@pytest.mark.parametrize("competing", ["same", "colleague", "save", "withdrawal", "retirement"])
def test_a_signature_already_writing_wins_and_keeps_its_exact_review(
    competing, signer, viewer_signer, drafted, accessioner, link, monkeypatch
):
    recipient = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    issue = reviewed(signer, drafted, first)
    other = issue
    if competing == "colleague":
        other = reviewed(viewer_signer, drafted, first, values=[("site:B", "Other example")])
    elif competing == "save":
        change = opening(signer, drafted, first)

        def other():
            return amendments.save_amendment(
                **change, source_id=first.pk, expected_revision=2, values=[("site:B", "Other site")]
            )
    elif competing == "withdrawal":
        request = withdrawal(accessioner, recipient)

        def other():
            return delivery.withdraw_copy(**request)
    elif competing == "retirement":
        other = retire
    rendering, release = Event(), Event()
    render = services.render_pdf

    def held(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    monkeypatch.setattr(services, "render_pdf", held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner, writing = submit(pool, issue)
        try:
            assert rendering.wait(timeout=WAIT)
            pid, waiting = submit(pool, other)
            wait_for_block(pid, owner, waiting)
        finally:
            release.set()
        second = writing.result(timeout=WAIT)
        if competing == "retirement":
            waiting.result(timeout=WAIT)
            assert not AmendmentCategory.objects.get().is_active
        else:
            with pytest.raises(ValidationError) as refusal:
                waiting.result(timeout=WAIT)
            assert refusal.value.code == "changed"
    assert second.number == f"{drafted.number}-R2"
    assert (
        ReportVersion.objects.count() == SignOff.objects.count() == ReportFile.objects.count() == 2
    )
    assert ReportDestination.objects.filter(recipient=recipient).count() == 2
    assert not CopyWithdrawal.objects.exists()
    assert AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).count() == 1
    assert AmendmentDraft.objects.count() == (2 if competing == "colleague" else 1)
    assert not AmendmentDraft.objects.filter(target__replaced_by__isnull=True).exists()


@pytest.mark.parametrize("first_change", ["withdrawal", "retirement", "revision", "identity grant"])
def test_commit_before_signature_invalidates_the_review(
    first_change, viewer_signer, signer, drafted, accessioner, link
):
    recipient = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    values = (
        [("family_name", "Zzchanged")]
        if first_change == "identity grant"
        else [("site:B", "New site")]
    )
    issue = reviewed(viewer_signer, drafted, first, values=values)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if first_change == "withdrawal":
                delivery.withdraw_copy(**withdrawal(accessioner, recipient))
            elif first_change == "retirement":
                retire()
            elif first_change == "revision":
                amendments.save_amendment(
                    **opening(viewer_signer, drafted, first),
                    expected_revision=2,
                    source_id=first.pk,
                    values=[("site:A", "Another correction")],
                )
            else:
                viewer_signer.user_permissions.remove(
                    viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
                )
            pid, waiting = submit(pool, issue)
            wait_for_block(pid, backend_pid(), waiting)
        expected = PermissionDenied if first_change == "identity grant" else ValidationError
        with pytest.raises(expected) as refusal:
            waiting.result(timeout=WAIT)
        if expected is ValidationError:
            assert refusal.value.code == "changed"
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert AmendmentDraft.objects.filter(target__replaced_by__isnull=True).count() == 1
    assert not AuditEvent.objects.filter(action=services.AMENDMENT_ACTION).exists()
    if first_change == "withdrawal":
        fresh = review(viewer_signer, drafted, first)
        assert not fresh.destinations
        second = amendment(viewer_signer, drafted, first, seen=fresh.seen)
        assert not ReportDestination.objects.filter(version_id=second.pk).exists()
