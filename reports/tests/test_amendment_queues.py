"""Whose work is waiting, which signed amendment it belongs to and what clears it."""

import re

import pytest
from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY
from catalog.models import Priority
from histology.tests.helpers import accession_case
from jobs import outbox
from jobs.tests.conftest import locmem as locmem
from reports import amendments, contacts, delivery
from reports.dashboard import CLIENT_NOTICE, MY_AMENDMENTS
from reports.models import AmendmentContact, ReportDestination
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import PASSWORD, grant_sign_out, sign
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_amendment_contacts import recording, voiding
from reports.tests.test_amendment_release import opening
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link
from reports.tests.test_delivery import recording as delivery_details
from reports.tests.test_delivery_pages import assert_private, html, noted, url
from reports.tests.test_delivery_queue import listed
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from signout.tests.conftest import gross_all

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def figure(client, definition):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    return next(item for item in response.context["figures"] if item["key"] == definition.key)


def test_access_to_each_queue_requires_its_own_authority(
    client, accessioner, signer, pathologist, supervisor, make_user, clinic, billing
):
    drafts = url("amendment_worklist")
    issued = url("amended_reports")
    worklist = reverse("signout:worklist")
    for route in (drafts, issued):
        assert client.get(route).status_code == 302
    admin = grant_sign_out(make_user("power", "admin", is_superuser=True))
    portal = make_user("portal", "supervisor", client=clinic)
    for user in (portal, billing, accessioner, admin, supervisor, pathologist, signer):
        client.force_login(user)
        for route, allowed, empty in (
            (drafts, user == signer, "No amendments awaiting your signature"),
            (issued, user in (supervisor, admin, accessioner), "No amended reports"),
        ):
            response = client.get(route)
            assert response.status_code == (200 if allowed else 403)
            assert not noted(response).exists()
            if allowed:
                assert_private(response)
                assert empty in html(response)
                assert client.post(route).status_code == 405
        if user in (admin, supervisor, pathologist, signer):
            assert (drafts in html(client.get(worklist))) == (user == signer)
        if user in (admin, pathologist, signer):
            response = client.get(reverse("dashboard"), {"role": "pathologist"})
            # The general help names every figure. Check the actual link and queue definition.
            shown = user == signer
            assert (f'data-figure="{MY_AMENDMENTS.key}"' in html(response)) == shown
            assert (f"<strong>{MY_AMENDMENTS.label}</strong>" in html(response)) == shown
            assert (MY_AMENDMENTS.definition in html(response)) == shown
            assert (
                MY_AMENDMENTS.key in {item["key"] for item in response.context["figures"]}
            ) == shown
            assert not any(item["key"] == MY_AMENDMENTS.key for item in response.context["absent"])
    signer.user_permissions.clear()
    assert client.get(drafts).status_code == 403
    assert drafts not in html(client.get(worklist))
    client.force_login(accessioner)
    accessioner.groups.clear()
    assert client.get(issued).status_code == 403


def test_each_signer_sees_only_their_draft_until_someone_replaces_the_target(
    client, drafted, signer, viewer_signer
):
    version = sign(signer, drafted)
    draft = amendments.open_amendment(**opening(viewer_signer, drafted, version))
    client.force_login(signer)
    assert figure(client, MY_AMENDMENTS)["count"] == 0
    assert not listed(client, url("amendment_worklist"))
    client.force_login(viewer_signer)
    pending = figure(client, MY_AMENDMENTS)
    assert pending["count"] == 1 and pending["oldest_at"] == draft.opened_at
    page = client.get(pending["url"])
    assert_private(page)
    assert "Example correction." not in html(page)
    assert reverse("signout:worklist") in html(page)
    assert not noted(page).exists()
    resume = url("amend", version.number)
    assert resume in html(page)
    editor = client.get(resume)
    assert editor.status_code == 200 and "Example correction." in html(editor)
    assert client.get(reverse("signout:worklist")).context["page_obj"].paginator.count == 0
    amendment(signer, drafted, version)
    for who in (viewer_signer, signer):
        client.force_login(who)
        assert figure(client, MY_AMENDMENTS)["count"] == 0
        assert not listed(client, pending["url"])


def test_only_current_identity_changes_require_the_openers_patient_permission(
    client, drafted, signer, viewer_signer
):
    # These two targets belong to a signed case assigned to a different pathologist.
    first = sign(signer, drafted)
    addition = addendum(signer, drafted, first)
    private = "Zzsyntheticcorrection"
    protected = saved(viewer_signer, drafted, first, values=(("family_name", private),))
    earlier = saved(viewer_signer, drafted, addition, values=(("family_name", private),))
    clinical = saved(viewer_signer, drafted, addition, values=(("site:A", "Revised location"),))
    assert protected.has_identity and earlier.has_identity and not clinical.has_identity
    client.force_login(viewer_signer)
    first_link = url("amend", first.number)
    second_link = url("amend", addition.number)

    def check(*expected):
        with CaptureQueriesContext(connection) as queries:
            pending = figure(client, MY_AMENDMENTS)
            response = client.get(pending["url"])
        assert_no_documents(queries)
        assert_private(response)
        assert private not in html(response)
        page = response.context["page_obj"]
        assert page.paginator.count == pending["count"] == len(expected)
        assert [row["number"] for row in page] == [target.number for target in expected]
        oldest = protected.draft if first in expected else clinical.draft
        assert pending["oldest_at"] == oldest.opened_at
        assert (first_link in html(response)) == (first in expected)
        assert second_link in html(response)
        assert not noted(response).exists()

    check(first, addition)
    permission = viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    viewer_signer.user_permissions.remove(permission)
    check(addition)
    assert client.get(first_link).status_code == 403
    assert client.get(second_link).status_code == 200
    assert not listed(client, url("amendment_worklist") + "?q=" + first.number)
    viewer_signer.user_permissions.add(permission)
    check(first, addition)
    reopened = client.get(first_link)
    assert reopened.status_code == 200 and private in html(reopened)


@pytest.mark.usefixtures("locmem")
def test_only_effective_contact_clears_the_exact_version_including_replaced_issues(
    client, drafted, signer, accessioner, clinic, link, recipient, mailoutbox
):
    portal = reader(clinic, "ordering")
    add(accessioner, drafted, link, "print")
    original = sign(signer, drafted)
    version = amendment(signer, drafted, original)
    destination = ReportDestination.objects.get(version_id=version.pk)
    delivery.record_delivery(**delivery_details(accessioner, version, destination))
    assert outbox.deliver_due()["sent"] >= 1 and mailoutbox
    client.force_login(portal)
    assert client.get(reverse("portal:download", args=[version.number])).status_code == 200
    assert not AmendmentContact.objects.exists()
    client.force_login(accessioner)
    all_issues = url("amended_reports")

    def waiting(*versions):
        item = figure(client, CLIENT_NOTICE)
        assert item["count"] == len(versions)
        assert item["oldest_at"] == (versions[0].signed_at if versions else None)
        assert item["url"] == all_issues + "?contact=missing"
        page = client.get(item["url"])
        assert_private(page)
        assert not noted(page).exists()
        assert recipient.name not in html(page) and link.clinician.family_name not in html(page)
        assert [row["number"] for row in page.context["page_obj"]] == [v.number for v in versions]
        for issue in versions:
            assert url("amendment_contacts", issue.number) in html(page)

    waiting(version)
    replacement = amendment(signer, drafted, version, values=(("site:A", "Another correction"),))
    waiting(version, replacement)
    older, newer = listed(client, all_issues)
    assert older["replacement_number"] == replacement.number
    assert newer["replaces_number"] == version.number
    first = contacts.record_contact(**recording(accessioner, version, recipient))
    second = contacts.record_contact(**recording(accessioner, version, recipient))
    waiting(replacement)
    corrected = contacts.record_contact(
        **recording(accessioner, version, recipient, prior=first, method="in_person")
    )
    waiting(replacement)
    contacts.void_contact(**voiding(accessioner, version, second))
    waiting(replacement)
    told = listed(client, all_issues + "?contact=recorded")
    assert [row["number"] for row in told] == [version.number]
    assert listed(client, all_issues).paginator.count == 2
    contacts.void_contact(**voiding(accessioner, version, corrected))
    waiting(version, replacement)
    contacts.record_contact(**recording(accessioner, replacement, recipient))
    waiting(version)
    contacts.record_contact(**recording(accessioner, version, recipient))
    waiting()
    assert listed(client, all_issues + "?contact=recorded").paginator.count == 2
    invalid = client.get(all_issues, {"contact": "malformed"})
    assert invalid.context["filter_form"].has_error("contact")
    assert not invalid.context["page_obj"]


# The one use of a signed document in these queries: as what the database compares a corrected
# clinical result with (reports.clinical_fields.awaiting_amendment).
COMPARED = re.compile(r'jsonb_path_query_first\(\("\w+"\."content"\)::jsonb', re.IGNORECASE)


def assert_no_documents(captured):
    for query in captured:
        sql = COMPARED.sub("", query["sql"])
        assert not any(
            column in sql
            for column in (
                '"content"',
                '"content_sha256"',
                '"pdf"',
                '"amendment_values"',
                '"patients_patient"',
                '"recipient_name"',
                '"sender_name"',
                '"recorded_by_name"',
            )
        )


def test_each_dashboard_and_its_list_use_fixed_queries_for_one_or_forty_rows(
    client,
    accessioner,
    accession_args,
    signer,
    viewer_signer,
    supervisor,
    assistant,
    lab,
    routine,
    settings,
):
    # Exercise the real release constraints without making the timing of repeated password
    # hashes and PDF renders part of a query-count test.
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    signer.set_password(PASSWORD)
    signer.save(update_fields=["password"])
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=routine.position - 1)

    def issue(**extra):
        cache.clear()  # independent signatures in this batch of synthetic cases
        case = accession_case(actor=accessioner, **accession_args(**extra))
        gross_all(assistant, case)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        save_diagnosis(
            actor=signer, case_id=case.pk, parts=[case.parts.get().pk], text="Example finding."
        )
        original = sign(signer, case)
        version = amendment(signer, case, original)
        draft = amendments.open_amendment(**opening(signer, case, version))
        viewer_draft = amendments.open_amendment(**opening(viewer_signer, case, version))
        return version, draft, viewer_draft

    first, draft, viewer_draft = issue(priority=urgent, demonstration=True)

    def measure(who, definition, oldest, expected):
        client.force_login(who)
        figure(client, definition)
        with CaptureQueriesContext(connection) as dashboard_queries:
            item = figure(client, definition)
        assert item["count"] == expected and item["oldest_at"] == oldest
        assert item["ahead"] == item["demonstration"] == 1
        with CaptureQueriesContext(connection) as list_queries:
            page = listed(client, item["url"])
        assert_no_documents(list_queries)
        assert_no_documents(dashboard_queries)
        assert page.paginator.count == expected and len(page) == min(25, expected)
        assert page[0]["number"] == first.number and page[0]["demonstration"]
        assert list(listed(client, item["ahead_url"])) == [page[0]]
        if expected == 40:
            base = reverse(definition.url)
            assert len(listed(client, base + "?page=2")) == 15
            assert listed(client, base + "?q=" + first.number).paginator.count == 1
            assert not listed(client, base + "?q=Example")
            assert not listed(client, base + "?ahead=wrong")
        return len(dashboard_queries), len(list_queries)

    def queues(expected):
        return (
            measure(signer, MY_AMENDMENTS, draft.opened_at, expected),
            measure(viewer_signer, MY_AMENDMENTS, viewer_draft.opened_at, expected),
            measure(accessioner, CLIENT_NOTICE, first.signed_at, expected),
        )

    one = queues(1)
    for _ in range(39):
        issue()
    assert queues(40) == one
