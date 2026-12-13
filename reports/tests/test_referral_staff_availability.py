"""Local send-out labels, amendment entry and queue eligibility use the same facts."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY
from core.models import AuditEvent, RevealConfirmationRule
from referrals import dispatch, sources
from referrals.tests.test_dispatch import correction
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import NUMBER, SECOND, action, intake
from reports import amendments, referrals, views
from reports.dashboard import MY_AMENDMENTS
from reports.models import AmendmentDraft, AmendmentRevision
from reports.selectors import RECORDED_SIGNED_AT
from reports.tests import test_amendment_staff as amend_page
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.test_addendum_staff import report
from reports.tests.test_amendment_queues import assert_no_documents, figure
from reports.tests.test_amendment_release import opening
from reports.tests.test_marker_amendment_size import submitted
from reports.tests.test_referral_release import REVISED, correct, issue, save
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent
from reports.tests.test_referral_staff import assert_history_read, history

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
BLOCKED = "Reviewing this send-out requires Can view patient information."
WITHDRAWN = "Synthetic original was withdrawn from use."
ACTIVE_LABEL = "Added findings still apply"
WITHDRAWAL_LABEL = "Withdrawal explanation"


def expire(user):
    return CapabilityEnd.objects.create(
        user=user,
        permission=user.user_permissions.get(codename=PATIENT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )


def staff_rows(client, url):
    sections = amend_page.descendants(amend_page.main(client.get(url)), "section")
    report_panel = next(
        section
        for section in sections
        if any(
            dict(heading.attributes).get("id") == "report-versions-heading"
            for heading in amend_page.descendants(section, "h2")
        )
    )
    return {
        amend_page.content(header).strip(): str(row)
        for row in amend_page.descendants(report_panel, "tr")
        for header in amend_page.descendants(row, "th")
        if dict(header.attributes).get("scope") == "row"
    }


def test_case_tables_use_the_signed_withdrawal_and_restore_its_active_status(
    client, linked, sent, viewer_signer, supervisor, signer, billing
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    sources.withdraw(**action(supervisor, sent))
    withdrawn = correct(viewer_signer, case, addition, summary=WITHDRAWN)
    urls = [reverse(route, args=[case.pk]) for route in ("cases:detail", "signout:case")]
    ordinary = addendum(signer, case, first)

    def rows_for(user):
        client.force_login(user)
        return [staff_rows(client, url) for url in urls]

    for user in (billing, viewer_signer):
        for rows in rows_for(user):
            assert WITHDRAWAL_LABEL in rows[withdrawn.number]
            assert ACTIVE_LABEL not in rows[withdrawn.number]
            assert "Replaced" in rows[addition.number]
            assert ACTIVE_LABEL in rows[ordinary.number]
            assert WITHDRAWN not in "".join(rows.values())

    carried = amendment(signer, case, withdrawn, values=[("site:A", "Other detail")])
    shared = amendment(signer, case, first, values=[("site:A", "Shared detail")])
    for user in (billing, viewer_signer):
        for rows in rows_for(user):
            assert "Replaced" in rows[withdrawn.number]
            assert WITHDRAWAL_LABEL not in rows[withdrawn.number]
            assert WITHDRAWAL_LABEL in rows[carried.number]
            assert "Earlier shared findings" in rows[carried.number]
            assert ACTIVE_LABEL not in rows[carried.number]
            assert ACTIVE_LABEL in rows[ordinary.number]
            assert WITHDRAWAL_LABEL not in rows[shared.number]
            assert NUMBER.strip() not in "".join(rows.values())

    sources.upload(**intake(supervisor, sent, SECOND, report_number="Restored example"))
    for rows in rows_for(viewer_signer):
        assert (
            WITHDRAWAL_LABEL in rows[carried.number]
        )  # A live restoration does not change the issue.
    restored = correct(viewer_signer, case, carried, summary=REVISED)
    for user in (billing, viewer_signer):
        for rows in rows_for(user):
            assert "Replaced" in rows[carried.number]
            assert WITHDRAWAL_LABEL not in rows[carried.number]
            assert ACTIVE_LABEL in rows[restored.number]


@pytest.mark.parametrize("change", ["replacement", "withdrawal", "test"])
def test_required_review_without_grant_has_read_only_entry_and_no_draft(
    client, linked, sent, viewer_signer, supervisor, signer, change
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    client.force_login(signer)
    url = amend_page.address(addition)
    assert f'href="{url}"' in str(amend_page.main(client.get(report(addition.number))))
    assert client.get(url).context["form"]
    if change == "replacement":
        sources.upload(**intake(supervisor, sent, SECOND))
    elif change == "withdrawal":
        sources.withdraw(**action(supervisor, sent))
    else:
        dispatch.correct(**correction(supervisor, sent, test="Updated example test"))

    assert f'href="{url}"' not in str(amend_page.main(client.get(report(addition.number))))
    direct = client.get(url)
    assert direct.status_code == 200 and BLOCKED.encode() in direct.content
    assert direct.context["form"] is None and direct.context["editor"] is None
    assert 'name="step" value="open"' not in str(amend_page.main(direct))
    denied = client.post(url, amend_page.opening(reason="Unusable correction"))
    assert denied.status_code == 403 and BLOCKED.encode() in denied.content
    assert b"Unusable correction" not in denied.content
    with pytest.raises(PermissionDenied):
        amendments.open_amendment(**opening(signer, case, addition))
    assert not AmendmentDraft.objects.exists()
    assert not AuditEvent.objects.filter(action=amendments.OPENED).exists()

    client.force_login(viewer_signer)
    assert f'href="{url}"' in str(amend_page.main(client.get(report(addition.number))))
    assert client.post(url, amend_page.opening()).status_code == 302


@pytest.mark.parametrize("transition", ["grant expires", "new original"])
def test_under_lock_opening_refuses_a_change_after_the_page_snapshot(
    client, linked, sent, viewer_signer, supervisor, signer, transition, monkeypatch
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    url = amend_page.address(addition)
    if transition == "grant expires":
        sources.upload(**intake(supervisor, sent, SECOND))
        client.force_login(viewer_signer)
    else:
        client.force_login(signer)
    assert client.get(url).context["form"]
    service = amendments.open_amendment

    def changing(**values):
        if transition == "grant expires":
            expire(viewer_signer)
        else:
            sources.upload(**intake(supervisor, sent, SECOND))
        return service(**values)

    monkeypatch.setattr(amendments, "open_amendment", changing)
    denied = client.post(url, amend_page.opening())
    assert denied.status_code == 403 and BLOCKED.encode() in denied.content
    assert not AmendmentDraft.objects.exists()
    assert not AuditEvent.objects.filter(action=amendments.OPENED).exists()


@pytest.mark.parametrize("protected_draft", [False, True])
def test_queues_and_editing_follow_current_source_and_grant(
    client, linked, sent, viewer_signer, supervisor, protected_draft
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    ordinary = saved(viewer_signer, case, first)
    if protected_draft:
        send_out = save(viewer_signer, case, addition)
        assert send_out.referral_source_id and not send_out.has_identity
    else:
        send_out = saved(viewer_signer, case, addition, values=[("site:A", "Ordinary draft site")])
        assert not send_out.referral_source_id and not send_out.has_identity

    client.force_login(viewer_signer)
    url = amend_page.address(addition)
    form = client.get(url).context["form"]
    old = submitted(form, **{"site:A": "Unsaved replacement"})

    def check(*expected):
        with CaptureQueriesContext(connection) as captured:
            pending = figure(client, MY_AMENDMENTS)
            response = client.get(pending["url"])
        assert_no_documents(captured)
        assert not any(
            forbidden in row["sql"]
            for row in captured
            for forbidden in ('"report_number"', '"attachments_attachmentblob"')
        )
        page = response.context["page_obj"]
        assert pending["count"] == page.paginator.count == len(expected)
        assert {line["number"] for line in page} == {target.number for target in expected}
        assert pending["oldest_at"] == ordinary.draft.opened_at
        assert REVISED.encode() not in response.content

    check(first, addition)
    ended = expire(viewer_signer)
    if protected_draft:
        check(first)
        assert client.get(url).status_code == 403
    else:
        check(first, addition)
        assert client.get(url).status_code == 200
        # A carrier-only correction never changes the test used for review.
        dispatch.correct(**correction(supervisor, sent, carrier="Other carrier"))
        check(first, addition)

    sources.upload(**intake(supervisor, sent, SECOND))
    check(first)
    denied = client.post(url, old)
    assert denied.status_code == 403 and BLOCKED.encode() in denied.content
    assert b"Unsaved replacement" not in denied.content
    assert AmendmentRevision.objects.filter(draft=send_out.draft).count() == 2
    ended.delete()
    check(first, addition)
    restored = client.get(url)
    assert restored.context["editor"].values == send_out.amendment_values
    assert restored.context["editor"].referral_required


def test_saved_send_out_choice_hides_only_its_openers_action_without_patient_grant(
    client, linked, viewer_signer, signer
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    ordinary = addendum(signer, case, first)
    draft = save(viewer_signer, case, addition)
    assert draft.referral_source_id == source.pk and not draft.has_identity
    assert not referrals.version_link(viewer_signer, case.pk, addition.pk).review_required
    url = amend_page.address(addition)
    ordinary_url = amend_page.address(ordinary)

    def has_action(version, action_url):
        response = client.get(report(version.number))
        return f'href="{action_url}"' in str(amend_page.main(response))

    client.force_login(viewer_signer)
    assert has_action(addition, url)
    assert client.get(url).context["editor"].values == draft.amendment_values
    ended = expire(viewer_signer)
    with CaptureQueriesContext(connection) as queries:
        assert not has_action(addition, url)
    assert not any('"amendment_values"' in query["sql"] for query in queries)
    assert client.get(url).status_code == 403
    assert has_action(ordinary, ordinary_url)
    assert client.get(ordinary_url).status_code == 200

    client.force_login(signer)
    assert has_action(addition, url)
    assert client.post(url, amend_page.opening()).status_code == 302
    assert client.get(url).context["editor"].values == {}

    ended.delete()
    client.force_login(viewer_signer)
    assert has_action(addition, url)
    assert client.get(url).context["editor"].values == draft.amendment_values


@pytest.mark.confirmation
@pytest.mark.parametrize("changed_source", [False, True], ids=["same-original", "new-original"])
def test_version_amendment_actions_follow_the_held_patient_grant(
    client, linked, sent, viewer_signer, supervisor, changed_source, monkeypatch
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    save(viewer_signer, case, addition)
    if changed_source:
        sources.upload(**intake(supervisor, sent, SECOND))
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(viewer_signer)
    version_url = report(addition.number)
    amend_link = f'href="{amend_page.address(addition)}"'

    pending = client.get(version_url)
    assert pending.context["confirm_url"] and pending.context["doc"] is None
    assert str(amend_page.main(pending)).count(amend_link) == (2 if changed_source else 1)

    holding = views.holding

    def end_grant_then_hold(user):
        expire(user)
        return holding(user)

    monkeypatch.setattr(views, "holding", end_grant_then_hold)
    with CaptureQueriesContext(connection) as captured:
        response = client.get(version_url)

    assert response.status_code == 200 and not response.context["reader"]
    assert response.context["confirm_url"] is None and response.context["doc"] is None
    body = str(amend_page.main(response))
    assert amend_link not in body
    assert ("Send-out review required" in body) is changed_source
    assert f'href="{history(sent)}#original-{source.pk}"' in body
    assert_history_read(response, viewer_signer, case)
    assert not any(
        field in row["sql"].replace(RECORDED_SIGNED_AT.sql, "")
        for row in captured
        for field in ('"amendment_values"', '"content"', '"pdf"')
    )
