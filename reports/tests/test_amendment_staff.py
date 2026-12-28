"""Staff corrections to issued synthetic reports, including the separate patient gate."""

import re
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import KeptDraft
from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from core.patient_information import PatientInformationReporterFilter
from core.pdf import RenderError
from emergency.tests.conftest import grant_emergency as grant_emergency
from emergency.tests.conftest import lab_settings as lab_settings
from emergency.tests.conftest import make_use as make_use
from reports import amendments, clinical_release, delivery, services
from reports.amendment_fields import BAD_SELECTION, NO_CHANGES
from reports.amendment_forms import AmendmentForm
from reports.models import AmendmentCategory, AmendmentDraft, AmendmentRevision, ReportVersion
from reports.selectors import case_versions, version_content, version_facts
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, category_for_test, saved
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, grant_sign_out, sign
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link
from signout.tests.test_review_diagnosis_round1_interface import content, descendants, main

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

REASON = "Correct the printed site."
SITE = "Updated site"
NEW_ID = "DEMO-CORRECTION-471"
NEW_NAME = "Zzreplacement"


@pytest.fixture
def first(signer, drafted, identified):
    return sign(signer, drafted)


def address(issue, action="amend"):
    return reverse(f"reports:{action}", args=[issue.number])


def opening(category=None, **changes):
    category = category or category_for_test()
    return {
        "step": "open",
        "category": f"{category.pk}:{category.revision}",
        "reason": REASON,
        **changes,
    }


def entries(source, *, target=None, step="save", revision=1, **changes):
    draft = AmendmentDraft.objects.get(target_id=(target or source).pk)
    return opening(step=step, draft=draft.pk, revision=revision, source=source.pk, **changes)


def review(client, issue, *, source=None, revision=2, **changes):
    data = entries(source or issue, target=issue, step="preview", revision=revision, **changes)
    return client.post(address(issue), data)


def evidence(response):
    assert response.status_code == 200
    hidden = {
        attrs["name"]: attrs.get("value", "")
        for field in descendants(main(response), "input")
        if (attrs := dict(field.attributes)).get("type") == "hidden"
    }
    assert set(hidden) == {"csrfmiddlewaretoken", "revision", "seen"}
    assert re.fullmatch(r"[0-9a-f]{64}", hidden["seen"])
    return hidden["seen"]


def confirm(client, issue, seen, **changes):
    return client.post(
        address(issue),
        {"step": "confirm", "revision": 2, "seen": seen, "confirm_password": PASSWORD, **changes},
    )


def reads(response, user, case, *issues, draft=None, reveal=False):
    assert "no-store" in response["Cache-Control"]
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert isinstance(
        response.wsgi_request.exception_reporter_filter, PatientInformationReporterFilter
    )
    expected = [("cases.case", case.pk, "record")]
    expected.extend(("reports.reportversion", issue.pk, "record") for issue in issues)
    if draft:
        expected.append(("reports.amendmentdraft", draft.pk, "record"))
        if reveal:
            expected.append(("reports.amendmentdraft", draft.pk, "revealed"))
    actual = list(
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).values_list(
            "account_id",
            "object_type",
            "object_id",
            "kind",
            "capacity",
            "patient_at_read_id",
            "emergency_use_id",
        )
    )
    assert sorted(actual) == sorted(
        (user.pk, model, str(pk), kind, "laboratory", case.patient_id, None)
        for model, pk, kind in expected
    )


def test_reasoned_opening_and_saved_changes_are_private_and_reviewed_before_issuance(
    client, first, signer, identified, drafted, supervisor
):
    client.force_login(signer)
    url = address(first)
    assert url in client.get(address(first, "version")).content.decode()
    empty = client.get(url, {"reason": "Unused query", "step": "preview"})
    reads(empty, signer, drafted, first)
    assert b"No active categories" in empty.content
    assert b"Unused query" not in empty.content and b'name="step" value="open"' not in empty.content
    missing = client.post(url, opening(reason=" "))
    assert missing.context["form"].has_error("reason", "required")
    assert AmendmentDraft.objects.count() == 0
    opened = client.post(url, opening())
    assert opened.status_code == 302 and opened.url == url
    draft = AmendmentDraft.objects.get()
    assert draft.opened_by == signer and draft.target_id == first.pk
    reads(opened, signer, drafted, first, draft=draft)
    assert client.post(url, opening(reason="Must not overwrite.")).url == url
    assert draft.revisions.get().reason == REASON

    editor = client.get(url)
    reads(editor, signer, drafted, first, draft=draft)
    for value in (
        "Must not overwrite.",
        IDENTIFIER_VALUE,
        identified.family_name,
        identified.number,
        "Compound melanocytic nevus.",
        'name="step" value="identity"',
        'name="seen"',
        'name="confirm_password"',
        "data-vr-kept",
    ):
        assert value not in editor.content.decode()
    assert REASON in editor.content.decode()
    assert b"The age at collection stays as signed" in editor.content
    assert NO_CHANGES in client.post(url, entries(first)).content.decode()
    changes = {
        "diagnosis:B": "Revised synthetic diagnosis.\r\nAdditional line.",
        "clear_comment:A": "on",
        "site:A": SITE,
        "collected_on": (drafted.collected_on - timedelta(days=1)).isoformat(),
    }
    saved_page = client.post(url, entries(first, **changes))
    assert saved_page.status_code == 302 and saved_page.url == url
    assert list(draft.revisions.values_list("revision", flat=True)) == [1, 2]
    stored = draft.revisions.get(revision=2)
    expected = ["Comment (A)", "Diagnosis (B)", "Site (A)", "Collection date"]
    assert stored.changes == expected
    resumed = client.get(url)
    assert resumed.context["form"]["clear_comment:A"].value()
    assert resumed.context["form"]["site:A"].value() == SITE
    assert b"Review amendment" in resumed.content and b'name="seen"' not in resumed.content

    edited = review(client, first, **changes, clinical_history="Unsaved edit.")
    assert b"Save your changes before reviewing" in edited.content
    assert b"Unsaved edit." in edited.content and b'name="seen"' not in edited.content
    assert draft.revisions.count() == 2
    reviewed = review(client, first, **changes)
    reads(reviewed, signer, drafted, first, draft=draft)
    seen = evidence(reviewed)
    assert [label for label, _ in reviewed.context["changes"]] == expected
    body = reviewed.content.decode()
    for text in (
        "Cleared",
        "Revised synthetic diagnosis.",
        "Additional line.",
        SITE,
        "The collection date changes",
        f"{drafted.number}-R2",
        "Amendment signed",
        REASON,
        "No additional recipients",
        first.number,
    ):
        assert text in body
    for value in (IDENTIFIER_VALUE, identified.family_name, "Margins clear.", PASSWORD):
        assert value not in body
    assert ReportVersion.objects.count() == 1
    released = confirm(client, first, seen)
    second = ReportVersion.objects.get(sequence=2)
    assert released.status_code == 302 and released.url == address(second, "version")
    assert second.replaces_id == first.pk and second.amendment_revision_id == stored.pk
    assert second.signed_by == signer
    assert version_content(supervisor, second.number)["diagnoses"][0]["comment"] == ""
    assert version_content(supervisor, first.number)["diagnoses"][0]["comment"] == "Margins clear."
    assert set(
        AuditEvent.objects.filter(action__startswith="report.amendment").values_list(
            "action", flat=True
        )
    ) == {amendments.OPENED, amendments.SAVED, services.AMENDMENT_ACTION}
    replay = confirm(client, first, seen)
    assert b"Replaced" in replay.content and b"confirm_password" not in replay.content
    assert ReportVersion.objects.count() == 2


@pytest.mark.parametrize("lost", ["role", "grant"])
def test_recheck_current_pathologist_and_sign_out_grant_for_every_request(
    client, first, signer, drafted, lost
):
    saved(signer, drafted, first)
    client.force_login(signer)
    seen = evidence(review(client, first, **{"site:A": SITE}))
    if lost == "role":
        signer.groups.remove(Group.objects.get(name="pathologist"))
    else:
        signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    assert address(first) not in client.get(address(first, "version")).content.decode()
    for denied in (
        client.get(address(first)),
        client.post(address(first), opening()),
        client.post(address(first), entries(first, revision=2, **{"site:A": "Other"})),
        review(client, first, **{"site:A": SITE}),
        confirm(client, first, seen),
    ):
        assert denied.status_code == 403
        assert SITE not in denied.content.decode() and REASON not in denied.content.decode()
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert ReportVersion.objects.count() == 1 and AmendmentRevision.objects.count() == 2


def test_only_the_opener_can_resume_and_another_staff_role_cannot_open(
    client, signer, viewer_signer, drafted, first, make_user, clinic
):
    saved(signer, drafted, first)
    for other in (
        grant_sign_out(make_user("synthetic-supervisor", "supervisor")),
        grant_sign_out(make_user("synthetic-admin", "admin")),
        make_user("synthetic-portal", client=clinic),
    ):
        client.force_login(other)
        assert client.get(address(first)).status_code in {403, 404}
        assert client.post(address(first), opening()).status_code in {403, 404}
    client.force_login(viewer_signer)
    blank = client.get(address(first))
    assert b"Open amendment" in blank.content
    assert REASON not in blank.content.decode() and SITE not in blank.content.decode()
    assert review(client, first, **{"site:A": SITE}).status_code == 403
    assert confirm(client, first, "0" * 64).status_code == 403
    assert client.post(address(first), opening(reason="A separate correction.")).status_code == 302
    assert AmendmentDraft.objects.count() == 2
    assert client.get(reverse("reports:amend", args=[f"{drafted.number}-R41"])).status_code == 404
    assert client.put(address(first)).status_code == 405
    assert client.get(address(first)).context["editor"].reason == "A separate correction."


@pytest.mark.confirmation
def test_identity_is_confirmed_on_entry_redisplay_and_review_and_never_sent_back_hidden(
    client, first, viewer_signer, drafted, identified
):
    url = address(first)
    client.force_login(viewer_signer)
    client.post(url, opening())
    draft = AmendmentDraft.objects.get()
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    normal = client.get(url)
    assert (
        b"Edit patient identification" in normal.content
        and b'name="family_name"' not in normal.content
    )
    request_identity = entries(first, step="identity")
    fields = {"family_name": NEW_NAME, "identifier_value": NEW_ID}
    for answered in (
        client.post(url, request_identity, headers={"Referer": url}),
        client.post(url, entries(first, **fields, reason=""), headers={"Referer": url}),
    ):
        assert answered.status_code == 302
        assert answered.url == reverse("account-confirm-reveal", query={"next": url})
        assert not AccessRecord.objects.filter(request_ref=answered["X-Request-ID"]).exists()
    assert (
        client.post(
            reverse("account-confirm-reveal"), {"next": url, "confirm_password": PASSWORD}
        ).url
        == url
    )
    entry = client.post(url, request_identity)
    reads(entry, viewer_signer, drafted, first, draft=draft, reveal=True)
    assert b'name="family_name"' in entry.content
    bad = client.post(url, entries(first, **fields, reason=""))
    reads(bad, viewer_signer, drafted, first, draft=draft, reveal=True)
    assert bad.context["form"].has_error("reason", "required")
    for value in (NEW_ID, NEW_NAME):
        assert bad.content.decode().count(value) == 1
        assert value not in str(bad.context["form"].errors)
    for control in descendants(main(bad), "input"):
        attrs = dict(control.attributes)
        if attrs.get("value") in {NEW_ID, NEW_NAME}:
            assert attrs["type"] == "text" and attrs["autocomplete"] == "off"
    assert client.post(url, entries(first, **fields)).url == url
    resumed = client.get(url)
    reads(resumed, viewer_signer, drafted, first, draft=draft, reveal=True)
    reviewed = review(client, first, **fields)
    reads(reviewed, viewer_signer, drafted, first, draft=draft, reveal=True)
    seen = evidence(reviewed)
    for answered in (entry, bad, resumed, reviewed):
        assert "data-vr-forget-content" in dict(main(answered).attributes)
        for value in (IDENTIFIER_VALUE, identified.family_name, identified.number, PASSWORD):
            assert value not in answered.content.decode()
    for value in (NEW_ID, NEW_NAME):
        assert value in reviewed.content.decode()
        assert value not in str(list(AuditEvent.objects.values()))
    assert not KeptDraft.objects.exists()

    client.logout()
    client.force_login(viewer_signer)
    for blocked in (client.get(url), review(client, first, **fields), confirm(client, first, seen)):
        assert blocked.status_code == 302 and "confirm-reveal" in blocked.url
        assert NEW_ID not in blocked.url and NEW_NAME not in blocked.url
    viewer_signer.user_permissions.remove(
        viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    )
    for denied in (
        client.get(url),
        client.post(url, entries(first, revision=2, **fields, reason="")),
        review(client, first, **fields),
        confirm(client, first, seen),
    ):
        assert denied.status_code == 403
        assert NEW_ID not in denied.content.decode() and NEW_NAME not in denied.content.decode()
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert ReportVersion.objects.count() == 1


@pytest.mark.confirmation
def test_wrong_second_factor_clears_both_inputs_and_retries_only_identical_evidence(
    client, first, signer, drafted
):
    secret = with_authenticator(signer)
    saved(signer, drafted, first)
    client.force_login(signer)
    seen = evidence(review(client, first, **{"site:A": SITE}))
    bad = wrong_code(secret)
    answer = confirm(client, first, seen, confirm_code=bad)
    assert answer.context["form"].errors["confirm_code"]
    assert evidence(answer) == seen
    for key in ("confirm_password", "confirm_code"):
        assert answer.context["form"][key].value() is None
    assert (
        PASSWORD not in answer.content.decode() and f'value="{bad}"' not in answer.content.decode()
    )
    issued = confirm(client, first, seen, confirm_code=code_for(secret))
    assert issued.url == address(ReportVersion.objects.get(sequence=2), "version")


def test_stale_entries_are_separate_from_saved_values_and_unknown_choices_are_refused(
    client, signer, first, drafted
):
    saved(signer, drafted, first)
    client.force_login(signer)
    url = address(first)
    previous = client.post(url, entries(first, **{"site:A": "Earlier tab"}))
    assert b"Your unsaved entries" in previous.content and b"Earlier tab" in previous.content
    assert previous.context["form"]["site:A"].value() == SITE
    assert previous.context["form"]["revision"].value() == 2
    for extra in (
        {"site:A": ["First", "Second"]},
        {"diagnosis:B,A": "Wrong group"},
        {"site:A": "Any site", "clear_site:A": "on"},
        {"gross:A": "Not a correction field"},
        {"step": ["confirm", "save"]},
    ):
        bad = client.post(url, entries(first, revision=2, **extra))
        assert BAD_SELECTION in bad.content.decode() and b'name="seen"' not in bad.content
    bad = client.post(
        url, entries(first, revision=2, **{"comment:A": "New", "clear_comment:A": "on"})
    )
    assert bad.context["form"].errors["comment:A"]
    bad = client.post(url, entries(first, revision=2, collected_time="25:02"))
    assert bad.context["form"].errors["collected_time"]
    assert b"25:02" in bad.content
    for where in ("category", "draft", "source", "revision"):
        rejected = client.post(url, entries(first, revision=2) | {where: NEW_ID})
        assert NEW_ID not in rejected.content.decode()
    assert AmendmentRevision.objects.count() == 2


def test_renamed_or_retired_category_requires_selection_and_another_save(
    client, signer, drafted, first
):
    category = category_for_test()
    saved(signer, drafted, first)
    client.force_login(signer)
    old = opening()["category"]
    reviewed = review(client, first, **{"site:A": SITE})
    category.name, category.revision = "Revised example", 2
    category.save()
    stale = confirm(client, first, evidence(reviewed))
    assert b"Category changed" in stale.content and b'name="seen"' not in stale.content
    assert stale.context["form"]["category"].value() is None
    assert stale.context["form"]["site:A"].value() == SITE
    invalid = client.post(
        address(first), entries(first, revision=2, **{"site:A": SITE}) | {"category": old}
    )
    assert amendments.CATEGORY_CHANGED in invalid.content.decode()
    assert AmendmentRevision.objects.count() == 2
    category.is_active, category.revision = False, 3
    category.save()
    empty = client.get(address(first))
    assert (
        b"No active categories" in empty.content
        and b'name="step" value="preview"' not in empty.content
    )
    updated = AmendmentCategory.objects.create(name="Other test category", code="OTHER")
    response = client.post(
        address(first), entries(first, revision=2, category=updated, **{"site:A": SITE})
    )
    assert response.status_code == 302
    new = review(client, first, revision=3, category=updated, **{"site:A": SITE})
    assert updated.name in new.content.decode() and evidence(new) != evidence(reviewed)
    assert list(AmendmentRevision.objects.values_list("category_name", flat=True)) == [
        "Example report detail",
        "Example report detail",
        updated.name,
    ]


def test_replacement_links_keep_the_target_and_latest_findings_distinct(
    client, signer, viewer_signer, drafted, first, identified
):
    second = addendum(signer, drafted, first, text="Earlier addition.")
    draft = saved(signer, drafted, second, values=[("comment:A", "New comment.")]).draft
    client.force_login(signer)
    old = review(client, second, source=first, **{"comment:A": "New comment."})
    third = amendment(viewer_signer, drafted, first)
    stale = confirm(client, second, evidence(old))
    assert b"Source report changed" in stale.content
    assert b'name="seen"' not in stale.content
    assert stale.context["editor"].saved_source_number == first.number
    assert stale.context["editor"].target_number == second.number
    assert stale.context["editor"].source_number == third.number
    reads(stale, signer, drafted, second, third, draft=draft)
    for route in ("amend", "add_addendum"):
        blocked = client.get(address(first, route))
        assert (
            b"Replaced" in blocked.content and address(third, "version") in blocked.content.decode()
        )
        assert b'name="step"' not in blocked.content
    original = client.get(address(first, "version"))
    assert address(first) not in original.content.decode()
    assert address(first, "add_addendum") not in original.content.decode()
    assert address(third, "version") in original.content.decode()
    assert "This version remains current" not in original.content.decode()
    addition = client.get(address(second, "version"))
    assert b"The added findings in this addendum remain current" in addition.content
    assert b"historical" in addition.content
    assert address(third, "version") in addition.content.decode()
    supplement = client.post(address(second, "add_addendum"), {"step": "preview", "text": "New."})
    assert supplement.context["preview"].target_number == second.number
    assert supplement.context["preview"].source_number == third.number
    assert third.number in supplement.content.decode() and b"Source report" in supplement.content
    reads(supplement, signer, drafted, second, third)

    proposed = {"comment:A": "New comment."}
    data = entries(third, target=second, revision=2, **proposed)
    missing = client.post(address(second), data)
    assert missing.context["form"].has_error("reapply", "required")
    assert draft.revisions.count() == 2
    applied = client.post(address(second), {**data, "reapply": "on"})
    assert applied.status_code == 302
    reviewed = review(client, second, source=third, revision=3, **proposed)
    assert b"Unchanged addendum" in reviewed.content
    assert b"Earlier addition." not in reviewed.content
    assert SITE not in reviewed.content.decode()
    assert IDENTIFIER_VALUE not in reviewed.content.decode()
    assert viewed_number(reviewed) == f"{drafted.number}-R4"
    issued = confirm(client, second, evidence(reviewed), revision=3)
    fourth = ReportVersion.objects.get(sequence=4)
    assert issued.url == address(fourth, "version")
    followup = client.get(address(fourth))
    assert followup.context["addition"] == second.number
    assert b"Unchanged addendum" in followup.content
    facts = case_versions(signer, drafted.pk)
    assert [v.replaced_by_number for v in facts] == [third.number, fourth.number, None, None]
    assert [v.replaces_number for v in facts] == [None, None, first.number, second.number]
    assert [v.source_number for v in facts] == [None, first.number, first.number, third.number]
    assert [v.latest_source_number for v in facts] == [fourth.number] * 4
    assert [v.number for v in facts if v.is_latest] == [fourth.number]
    assert facts[2].earlier_findings and facts[2].meaning == "Amendment signed"
    assert all(not v.checksums_shown for v in facts)
    for route in ("cases:detail", "signout:case"):
        page = client.get(reverse(route, args=[drafted.pk]))
        assert b"Replaces" in page.content and b"Replaced by" in page.content
        assert b"Latest shared findings" in page.content
        for issue in facts:
            assert address(issue, "version") in page.content.decode()
    assert page.context["signed_version"].signer == first.signer
    assert b"Original case record" in page.content
    fourth_page = client.get(address(fourth, "version"))
    assert address(second, "version") in fourth_page.content.decode()
    assert address(third, "version") in fourth_page.content.decode()
    assert b"Earlier addition." not in fourth_page.content
    assert viewer_signer.username in client.get(address(third, "version")).content.decode()
    client.force_login(viewer_signer)
    for issue in (first, second, third, fourth):
        page = client.get(address(issue, "version"))
        assert IDENTIFIER_VALUE in page.content.decode()
        accesses = AccessRecord.objects.filter(request_ref=page["X-Request-ID"])
        assert sorted(accesses.values_list("kind", "patient_at_read_id")) == [
            ("record", identified.pk),
            ("revealed", identified.pk),
        ]
        pdf = client.get(address(issue, "download"))
        assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
        record = AccessRecord.objects.get(request_ref=pdf["X-Request-ID"])
        assert (record.object_id, record.patient_at_read_id) == (str(issue.pk), identified.pk)
    assert b"Earlier addition." in page.content and b"New comment." in page.content
    assert SITE in page.content.decode()


def test_an_amended_addendum_keeps_its_findings_after_a_separate_correction(
    client, signer, viewer_signer, drafted, first
):
    detail = "Separate synthetic finding."
    addition = addendum(signer, drafted, first, text=detail)
    retained = amendment(viewer_signer, drafted, addition)
    latest = amendment(signer, drafted, first, values=[("site:B", "Another site")])
    versions = case_versions(signer, drafted.pk)
    assert [v.addition_number for v in versions] == [None, addition.number, addition.number, None]
    assert versions[2].earlier_findings and not versions[3].earlier_findings

    client.force_login(signer)
    for route in ("cases:detail", "signout:case"):
        response = client.get(reverse(route, args=[drafted.pk]))
        rows = [content(row) for row in descendants(main(response), "tr")]
        rows = [row for row in rows if "Added findings still apply" in row]
        assert len(rows) == 1
        assert retained.number in rows[0] and "Earlier shared findings" in rows[0]
        assert detail not in response.content.decode()

    earlier = client.get(address(retained, "version"))
    assert f"from {addition.number} remain current" in content(main(earlier))
    assert "Its shared findings are historical." in content(main(earlier))
    assert address(latest, "version") in earlier.content.decode()
    assert detail not in earlier.content.decode()
    replaced = client.get(address(addition, "version"))
    assert "Added findings still apply" not in content(main(replaced))
    assert address(retained, "version") in replaced.content.decode()
    for account in (signer, viewer_signer):
        client.force_login(account)
        current = client.get(address(latest, "version"))
        assert current.context["addition"] is None
        assert current.context["separate_additions"] == (retained.number,)
        assert "Separate added findings" in content(main(current))
        assert current.content.decode().count(f'href="{address(retained, "version")}"') == 1
        assert detail not in current.content.decode()
    visible = client.get(address(retained, "version"))
    assert detail in visible.content.decode()
    assert f"Unchanged addendum {addition.number}" in visible.content.decode()

    # A later addendum copies the latest shared findings. Its own link on the
    # source page already appears under Supplemented by.
    further = addendum(signer, drafted, latest)
    current = client.get(address(latest, "version"))
    assert current.context["separate_additions"] == (retained.number,)
    assert current.content.decode().count(f'href="{address(further, "version")}"') == 1
    last_page = client.get(address(further, "version"))
    assert last_page.context["separate_additions"] == (retained.number,)
    for issue in (retained, latest):
        assert last_page.content.decode().count(f'href="{address(issue, "version")}"') == 1
    assert detail not in last_page.content.decode()

    # Replacing a preserved addition moves its findings and keeps the other
    # addendum separate. A later correction to the shared report omits both.
    next_retained = amendment(signer, drafted, retained, values=[("comment:A", "Example.")])
    corrected = amendment(signer, drafted, latest, values=[("site:B", "Further site")])
    replaced = client.get(address(retained, "version"))
    assert "Added findings still apply" not in content(main(replaced))
    assert replaced.context["addition"] is None
    assert address(next_retained, "version") in replaced.content.decode()
    current = client.get(address(corrected, "version"))
    assert current.context["separate_additions"] == (further.number, next_retained.number)
    kept = client.get(address(next_retained, "version"))
    assert kept.context["addition"] == addition.number
    assert f"from {addition.number} remain current" in content(main(kept))


def viewed_number(response):
    assert response.status_code == 200 and response.context["preview"]
    return response.context["preview"].number


def test_changed_recipients_and_later_issues_need_fresh_reviews(
    client, accessioner, drafted, link, signer
):
    portal = add(accessioner, drafted, link)
    for method in ("print", "fax"):
        add(accessioner, drafted, link, method)
    first = sign(signer, drafted)
    saved(signer, drafted, first)
    client.force_login(signer)
    proposed = {"site:A": SITE}
    reviewed = review(client, first, **proposed)
    assert [row.party.method for row in reviewed.context["preview"].destinations] == [
        "portal",
        "print",
        "fax",
    ]
    for word in ("Print", "Fax", "Portal", link.client.name):
        assert word in reviewed.content.decode()
    seen = evidence(reviewed)
    delivery.withdraw_copy(**withdrawal(accessioner, portal))
    for password in ("incorrect-example", PASSWORD):
        stale = confirm(client, first, seen, confirm_password=password)
        assert amendments.CHANGED in stale.content.decode()
        assert b'name="seen"' not in stale.content and password not in stale.content.decode()
    updated = review(client, first, **proposed)
    assert len(updated.context["preview"].destinations) == 2
    assert evidence(updated) != seen
    for malicious in (
        {"seen": "0" * 64},
        {"revision": "1"},
        {"reason": "Not reviewed."},
        {"site:A": "Different site"},
        {"seen": [seen, evidence(updated)]},
    ):
        refused = confirm(client, first, **({"seen": evidence(updated)} | malicious))
        assert refused.status_code == 200 and b'name="seen"' not in refused.content
    assert ReportVersion.objects.count() == 1
    second = addendum(signer, drafted, first)
    stale = confirm(client, first, evidence(updated))
    assert amendments.CHANGED in stale.content.decode() and b'name="seen"' not in stale.content
    latest = review(client, first, **proposed)
    assert viewed_number(latest) == f"{drafted.number}-R3"
    assert version_facts(signer, first.number).latest_number == second.number
    assert version_facts(signer, first.number).latest_source_number == first.number
    assert confirm(client, first, evidence(latest)).status_code == 302


def test_clock_errors_preserve_the_draft_and_factors_are_not_drawn_back(
    client, first, signer, drafted, monkeypatch
):
    revision = saved(signer, drafted, first)
    client.force_login(signer)
    shown = review(client, first, **{"site:A": SITE})
    earlier = revision.saved_at - timedelta(seconds=1)
    monkeypatch.setattr(services, "_database_clock", lambda: earlier)
    refused = confirm(client, first, evidence(shown))
    assert b"The clock precedes the saved amendment" in refused.content
    assert b'name="seen"' not in refused.content and PASSWORD not in refused.content.decode()
    unsaved = client.post(address(first), entries(first, revision=2, **{"site:A": "Other site"}))
    assert b"The clock precedes the last save" in unsaved.content
    assert unsaved.context["form"]["site:A"].value() == "Other site"
    assert ReportVersion.objects.count() == 1 and AmendmentRevision.objects.count() == 2


def test_edits_cannot_move_between_two_targets_sharing_a_source_and_revision(
    client, signer, first, drafted
):
    second = addendum(signer, drafted, first)
    saved(signer, drafted, first)
    saved(signer, drafted, second)
    data = entries(first, revision=2, **{"site:A": "For the original only"})
    client.force_login(signer)
    for step in ("save", "preview"):
        crossed = client.post(address(second), {**data, "step": step})
        assert crossed.status_code == 200 and b"Nothing was saved" in crossed.content
        assert crossed.context["form"]["site:A"].value() == SITE
        assert crossed.context["preview"] is None
    assert AmendmentRevision.objects.count() == 4
    duplicate = client.post(address(first), entries(first, revision=2, **{"site:A": SITE}))
    assert b"These changes are already saved" in duplicate.content
    assert b'name="step" value="preview"' in duplicate.content


def test_local_validation_does_not_redisplay_identity_after_permission_loss(
    client, viewer_signer, first, monkeypatch
):
    client.force_login(viewer_signer)
    client.post(address(first), opening())
    clean = AmendmentForm.clean

    def lost_grant(form):
        data = clean(form)
        viewer_signer.user_permissions.remove(
            viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
        )
        return data

    monkeypatch.setattr(AmendmentForm, "clean", lost_grant)
    denied = client.post(address(first), entries(first, reason="", family_name=NEW_NAME))
    assert denied.status_code == 403 and NEW_NAME not in denied.content.decode()
    assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert AmendmentRevision.objects.count() == 1


def test_emergency_access_is_not_patient_permission_for_amendments(
    client, signer, first, drafted, lab_settings, grant_emergency, make_use
):
    use = make_use(grant_emergency(signer), drafted)
    client.force_login(signer)
    client.post(address(first), opening())
    assert b'name="step" value="identity"' not in client.get(address(first)).content
    for payload in (
        entries(first, step="identity"),
        entries(first, family_name=NEW_NAME),
        entries(first, clear_identifier_value="on", reason=""),
    ):
        denied = client.post(address(first), payload)
        assert denied.status_code == 403 and NEW_NAME not in denied.content.decode()
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()
    assert not AccessRecord.objects.filter(emergency_use_id=use.pk).exists()
    assert AmendmentRevision.objects.count() == 1


def test_losing_the_race_to_a_replacement_closes_a_colleagues_draft(
    client, signer, viewer_signer, drafted, first, monkeypatch
):
    held = saved(signer, drafted, first)
    client.force_login(signer)
    reviewed = review(client, first, **{"site:A": SITE})
    issue = amendments.sign_amendment

    def simultaneous(**kwargs):
        monkeypatch.setattr(amendments, "sign_amendment", issue)
        amendment(viewer_signer, drafted, first, values=[("site:B", "Other site")])
        return issue(**kwargs)

    monkeypatch.setattr(amendments, "sign_amendment", simultaneous)
    answer = confirm(client, first, evidence(reviewed))
    replacement = ReportVersion.objects.get(sequence=2)
    assert answer.status_code == 200 and address(replacement, "version") in answer.content.decode()
    assert b'name="seen"' not in answer.content and SITE not in answer.content.decode()
    assert replacement.signed_by == viewer_signer and replacement.amendment_revision_id != held.pk
    assert held.draft.revisions.count() == 2
    assert not AmendmentDraft.objects.filter(target__replaced_by__isnull=True).exists()


def test_reveal_retry_after_a_merge_keeps_the_signed_patient_link_and_earlier_pdf(
    client, first, viewer_signer, drafted, supervisor, identified, duplicate, monkeypatch, caplog
):
    client.force_login(viewer_signer)
    original_file = client.get(address(first, "download")).content
    head = saved(
        viewer_signer,
        drafted,
        first,
        values=[("family_name", NEW_NAME), ("identifier_value", NEW_ID)],
    )
    merge(supervisor, duplicate, identified)
    reviewed = review(client, first, family_name=NEW_NAME, identifier_value=NEW_ID)
    reads(reviewed, viewer_signer, drafted, first, draft=head.draft, reveal=True)
    seen = evidence(reviewed)
    assert duplicate.family_name not in reviewed.content.decode()

    def refused(document):
        raise RenderError("Synthetic private failure")

    with monkeypatch.context() as patch:
        patch.setattr(services, "render_pdf", refused)
        failed = confirm(client, first, seen)
    reads(failed, viewer_signer, drafted, first, draft=head.draft, reveal=True)
    assert services.NOT_RENDERED in failed.context["form"].non_field_errors()
    assert "Synthetic private failure" not in failed.content.decode()
    assert evidence(failed) == seen
    assert failed.context["form"]["confirm_password"].value() is None
    assert ReportVersion.objects.count() == 1
    assert confirm(client, first, seen).status_code == 302
    replaced = ReportVersion.objects.get(sequence=2)
    issued = client.get(address(replaced, "version"))
    previous = client.get(address(first, "version"))
    old_pdf = client.get(address(first, "download"))
    assert old_pdf.content == original_file
    for page in (issued, previous, old_pdf):
        records = AccessRecord.objects.filter(request_ref=page["X-Request-ID"])
        assert set(records.values_list("patient_at_read_id", flat=True)) == {identified.pk}
    for value in (NEW_ID, NEW_NAME):
        assert value in issued.content.decode() and value not in previous.content.decode()
        assert value not in caplog.text
    for value in (IDENTIFIER_VALUE, identified.family_name):
        assert value not in issued.content.decode() and value in previous.content.decode()
        assert value not in caplog.text


def test_a_repeated_replacement_keeps_the_addendums_original_number_private_text_and_signature(
    client, signer, viewer_signer, drafted, first
):
    addition = addendum(
        signer, drafted, first, text="Original synthetic finding.", results="Further detail."
    )
    corrected = amendment(viewer_signer, drafted, addition)
    later = amendment(viewer_signer, drafted, corrected, values=[("site:B", "Another site")])
    client.force_login(signer)
    facts = client.get(address(later, "version"))
    assert b"Original synthetic finding." not in facts.content
    opening_page = client.get(address(later))
    assert opening_page.context["addition"] == addition.number
    assert address(addition, "version") in opening_page.content.decode()
    assert b"Original synthetic finding." not in opening_page.content
    assert b"Further detail." not in opening_page.content
    assert address(later, "version") in client.get(address(corrected, "version")).content.decode()
    client.force_login(viewer_signer)
    visible = client.get(address(later, "version"))
    addition_panel = visible.context["doc"]["addition"]
    assert addition_panel["heading"] == f"Unchanged addendum {addition.number}"
    assert addition_panel["signer"] == signer.username
    assert addition_panel["target"] == first.number
    assert addition_panel["text"] == "Original synthetic finding."
    assert addition_panel["results"] == "Further detail."


def test_the_amendment_of_a_tissue_case_reads_no_clinical_result(
    first, signer, drafted, monkeypatch
):
    monkeypatch.setattr(clinical_release, "latest_results", lambda case_id: pytest.fail("read"))
    assert amendment(signer, drafted, first).sequence == 2
