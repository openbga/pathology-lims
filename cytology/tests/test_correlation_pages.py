"""Correlation pages through ordinary staff and report entry points."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.tests.conftest import PASSWORD
from cases.tests.test_patient_merges import merge
from catalog.models import Priority
from clients.services import set_portal_access
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from cytology.models import CorrelationReview
from cytology.tests.correlation_helpers import correlation_cases as correlation_cases
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he
from jobs.models import Notice
from reports.amendment_forms import selected_category
from reports.models import AmendmentDraft, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, category_for_test, saved
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import grant_sign_out
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import supervise

pytestmark = pytest.mark.django_db
CAUSE = "Synthetic comparison documented in private."
REASON = "Correct the example association decision."
PUBLIC_REASON = "Correct the issued example report."


def queue(name="open", **filters):
    return reverse("cytology:correlation", query={"queue": name, **filters})


def trigger_page(version):
    return reverse("cytology:correlation-trigger", args=[version.pk])


def pair_page(first, second):
    return reverse("cytology:correlation-review", args=[first.pk, second.pk])


def action(first, second):
    return reverse("cytology:correlation-action", args=[first.pk, second.pk])


def version_page(version):
    return reverse("reports:version", args=[version.number])


def input_from(response):
    return {
        field.html_name: field.value() or ""
        for field in response.context["form"]
        if field.widget_type != "checkbox"
    }


def reads(response):
    return list(
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).values_list(
            "kind", "object_type", "object_id", "patient_at_read_id"
        )
    )


def main_content(response):
    """Exclude the embedded Help reference, which describes every possible state."""
    return response.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]


def read_of(target, patient, kind=AccessKind.RECORD):
    return kind, target._meta.label_lower, str(target.pk), patient.pk


def test_open_all_filters_and_empty_histology(client, signer, patient, correlation_cases):
    prior = correlation_cases.negative()
    urgent = Priority.objects.create(code="SOON", name="Earlier priority", position=0)
    flagged = correlation_cases.flagged(priority=urgent)
    waiting = flagged.report.case

    client.force_login(signer)
    assert client.get(reverse("cytology:correlation")).context["queue"] == "open"
    first = client.get(queue())
    assert [row["peer_id"] for row in first.context["page_obj"]] == [prior.pk]
    assert reads(first) == []
    assert "no-store" in first["Cache-Control"]
    assert pair_page(flagged, prior).encode() in first.content
    for private in (patient.number, patient.family_name, "Example selection one"):
        assert private.encode() not in first.content

    all_cases = client.get(queue("all"))
    assert [row["trigger_id"] for row in all_cases.context["page_obj"]] == [flagged.pk]
    assert trigger_page(flagged).encode() in all_cases.content
    detail = client.get(trigger_page(flagged))
    assert b"No local histology available" in detail.content
    assert b"No earlier comparisons recorded" in detail.content
    assert pair_page(flagged, prior).encode() in detail.content
    assert set(reads(detail)) == {read_of(waiting, patient), read_of(flagged, patient)}

    later = correlation_cases.surgery()
    assert client.get(queue(ahead="yes")).context["page_obj"].paginator.count == 2
    assert client.get(queue(priority=urgent.pk)).context["page_obj"].paginator.count == 2
    search = client.get(queue(q=later.report.case.number.lower()))
    assert [row["peer_id"] for row in search.context["page_obj"]] == [later.pk]
    assert b"Synthetic description." not in search.content
    invalid = client.get(queue(ahead="other"))
    assert b"These filters cannot be applied" in invalid.content
    assert invalid.context["page_obj"].paginator.count == 0
    assert client.get(f"{queue()}&queue=all").status_code == 400


def test_all_includes_trigger_without_comparison_cases(client, correlation_cases, signer):
    flagged = correlation_cases.flagged()
    client.force_login(signer)
    assert b"No open reviews" in client.get(queue()).content
    all_cases = client.get(queue("all"))
    assert trigger_page(flagged).encode() in all_cases.content
    detail = client.get(trigger_page(flagged))
    assert b"No local histology available" in detail.content
    assert b"No prior cases available for five-year review" in detail.content


def test_earlier_findings_for_the_same_case_have_distinct_versions_and_link_names(
    client, correlation_cases, signer
):
    from .test_correlation_queues import agree

    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    agree(signer, flagged, surgery)
    changed = amendment(
        signer, surgery.report.case, surgery, values=[("comment:A", "Changed example.")]
    )
    agree(signer, flagged, changed)

    def change_finding(version, choice):
        return amendment(
            signer,
            flagged.report.case,
            version,
            values=[("gynecology:interpretation", str(choice.pk))],
        )

    retired = change_finding(flagged, correlation_cases.negative_choice)
    later = change_finding(retired, correlation_cases.flagged_choice)
    agree(signer, later, changed)
    change_finding(later, correlation_cases.negative_choice)
    client.force_login(signer)
    all_cases = client.get(queue("all"))
    assert reads(all_cases) == []
    earlier = client.get(trigger_page(flagged))
    for response, case, versions in (
        (all_cases, flagged.report.case, (flagged, later)),
        (earlier, surgery.report.case, (surgery, changed)),
    ):
        page = main_content(response)
        assert b">Finding version</th>" in page
        for version in versions:
            assert f'aria-label="{case.number}, finding version {version.number}"'.encode() in page
            assert f">{version.number}</td>".encode() in page
        assert b"Private synthetic comparison note." not in page


def test_grants_scope_and_refusals_leave_no_read(
    client, correlation_cases, signer, make_user, clinic, clinic_site, accessioner, other_patient
):
    flagged = correlation_cases.flagged(site=clinic_site)
    surgery = correlation_cases.surgery()
    unrelated = correlation_cases.surgery(patient=other_patient)
    main = pair_page(flagged, surgery)
    menu_link = f'href="{reverse("cytology:correlation")}"'.encode()
    denied_pair = pair_page(flagged, unrelated)
    mutation = action(flagged, surgery)

    client.force_login(signer)
    page = client.get(main)
    assert page.status_code == 200 and menu_link in page.content
    old = input_from(client.get(mutation))
    assert client.get(denied_pair).status_code == 404
    response = client.post(action(flagged, unrelated), old | {"outcome": "agreement"})
    assert response.status_code == 404 and reads(response) == []

    portal = make_user("correlation-portal", client=clinic)
    set_portal_access(
        actor=accessioner, user_id=portal.pk, expected_client_id=clinic.pk, sites=[clinic_site]
    )
    supervise(portal)
    without_role = supervise(make_user("correlation-roleless", is_staff=True, is_superuser=True))
    ordinary_admin = make_user("correlation-admin", "admin")
    grant = signer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=signer, permission=grant, ends_at=timezone.now() - timedelta(hours=1)
    )
    for account in (portal, without_role, ordinary_admin, signer):
        client.force_login(account)
        for url in (queue(), queue("all"), trigger_page(flagged), main, mutation):
            refused = client.get(url)
            assert refused.status_code == 403 and reads(refused) == [], (account.username, url)
        refused = client.post(mutation, old | {"outcome": "agreement"})
        assert refused.status_code == 403 and reads(refused) == []
    assert menu_link not in client.get(reverse("dashboard")).content
    assert not CorrelationReview.objects.exists()


@pytest.mark.confirmation
def test_each_case_and_exact_signed_version_is_attributed_after_merge(
    client, correlation_cases, signer, patient, other_patient, supervisor
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery(patient=other_patient)
    client.force_login(signer)
    url = pair_page(flagged, surgery)
    assert client.get(url).status_code == 404
    merge(supervisor, patient, other_patient)

    first_case, second_case = flagged.report.case, surgery.report.case
    page = client.get(url)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    expected = {
        read_of(first_case, patient),
        read_of(second_case, other_patient),
        read_of(flagged, patient),
        read_of(surgery, other_patient),
    }
    assert set(reads(page)) == expected
    assert len(reads(page)) == len(expected)
    assert reads(client.head(url)) == []
    assert version_page(surgery).encode() not in page.content
    for record in (patient, other_patient):
        for value in (record.number, record.family_name, record.given_names):
            assert value.encode() not in page.content

    signer.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    protected = client.get(url)
    assert version_page(surgery).encode() in protected.content
    assert b"Synthetic description." not in protected.content
    assert set(reads(protected)) == expected
    gated = client.get(version_page(surgery))
    assert reverse("account-confirm-reveal").encode() in gated.content
    assert b"Synthetic description." not in gated.content
    assert reads(gated) == [read_of(surgery, other_patient)]
    confirmed = client.post(
        reverse("account-confirm-reveal"),
        {"confirm_password": PASSWORD, "next": version_page(surgery)},
        follow=True,
    )
    assert b"Synthetic description." in confirmed.content
    assert set(reads(confirmed)) == {
        read_of(surgery, other_patient),
        read_of(surgery, other_patient, AccessKind.REVEALED),
    }


def test_invalid_decisions_keep_only_current_input_and_corrections_append(
    client, correlation_cases, signer, patient
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    url = action(flagged, surgery)
    pair = pair_page(flagged, surgery)
    client.force_login(signer)
    opened = client.get(url, HTTP_X_VR_FORM="1")
    assert b"data-vr-form-page" in opened.content
    assert b"data-vr-kept-fields" not in opened.content
    assert "no-store" in opened["Cache-Control"]
    exact = input_from(opened)
    assert exact["outcome"] == exact["affects_care"] == ""
    invalid = client.post(url, exact | {"outcome": "minor", "cause": CAUSE})
    assert invalid.status_code == 200
    assert invalid.context["form"].errors["affects_care"] == ["Choose Yes or No."]
    assert CAUSE.encode() in invalid.content
    assert b'aria-invalid="true"' in invalid.content
    assert not CorrelationReview.objects.exists()
    incomplete = client.post(
        url,
        {
            key: value
            for key, value in (exact | {"outcome": "agreement", "cause": CAUSE}).items()
            if key != "affects_care"
        },
    )
    duplicate = client.post(url, exact | {"outcome": ["agreement", "minor"], "cause": CAUSE})
    for stale in (incomplete, duplicate):
        assert stale.status_code == 409 and reads(stale) == []
        assert b"Return to review" in stale.content
        assert CAUSE.encode() not in stale.content
    assert not CorrelationReview.objects.exists()

    recorded = client.post(url, exact | {"outcome": "agreement", "cause": CAUSE})
    assert recorded.url == pair
    original = CorrelationReview.objects.get()
    assert original.affects_care is None
    assert reads(recorded) == []
    assert b"Review recorded" in client.get(pair).content
    assert b"No open reviews" in client.get(queue()).content
    for name in ("all", "open"):
        assert CAUSE.encode() not in client.get(queue(name)).content

    stale = client.post(url, exact | {"outcome": "major", "cause": "Superseded input."})
    assert stale.status_code == 409
    assert b"Superseded input." not in stale.content
    assert b"Return to review" in stale.content
    assert CorrelationReview.objects.count() == 1

    correction = input_from(client.get(url))
    refused = client.post(url, correction | {"outcome": "unrelated", "cause": "Example reason."})
    assert refused.context["form"].errors["reason"]
    assert b"Example reason." in refused.content
    refused = client.post(url, correction | {"outcome": "unrelated", "reason": REASON})
    assert refused.context["form"].errors["cause"]
    assert REASON.encode() in refused.content
    assert (
        client.post(
            url, correction | {"outcome": "unrelated", "cause": "Example reason.", "reason": REASON}
        ).url
        == pair
    )
    first, last = CorrelationReview.objects.order_by("number")
    assert first == original
    assert last.previous_id == first.pk and last.reason == REASON and last.affects_care is None
    history = client.get(pair)
    for value in ("Review 1 · Agreement", "Review 2 · Not associated", CAUSE, REASON):
        assert value.encode() in history.content
    expected_history = {
        read_of(version.report.case, patient, AccessKind.HISTORY) for version in (flagged, surgery)
    }
    assert {read for read in reads(history) if read[0] == AccessKind.HISTORY} == expected_history


def test_new_issue_invalidates_the_same_pair_evidence(client, correlation_cases, signer, patient):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    client.force_login(signer)
    url = action(flagged, surgery)
    posted = input_from(client.get(url))
    added = addendum(signer, surgery.report.case, surgery)
    later = ReportVersion.objects.get(pk=added.pk)
    stale = client.post(url, posted | {"outcome": "agreement", "cause": CAUSE})
    assert stale.status_code == 409
    assert CAUSE.encode() not in stale.content
    assert read_of(later, patient) not in reads(stale)
    assert not CorrelationReview.objects.exists()
    current = client.get(pair_page(flagged, surgery))
    assert later.number.encode() in current.content
    assert read_of(later, patient) in reads(current)


@pytest.mark.parametrize("change", ["histology", "opening"])
def test_unavailable_first_review_returns_to_open_without_showing_either_case(
    client, correlation_cases, signer, change
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    client.force_login(signer)
    url = action(flagged, surgery)
    posted = input_from(client.get(url)) | {"outcome": "agreement", "cause": CAUSE}
    if change == "histology":
        replacement = amendment(
            signer, surgery.report.case, surgery, values=[("comment:A", "Updated example.")]
        )
    else:
        replacement = amendment(
            signer,
            flagged.report.case,
            flagged,
            values=[("gynecology:interpretation", str(correlation_cases.negative_choice.pk))],
        )

    full = client.post(url, posted)
    missing = client.get(url), client.get(pair_page(flagged, surgery))
    dialog = client.post(url, posted, HTTP_X_VR_FORM="1")
    for response in (full, dialog, *missing):
        assert response.status_code == 404 and reads(response) == []
        assert "no-store" in response["Cache-Control"]
        for text in (CAUSE, posted["evidence"], flagged.number, surgery.number, replacement.number):
            assert text.encode() not in response.content
    assert f'href="{queue()}">Return to open reviews'.encode() in full.content
    assert dialog["HX-Redirect"] == queue()
    current = client.get(queue())
    assert b"This review is unavailable." in current.content
    if change == "histology":
        assert pair_page(flagged, replacement).encode() in current.content
    else:
        assert b"No open reviews" in current.content
    assert not CorrelationReview.objects.exists()


def test_no_active_category_explains_setup_without_blocking_other_decisions(
    client, correlation_cases, signer
):
    prior = correlation_cases.negative()
    flagged = correlation_cases.flagged()
    client.force_login(signer)
    url = action(flagged, prior)
    page = client.get(url)
    assert b"No active categories" in main_content(page)
    assert b"Ask a supervisor to set up an amendment category" in main_content(page)
    assert "category" not in page.context["form"].fields
    values = input_from(page) | {"outcome": "minor", "cause": CAUSE}
    refused = client.post(url, values | {"affects_care": "yes"})
    assert "Ask a supervisor" in refused.context["form"].errors["affects_care"][0]
    assert CAUSE.encode() in main_content(refused)
    assert not CorrelationReview.objects.exists() and not AmendmentDraft.objects.exists()
    recorded = client.post(url, values | {"affects_care": "no"})
    assert recorded.url == pair_page(flagged, prior)
    assert CorrelationReview.objects.get().affects_care is False


def test_restricted_prior_draft_survives_lost_and_restored_access(
    client, correlation_cases, signer, patient
):
    prior = correlation_cases.negative()
    flagged = correlation_cases.flagged()
    grant = Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    signer.user_permissions.add(grant)
    private = "Zzsyntheticcorrection"
    existing = saved(signer, prior.report.case, prior, values=[("family_name", private)])
    client.force_login(signer)
    url = action(flagged, prior)
    pair = pair_page(flagged, prior)
    editor = reverse("reports:amend", args=[prior.number])
    before = client.get(url)
    assert "reuse_draft" in before.context["form"].fields
    assert read_of(existing.draft, patient) in reads(before)
    impact = {"outcome": "minor", "affects_care": "yes", "cause": CAUSE}
    resume = impact | {"reuse_draft": "on"}

    signer.user_permissions.remove(grant)
    stale = client.post(url, input_from(before) | resume)
    assert stale.status_code == 409 and reads(stale) == []
    assert CAUSE.encode() not in stale.content and private.encode() not in stale.content
    blocked = client.get(url)
    assert b"Amendment unavailable" in main_content(blocked)
    assert private.encode() not in blocked.content and editor.encode() not in blocked.content
    assert read_of(existing.draft, patient) not in reads(blocked)
    assert not {"target_id", "reuse_draft", "category", "amendment_reason"}.intersection(
        blocked.context["form"].fields
    )
    posted = input_from(blocked)
    assert posted["evidence"] != input_from(before)["evidence"]
    refused = client.post(url, posted | impact)
    assert "Ask a reviewer" in refused.context["form"].errors["affects_care"][0]
    assert client.post(url, posted | resume).status_code == 409
    assert not CorrelationReview.objects.exists() and AmendmentDraft.objects.count() == 1
    assert client.post(url, posted | {"outcome": "agreement"}).url == pair

    signer.user_permissions.add(grant)
    restored = client.get(url)
    assert private.encode() not in restored.content
    sent = client.post(url, input_from(restored) | resume | {"reason": REASON})
    assert sent.url == editor
    correction = CorrelationReview.objects.get(number=2)
    assert correction.reuse_draft and correction.amendment_revision_id == existing.pk
    assert existing.draft.revisions.count() == 2 and AmendmentDraft.objects.count() == 1
    assert private.encode() in client.get(editor).content

    signer.user_permissions.remove(grant)
    unavailable = client.get(pair)
    assert b"Draft recorded" in main_content(unavailable)
    assert b"Amendment unavailable" in main_content(unavailable)
    assert (
        editor.encode() not in unavailable.content and private.encode() not in unavailable.content
    )
    assert read_of(existing.draft, patient) not in reads(unavailable)
    signer.user_permissions.add(grant)
    available = client.get(pair)
    assert editor.encode() in available.content
    assert read_of(existing.draft, patient) in reads(available)


def test_restricted_draft_does_not_block_a_different_affected_report(
    client, correlation_cases, signer
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    grant = Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    signer.user_permissions.add(grant)
    existing = saved(
        signer, surgery.report.case, surgery, values=[("family_name", "Zzprivateexample")]
    )
    signer.user_permissions.remove(grant)
    client.force_login(signer)
    url = action(flagged, surgery)
    page = client.get(url)
    form = page.context["form"]
    assert list(form.fields["target_id"].choices) == [
        ("", "Choose the affected report"),
        (flagged.pk, flagged.number),
    ]
    assert "reuse_draft" not in form.fields
    category = category_for_test()
    values = input_from(page) | {
        "outcome": "major",
        "affects_care": "yes",
        "cause": CAUSE,
        "category": selected_category(category.pk, category.revision),
        "amendment_reason": PUBLIC_REASON,
    }
    invalid = client.post(url, values | {"target_id": surgery.pk})
    assert invalid.context["form"].errors["target_id"]
    assert not CorrelationReview.objects.exists() and AmendmentDraft.objects.count() == 1
    saved_review = client.post(url, values | {"target_id": flagged.pk})
    assert saved_review.url == reverse("reports:amend", args=[flagged.number])
    assert CorrelationReview.objects.get().draft.target_id == flagged.pk
    assert existing.draft.revisions.count() == 2 and AmendmentDraft.objects.count() == 2


def test_prior_review_hands_off_only_to_its_own_amendment_draft(
    client, correlation_cases, signer, supervisor, patient
):
    prior = correlation_cases.negative()
    flagged = correlation_cases.flagged()
    url = action(flagged, prior)
    pair = pair_page(flagged, prior)
    signoff = {
        "outcome": "major",
        "cause": CAUSE,
        "affects_care": "yes",
    }
    supervise(supervisor)
    client.force_login(supervisor)
    form = client.get(url)
    assert b"A pathologist with Can supervise cytology and Can sign out cases" in form.content
    assert "category" not in form.context["form"].fields
    refused = client.post(url, input_from(form) | signoff)
    assert refused.context["form"].errors["affects_care"]
    assert not CorrelationReview.objects.exists() and not AmendmentDraft.objects.exists()

    client.force_login(signer)
    form = client.get(url)
    assert "target_id" not in form.context["form"].fields
    assert "unrelated" not in dict(form.context["form"].fields["outcome"].choices)
    category = category_for_test()
    current = input_from(client.get(url))
    selected = selected_category(category.pk, category.revision)
    refusal = client.post(url, current | signoff | {"target_id": flagged.pk})
    assert refusal.status_code == 409
    assert not CorrelationReview.objects.exists() and not AmendmentDraft.objects.exists()

    before = Notice.objects.count()
    sent = client.post(
        url,
        current | signoff | {"category": selected, "amendment_reason": PUBLIC_REASON},
    )
    assert sent.url == reverse("reports:amend", args=[prior.number])
    made = CorrelationReview.objects.get()
    assert made.draft.target_id == prior.pk and made.draft.opened_by == signer
    assert made.amendment_revision.reason == PUBLIC_REASON
    assert made.cause == CAUSE and made.affects_care is True
    assert set(reads(sent)) == {
        read_of(prior.report.case, patient),
        read_of(prior, patient),
        read_of(made.draft, patient),
    }
    assert Notice.objects.count() == before
    assert ReportVersion.objects.count() == 2
    review = client.get(pair)
    assert b"Draft recorded" in review.content
    assert b"notify the physician" in review.content
    assert sent.url.encode() in review.content
    assert read_of(made.draft, patient) in reads(review)
    editor = client.get(sent.url)
    assert PUBLIC_REASON.encode() in editor.content
    assert CAUSE.encode() not in editor.content
    issued = amendment(signer, prior.report.case, prior, reason=PUBLIC_REASON)
    reviewed = client.get(pair)
    assert b"Amended report issued" in main_content(reviewed)
    assert reviewed.context["reading"].head.issued.pk == issued.pk
    assert issued.number.encode() in reviewed.content
    assert sent.url.encode() not in reviewed.content
    assert not any(read[1] == "reports.amendmentdraft" for read in reads(reviewed))


def test_histology_requires_an_affected_report_and_confirmation_to_resume(
    client, correlation_cases, signer, make_user
):
    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    existing = saved(signer, surgery.report.case, surgery)
    url = action(flagged, surgery)
    client.force_login(signer)
    values = input_from(client.get(url)) | {
        "outcome": "minor",
        "affects_care": "yes",
        "cause": CAUSE,
    }
    target_required = client.post(url, values)
    assert target_required.context["form"].errors["target_id"]
    reuse = values | {"target_id": surgery.pk}
    confirm_required = client.post(url, reuse)
    assert confirm_required.context["form"].errors["reuse_draft"]
    assert not CorrelationReview.objects.exists()
    result = client.post(url, reuse | {"reuse_draft": "on"})
    assert result.url == reverse("reports:amend", args=[surgery.number])
    made = CorrelationReview.objects.get()
    assert made.reuse_draft and made.draft_id == existing.draft_id
    assert made.amendment_revision_id == existing.pk
    assert made.draft.revisions.count() == 2 and AmendmentDraft.objects.count() == 1

    colleague = grant_sign_out(make_user("correlation-amendment-colleague", "pathologist"))
    replacement = amendment(colleague, surgery.report.case, surgery)
    comparison = client.get(pair_page(flagged, surgery))
    assert b"Report replaced separately" in main_content(comparison)
    assert replacement.number.encode() in comparison.content
    assert b"Amended report issued" not in main_content(comparison)
    assert comparison.context["reading"].head.issued is None
    assert comparison.context["reading"].head.replacement.pk == replacement.pk
    assert result.url.encode() not in comparison.content


def test_retired_finding_keeps_its_history_read_only(
    client, correlation_cases, signer, monkeypatch
):
    from unittest.mock import Mock

    from cytology import correlation_selectors

    flagged = correlation_cases.flagged()
    surgery = correlation_cases.surgery()
    url = action(flagged, surgery)
    client.force_login(signer)
    assert client.post(
        url, input_from(client.get(url)) | {"outcome": "agreement", "cause": CAUSE}
    ).url == pair_page(flagged, surgery)
    lookup = Mock(wraps=correlation_selectors.linked_patient_ids)
    monkeypatch.setattr(correlation_selectors, "linked_patient_ids", lookup)
    correction = input_from(client.get(url)) | {
        "outcome": "unrelated",
        "cause": CAUSE,
        "reason": REASON,
    }
    lookup.assert_called_once_with(signer, flagged.report.case.patient_id)
    amendment(
        signer,
        flagged.report.case,
        flagged,
        values=[("gynecology:interpretation", str(correlation_cases.negative_choice.pk))],
    )
    lookup.reset_mock()
    all_cases = client.get(queue("all"))
    assert trigger_page(flagged).encode() in all_cases.content
    assert b"Earlier finding" in all_cases.content
    trigger = client.get(trigger_page(flagged))
    assert b"Earlier comparisons" in trigger.content
    pair = client.get(pair_page(flagged, surgery))
    assert CAUSE.encode() in pair.content
    assert b"Earlier comparison" in pair.content
    assert url.encode() not in pair.content
    assert client.get(url).context["form"] is None
    assert client.post(url, correction).status_code == 409
    lookup.assert_not_called()
