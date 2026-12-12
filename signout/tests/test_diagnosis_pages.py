"""The diagnosis pages: what each role sees on the review page, who adds, changes and removes a
draft, a stale or malformed form, the report preview and no-store. Synthetic data only."""

import re

import pytest
from django.urls import reverse

from catalog.services import create_stain
from core.models import AccessKind, AccessRecord
from histology.microtomy import prepare_from_part
from signout.models import Diagnosis, DiagnosisRevision
from signout.tests.conftest import *  # noqa: F403
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import FAMILY_NAME, change, draft, post_diagnosis
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db

SECRET = "Zzdraftmarker lentigo"
READERS = ["supervisor", "pathologists_assistant", "pathologist"]
OTHERS = ["histotechnologist", "billing", "client_services"]


@pytest.fixture
def users(make_user):
    return {role: make_user(f"{role}-dp", role) for role in (*READERS, *OTHERS, "admin")} | {
        "pathologist-two": make_user("patho-two-dp", "pathologist")
    }


@pytest.fixture
def made(pathologist, mine, ids):
    return draft(pathologist, mine, [ids[0]], SECRET, microscopic="Zzmicro text", comment="Zzcmt")


def html(response):
    return response.content.decode()


def messages_of(response):
    return [str(message) for message in response.context["messages"]]


def case_url(case):
    return reverse("signout:case", args=[case.pk])


def new_url(case):
    return reverse("signout:diagnosis-new", args=[case.pk])


def edit_url(case, made):
    return reverse("signout:diagnosis-edit", args=[case.pk, made.pk])


def remove_url(case, made):
    return reverse("signout:diagnosis-remove", args=[case.pk, made.pk])


def preview_url(case):
    return reverse("signout:preview", args=[case.pk])


def form(ids, revision=0, text="Typed diagnosis", **more):
    return {
        "revision": revision,
        "parts": ids,
        "text": text,
        "microscopic": "",
        "comment": "",
        **more,
    }


def hidden_revision(body):
    found = re.search(r'name="revision"[^>]*value="([^"]*)"', body) or re.search(
        r'value="([^"]*)"[^>]*name="revision"', body
    )
    return found.group(1) if found else None


# --- The review page ----------------------------------------------------------------------------


def test_review_and_diagnosis_show_current_and_prior_controls_without_run_actions(
    client, mine, ids, pathologist, supervisor, made, users
):
    stain = create_stain(
        actor=supervisor, code="ZZ1", name="Example stain", kind="special", needs_control=True
    )
    slide, _ = prepare_from_part(
        actor=supervisor,
        case_id=mine.pk,
        part_id=ids[0],
        first=1,
        count=2,
        kind="touch",
        stain=stain.pk,
    )
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    close(supervisor, first, "missing")
    second = start(supervisor, slide)
    scan(supervisor, second, slide)
    close(supervisor, second, "unacceptable")
    client.force_login(pathologist)
    for address in (case_url(mine), new_url(mine), edit_url(mine, made)):
        response = client.get(address)
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        body = html(response)
        assert "Checking blocked. The control was not acceptable." in body
        assert "Control slide reference · ZZ-001" in body and "Reaction · Unacceptable" in body
        assert "Other runs" in body and "Reaction · Missing" in body
        assert "No recorded control result" in body
        assert "/stain-runs/" not in body and "Start new run" not in body
        assert (
            AccessRecord.objects.filter(
                request_ref=response.wsgi_request.request_id,
                kind=AccessKind.RECORD,
                account=pathologist,
                object_id=str(mine.pk),
            ).count()
            == 1
        )
    client.force_login(users["billing"])
    review = html(client.get(case_url(mine)))
    assert "Reaction · Unacceptable" in review and SECRET not in review
    assert "/stain-runs/" not in review
    assert client.get(new_url(mine)).status_code == 302


@pytest.mark.parametrize("role", [*READERS, "admin"])
def test_draft_readers_see_the_drafts_and_the_history(client, users, mine, made, role):
    client.force_login(users[role])
    body = html(client.get(case_url(mine)))
    assert SECRET in body and "Zzmicro text" in body and "Zzcmt" in body
    assert "Draft history" in body and "Revision 1" in body
    assert "A diagnosis is being drafted" not in body


@pytest.mark.parametrize("role", OTHERS)
def test_other_roles_see_only_that_a_diagnosis_is_being_drafted(client, users, mine, made, role):
    client.force_login(users[role])
    body = html(client.get(case_url(mine)))
    assert "A diagnosis is being drafted" in body
    for hidden in (SECRET, "Zzmicro text", "Zzcmt"):
        assert hidden not in body, hidden
    assert "No draft saved yet" not in body and "revision 1" not in body
    assert not re.search(r"<h\d[^>]*>\s*Draft history\s*</h\d>", body)
    assert preview_url(mine) not in body


def test_nothing_drafted_says_so(client, users, mine):
    client.force_login(users["supervisor"])
    assert "No diagnosis is drafted yet" in html(client.get(case_url(mine)))
    client.force_login(users["billing"])
    body = html(client.get(case_url(mine)))
    assert "No diagnosis is drafted yet" in body
    assert "A diagnosis is being drafted. Pathologists" not in body


def test_the_draft_history_shows_every_revision_and_removal(client, users, pathologist, mine, made):
    from signout.tests.diagnosis_helpers import remove

    changed = change(pathologist, made, [made.links.get().part_id], "Zzsecond reading")
    remove(pathologist, changed)
    client.force_login(users["supervisor"])
    body = html(client.get(case_url(mine)))
    assert SECRET in body and "revision 1" in body and "revision 2" in body
    assert "Zzsecond reading" in body and "removed" in body
    assert "No diagnosis is drafted yet" in body


def test_only_the_cases_pathologist_is_offered_add_change_and_remove(
    client, users, pathologist, mine, made
):
    client.force_login(pathologist)
    body = html(client.get(case_url(mine)))
    assert "Add a diagnosis" in body and new_url(mine) in body
    assert edit_url(mine, made) in body and "Change" in body
    assert f'action="{remove_url(mine, made)}"' in body
    assert "Preview the report" in body
    for name in [*READERS, *OTHERS, "admin", "pathologist-two"]:
        if name == "pathologist":
            continue
        client.force_login(users[name])
        body = html(client.get(case_url(mine)))
        assert new_url(mine) not in body, name
        assert edit_url(mine, made) not in body, name
        assert remove_url(mine, made) not in body, name


def test_add_is_not_offered_when_every_part_is_covered(client, pathologist, mine, ids):
    draft(pathologist, mine, ids)
    client.force_login(pathologist)
    body = html(client.get(case_url(mine)))
    assert new_url(mine) not in body


def test_parts_without_a_diagnosis_are_listed(client, users, mine, made):
    client.force_login(users["supervisor"])
    assert "No diagnosis yet for part B" in html(client.get(case_url(mine)))


def test_the_review_page_notes_the_access(client, users, mine, made):
    client.force_login(users["pathologists_assistant"])
    client.get(case_url(mine))
    record = AccessRecord.objects.get(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(mine.pk)
    )
    assert record.account_id == users["pathologists_assistant"].pk


def test_the_review_page_is_not_stored(client, users, mine, made):
    for name in ("pathologist", "supervisor", "billing"):
        client.force_login(users[name])
        assert "no-store" in client.get(case_url(mine))["Cache-Control"], name


# --- Add and change -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role",
    [
        "supervisor",
        "pathologists_assistant",
        "histotechnologist",
        "billing",
        "client_services",
        "admin",
        "pathologist-two",
    ],
)
def test_others_are_sent_back_on_get_and_refused_on_post(client, users, mine, made, ids, role):
    client.force_login(users[role])
    for url in (new_url(mine), edit_url(mine, made)):
        response = client.get(url)
        assert response.status_code == 302 and response["Location"] == case_url(mine), url
        assert "Only the case's pathologist" in " ".join(
            messages_of(client.get(response["Location"]))
        )
        assert post_diagnosis(client, url, form(ids, revision=1)).status_code == 403, url
    assert Diagnosis.objects.get().revision == 1 and Diagnosis.objects.count() == 1


def test_a_portal_account_cannot_reach_the_draft_pages(client, portal, mine, made, ids):
    client.force_login(portal)
    for url in (new_url(mine), edit_url(mine, made), preview_url(mine)):
        assert client.get(url).status_code in (302, 403, 404)
        assert post_diagnosis(client, url, form(ids)).status_code in (302, 403, 404, 405)
    assert client.post(remove_url(mine, made), {"revision": 1}).status_code in (302, 403, 404)
    assert Diagnosis.objects.get().removed_at is None


def test_anonymous_visitors_are_sent_to_sign_in(client, mine, made, ids):
    for url in (new_url(mine), edit_url(mine, made), preview_url(mine)):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]
    response = client.post(remove_url(mine, made), {"revision": 1})
    assert response.status_code == 302 and "login" in response["Location"]


def test_the_new_page_opens_for_the_pathologist(client, pathologist, mine, ids):
    client.force_login(pathologist)
    response = client.get(new_url(mine))
    assert response.status_code == 200
    body = html(response)
    assert "Add a diagnosis to" in body and hidden_revision(body) == "0"
    assert "no-store" in response["Cache-Control"]
    assert FAMILY_NAME not in body


def test_adding_a_diagnosis(client, pathologist, mine, ids):
    client.force_login(pathologist)
    response = post_diagnosis(client, new_url(mine), form(ids, text="Zznew text", comment="Zzc"))
    assert response["Location"] == case_url(mine)
    saved = Diagnosis.objects.get()
    assert saved.text == "Zznew text" and saved.comment == "Zzc" and saved.revision == 1
    assert "Diagnosis drafted." in " ".join(messages_of(client.get(response["Location"])))


def test_the_new_page_does_not_offer_covered_parts(client, pathologist, mine, made, ids):
    client.force_login(pathologist)
    body = html(client.get(new_url(mine)))
    assert f'value="{ids[1]}"' in body and f'value="{ids[0]}"' not in body.split("Parts", 1)[-1]


def test_a_refused_new_diagnosis_keeps_the_typing(client, pathologist, mine, ids):
    client.force_login(pathologist)
    response = post_diagnosis(
        client, new_url(mine), form([], text="Zzkept typing", comment="Zzkept comment")
    )
    assert response.status_code == 200
    body = html(response)
    assert "Zzkept typing" in body and "Zzkept comment" in body
    assert not Diagnosis.objects.exists()


def test_a_part_covered_meanwhile_is_refused_and_the_typing_kept(client, pathologist, mine, ids):
    client.force_login(pathologist)
    draft(pathologist, mine, [ids[0]], "Zzother")
    response = post_diagnosis(client, new_url(mine), form(ids[:1], text="Zzlate typing"))
    assert response.status_code == 200 and "Zzlate typing" in html(response)
    assert Diagnosis.objects.count() == 1


def test_the_edit_page_shows_the_saved_draft(client, pathologist, mine, made):
    client.force_login(pathologist)
    response = client.get(edit_url(mine, made))
    body = html(response)
    assert response.status_code == 200 and SECRET in body and hidden_revision(body) == "1"
    assert "Change the diagnosis of" in body


def test_changing_a_diagnosis(client, pathologist, mine, made, ids):
    client.force_login(pathologist)
    response = post_diagnosis(
        client, edit_url(mine, made), form(ids[:1], revision=1, text="Zzchanged")
    )
    assert response["Location"] == case_url(mine)
    saved = Diagnosis.objects.get()
    assert saved.text == "Zzchanged" and saved.revision == 2
    assert "Diagnosis changed." in " ".join(messages_of(client.get(response["Location"])))


def test_a_change_of_nothing_is_refused_on_the_page(client, pathologist, mine, made, ids):
    client.force_login(pathologist)
    response = post_diagnosis(
        client,
        edit_url(mine, made),
        form(ids[:1], revision=1, text=SECRET, microscopic="Zzmicro text", comment="Zzcmt"),
    )
    assert response.status_code == 200 and "Nothing was changed" in html(response)
    assert Diagnosis.objects.get().revision == 1


def test_a_stale_edit_saves_nothing_keeps_the_typing_and_shows_the_saved_text(
    client, pathologist, mine, made, ids
):
    client.force_login(pathologist)
    assert hidden_revision(html(client.get(edit_url(mine, made)))) == "1"
    change(pathologist, made, ids[:1], "Zzsaved in another tab")  # the other "tab"
    response = post_diagnosis(
        client, edit_url(mine, made), form(ids[:1], revision=1, text="Zztyped here")
    )
    assert response.status_code == 200
    body = html(response)
    assert "Zztyped here" in body and "Zzsaved in another tab" in body
    assert hidden_revision(body) == "2"
    assert "Saved meanwhile" in body and "Nothing was saved" in body
    saved = Diagnosis.objects.get()
    assert saved.text == "Zzsaved in another tab" and saved.revision == 2
    assert DiagnosisRevision.objects.count() == 2
    # Saving again from the redrawn form works.
    again = post_diagnosis(
        client, edit_url(mine, made), form(ids[:1], revision=2, text="Zztyped here")
    )
    assert again.status_code == 302 and Diagnosis.objects.get().text == "Zztyped here"


def test_an_edit_of_a_draft_removed_meanwhile_keeps_the_typing(
    client, pathologist, mine, made, ids
):
    from signout.tests.diagnosis_helpers import remove

    client.force_login(pathologist)
    remove(pathologist, made)
    response = client.get(edit_url(mine, made))
    assert response.status_code == 302 and response["Location"] == case_url(mine)
    assert "was removed" in " ".join(messages_of(client.get(response["Location"])))
    response = post_diagnosis(
        client, edit_url(mine, made), form(ids[:1], revision=1, text="Zzgone")
    )
    assert response.status_code == 200
    body = html(response)
    # The typing is kept and offered as a new draft of the parts that are free; the removed draft
    # is not changed again.
    assert "Zzgone" in body and "removed meanwhile" in body
    assert f'action="{new_url(mine)}"' in body and hidden_revision(body) == "0"
    assert f'value="{ids[0]}"' in body and f'value="{ids[1]}"' in body
    assert "Add a diagnosis to" in body
    assert Diagnosis.objects.get().revision == 2
    assert DiagnosisRevision.objects.count() == 2


@pytest.mark.parametrize("revision", ["abc", "", "-1", "1.5", "99999999999999", "٣", " ", "1e3"])
def test_a_malformed_revision_is_never_a_server_error(
    client, pathologist, mine, made, ids, revision
):
    client.force_login(pathologist)
    response = post_diagnosis(
        client, edit_url(mine, made), form(ids[:1], revision=revision, text="Zzkept")
    )
    assert response.status_code == 200 and "Zzkept" in html(response)
    assert hidden_revision(html(response)) == "1"
    assert Diagnosis.objects.get().revision == 1
    # A new draft has no revision to claim: an unreadable one never fails the page.
    response = post_diagnosis(
        client, new_url(mine), form(ids[1:], revision=revision, text="Zzkept two")
    )
    assert response.status_code in (200, 302)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"parts": "abc", "revision": "0", "text": "x"},
        {"parts": ["1e", "x"], "revision": "0", "text": "x"},
        {"parts": ["99999999999999999999"], "revision": "0", "text": "x"},
        {"parts": [""], "revision": "0", "text": "x"},
    ],
)
def test_malformed_parts_are_never_a_server_error(client, pathologist, mine, made, data):
    client.force_login(pathologist)
    assert post_diagnosis(client, new_url(mine), data).status_code == 200
    assert post_diagnosis(client, edit_url(mine, made), data).status_code == 200
    assert Diagnosis.objects.get().revision == 1


def test_a_text_over_the_limit_is_refused_on_the_page(client, pathologist, mine, ids):
    client.force_login(pathologist)
    response = post_diagnosis(client, new_url(mine), form(ids, text="y" * 4001))
    assert response.status_code == 200 and not Diagnosis.objects.exists()


def test_the_form_pages_are_not_stored_and_note_the_access(client, pathologist, mine, made, ids):
    client.force_login(pathologist)
    for url in (new_url(mine), edit_url(mine, made)):
        assert "no-store" in client.get(url)["Cache-Control"], url
    assert "no-store" in post_diagnosis(client, new_url(mine), form([]))["Cache-Control"]
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(mine.pk)
    ).exists()


def test_a_pathologist_reassigned_meanwhile_is_refused(
    client, supervisor, pathologist, pathologist_two, mine, ids
):
    from signout.selectors import pathologist_label
    from signout.services import assign_case

    client.force_login(pathologist)
    current = mine.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two.pk,
        seen=current.pk,
        reason="Leave.",
    )
    # Refused, with what was typed kept for the pathologist the case was assigned to, and nothing
    # to save.
    response = post_diagnosis(client, new_url(mine), form(ids, text="Zztyped before the handover"))
    assert response.status_code == 200
    body = html(response)
    assert "Zztyped before the handover" in body
    assert f"assigned to {pathologist_label(pathologist_two)} now" in body
    assert "Save the diagnosis</button>" not in body
    assert not Diagnosis.objects.exists()


# --- Remove -------------------------------------------------------------------------------------


def test_removing_a_diagnosis(client, pathologist, mine, made):
    client.force_login(pathologist)
    response = client.post(remove_url(mine, made), {"revision": "1"})
    assert response["Location"] == case_url(mine)
    assert Diagnosis.objects.get().removed_at is not None
    assert "Diagnosis removed." in " ".join(messages_of(client.get(response["Location"])))


def test_removing_needs_post(client, pathologist, mine, made):
    """A GET is the confirmation page (round 2, D17), which removes nothing; only a POST removes."""
    client.force_login(pathologist)
    assert client.get(remove_url(mine, made)).status_code == 200
    assert client.put(remove_url(mine, made)).status_code == 405
    assert Diagnosis.objects.get().removed_at is None


def test_removing_with_a_stale_revision_shows_an_error_and_writes_nothing(
    client, pathologist, mine, made, ids
):
    client.force_login(pathologist)
    change(pathologist, made, ids[:1], "Zzsecond")
    response = client.post(remove_url(mine, made), {"revision": "1"}, follow=True)
    assert response.status_code == 200
    assert "revision 2" in " ".join(messages_of(response))
    saved = Diagnosis.objects.get()
    assert saved.removed_at is None and saved.revision == 2


@pytest.mark.parametrize("revision", ["abc", "", "-1", "1.5", "1234567890", "٣", "0", " 1", None])
def test_removing_with_a_malformed_revision_shows_an_error_and_writes_nothing(
    client, pathologist, mine, made, revision
):
    client.force_login(pathologist)
    data = {} if revision is None else {"revision": revision}
    response = client.post(remove_url(mine, made), data, follow=True)
    assert response.status_code == 200 and messages_of(response)
    assert any("Reopen the page" in m or "whole number" in m for m in messages_of(response))
    assert Diagnosis.objects.get().removed_at is None


def test_removing_a_draft_that_is_gone_shows_an_error(client, pathologist, mine, made):
    client.force_login(pathologist)
    client.post(remove_url(mine, made), {"revision": "1"})
    response = client.post(remove_url(mine, made), {"revision": "2"}, follow=True)
    assert "no longer a draft" in " ".join(messages_of(response))
    response = client.post(
        reverse("signout:diagnosis-remove", args=[mine.pk, 987654]), {"revision": "1"}, follow=True
    )
    assert "no longer a draft" in " ".join(messages_of(response))


@pytest.mark.parametrize(
    "role", ["supervisor", "pathologists_assistant", "pathologist-two", "billing"]
)
def test_others_cannot_remove(client, users, mine, made, role):
    client.force_login(users[role])
    assert client.post(remove_url(mine, made), {"revision": "1"}).status_code == 403
    assert Diagnosis.objects.get().removed_at is None


def test_removing_is_not_stored(client, pathologist, mine, made):
    client.force_login(pathologist)
    assert "no-store" in client.post(remove_url(mine, made), {"revision": "x"})["Cache-Control"]


# --- The report preview -------------------------------------------------------------------------


@pytest.mark.parametrize("role", [*READERS, "admin"])
def test_draft_readers_open_the_preview(client, users, mine, made, role):
    client.force_login(users[role])
    response = client.get(preview_url(mine))
    assert response.status_code == 200
    body = html(response)
    assert SECRET in body and "Zzmicro text" in body and "Zzcmt" in body
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize("role", OTHERS)
def test_other_roles_are_refused_the_preview(client, users, mine, made, role):
    client.force_login(users[role])
    response = client.get(preview_url(mine))
    assert response.status_code == 403
    assert SECRET not in html(response)


def test_the_preview_lists_parts_without_a_diagnosis(client, users, mine, made):
    client.force_login(users["supervisor"])
    body = html(client.get(preview_url(mine)))
    assert "No diagnosis drafted yet" in body
    assert "Sign-out will need a diagnosis for part B" in body
    assert "Skin, right shoulder" in body and "Skin, left forearm" in body


def test_the_preview_with_every_part_drafted_has_no_missing_note(
    client, users, pathologist, mine, ids
):
    draft(pathologist, mine, ids, "Zzboth")
    client.force_login(users["supervisor"])
    body = html(client.get(preview_url(mine)))
    assert "Zzboth" in body and "Sign-out will need" not in body
    assert body.count("Zzboth") == 1


def test_the_preview_never_shows_the_patients_name(
    client, users, supervisor, viewer_pathologist, mine, made
):
    for actor in (users["pathologist"], supervisor, users["pathologists_assistant"]):
        client.force_login(actor)
        for url in (preview_url(mine), case_url(mine)):
            body = html(client.get(url))
            assert FAMILY_NAME not in body and "Qqcasegiven" not in body, (actor, url)
    client.force_login(viewer_pathologist)
    body = html(client.get(preview_url(mine)))
    assert FAMILY_NAME not in body and "Qqcasegiven" not in body


def test_the_preview_notes_the_access_and_is_not_a_report(client, users, mine, made):
    client.force_login(users["supervisor"])
    body = html(client.get(preview_url(mine)))
    assert "not signed or sent" in body or "nothing here is signed or sent" in body
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(mine.pk)
    ).exists()


def test_the_preview_of_an_unknown_case_is_not_found(client, users):
    client.force_login(users["supervisor"])
    assert client.get(reverse("signout:preview", args=[987654])).status_code == 404
