"""The Coding pages (codes.coding_views): a case's Coding page for each kind of reader, choosing
and removing codes through the forms, the uncoded diagnoses list and the concept lookup.
Synthetic data only."""

from html import escape

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from codes import coding
from codes.models import CodedValue
from codes.tests.coding_fixtures import *  # noqa: F403
from codes.tests.coding_fixtures import concept, drafts_of, parts_of
from core.models import AccessRecord
from cytology.tests.test_gynecology_history import gynecology_case as gynecology_case


def page(pk):
    return reverse("coding:case", args=[pk])


def test_the_case_page_links_to_coding(client, drafted, histotechnologist):
    client.force_login(histotechnologist)
    response = client.get(reverse("cases:detail", args=[drafted.pk]))
    assert page(drafted.pk).encode() in response.content


def test_a_reader_who_does_not_read_drafts_sees_site_codes_only(
    client, drafted, accessioner, signer, histotechnologist, codes_loaded
):
    first, _second = parts_of(drafted)
    coding.add_site_code(
        actor=accessioner,
        case_id=drafted.pk,
        part_id=first.pk,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    draft = drafts_of(drafted)[0]
    coding.add_diagnosis_code(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=draft.pk,
        expected_revision=1,
        concept_id=concept(codes_loaded, "X-3").pk,
    )
    client.force_login(histotechnologist)
    response = client.get(page(drafted.pk))
    body = response.content.decode()
    assert response.status_code == 200
    assert "Invented site one" in body and "X-1" in body
    assert "Invented site three" not in body and "Compound melanocytic nevus" not in body
    for part in parts_of(drafted):
        assert reverse("coding:site-add", args=[drafted.pk, part.pk]) not in body
    site_value = CodedValue.objects.get(part__isnull=False)
    assert reverse("coding:remove", args=[drafted.pk, site_value.pk]) not in body
    assert reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk]) not in body
    assert AccessRecord.objects.filter(account=histotechnologist).exists()


def test_the_cases_pathologist_sees_and_codes_the_diagnoses(client, drafted, signer, codes_loaded):
    client.force_login(signer)
    body = client.get(page(drafted.pk)).content.decode()
    assert ">Diagnoses</h2>" in body
    assert "Compound melanocytic nevus" in body
    assert reverse("coding:diagnosis-add", args=[drafted.pk, drafts_of(drafted)[0].pk]) in body
    assert reverse("coding:site-add", args=[drafted.pk, parts_of(drafted)[0].pk]) in body


def test_gynecologic_cases_offer_site_coding_only(client, gynecology_case, supervisor, accessioner):
    case = gynecology_case
    site_url = reverse("coding:site-add", args=[case.pk, parts_of(case)[0].pk])
    for reader in (supervisor, accessioner):
        client.force_login(reader)
        response = client.get(page(case.pk))
        assert response.status_code == 200
        body = response.content.decode()
        assert site_url in body
        assert ">Diagnoses</h2>" not in body
        assert "No diagnosis is drafted yet." not in body


def test_another_pathologist_reads_but_does_not_code_the_diagnosis(
    client, drafted, pathologist, codes_loaded
):
    client.force_login(pathologist)
    body = client.get(page(drafted.pk)).content.decode()
    assert "Compound melanocytic nevus" in body
    url = reverse("coding:diagnosis-add", args=[drafted.pk, drafts_of(drafted)[0].pk])
    assert url not in body
    assert "Only the case's pathologist codes its diagnosis." in body
    url = reverse("coding:diagnosis-add", args=[drafted.pk, drafts_of(drafted)[0].pk])
    assert client.get(url).status_code == 403


def test_coding_a_site_through_its_form(client, drafted, accessioner, codes_loaded):
    part = parts_of(drafted)[1]
    url = reverse("coding:site-add", args=[drafted.pk, part.pk])
    client.force_login(accessioner)
    form = client.get(url)
    assert form.status_code == 200 and b"Skin" in form.content or b"Code the site" in form.content
    refused = client.post(url, {"concept": "999999999"})
    assert refused.status_code == 200 and b"Choose an active concept" in refused.content
    response = client.post(url, {"concept": str(concept(codes_loaded, "X-2").pk)})
    assert response.status_code == 302 and response.url == page(drafted.pk)
    value = CodedValue.objects.get()
    assert (value.part_id, value.code, value.added_by) == (part.pk, "X-2", accessioner)
    again = client.post(url, {"concept": str(concept(codes_loaded, "X-2").pk)})
    assert again.status_code == 200 and escape(coding.SITE_TWICE).encode() in again.content


def test_coding_a_diagnosis_refuses_a_form_drawn_before_a_save(
    client, drafted, signer, codes_loaded
):
    from signout.diagnosis import save_diagnosis

    draft = drafts_of(drafted)[0]
    url = reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk])
    client.force_login(signer)
    assert client.get(url).status_code == 200
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=draft.pk,
        expected_revision=1,
        parts=[parts_of(drafted)[0].pk],
        text="Compound melanocytic nevus, excised.",
    )
    stale = client.post(
        url, {"concept": str(concept(codes_loaded, "X-1").pk), "expected_revision": "1"}
    )
    assert stale.status_code == 200 and b"saved again after this page was drawn" in stale.content
    fresh = client.post(
        url, {"concept": str(concept(codes_loaded, "X-1").pk), "expected_revision": "2"}
    )
    assert fresh.status_code == 302
    assert CodedValue.objects.get().diagnosis_revision == 2


def test_removing_a_code_with_a_reason(
    client, drafted, accessioner, histotechnologist, codes_loaded
):
    value = coding.add_site_code(
        actor=accessioner,
        case_id=drafted.pk,
        part_id=parts_of(drafted)[0].pk,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    url = reverse("coding:remove", args=[drafted.pk, value.pk])
    client.force_login(histotechnologist)
    assert client.get(url).status_code == 403
    client.force_login(accessioner)
    assert client.get(url).status_code == 200
    assert client.post(url, {"reason": ""}).status_code == 200
    response = client.post(url, {"reason": "Wrong site chosen"})
    assert response.status_code == 302
    value.refresh_from_db()
    assert value.removal_reason == "Wrong site chosen"
    assert client.get(url).status_code == 404  # no longer in force
    body = client.get(page(drafted.pk)).content.decode()
    assert "X-1 removed from part A site" in body and "Wrong site chosen" in body


def test_a_diagnosis_code_is_hidden_from_a_reader_who_does_not_read_drafts(
    client, drafted, signer, accessioner, codes_loaded
):
    value = coding.add_diagnosis_code(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=drafts_of(drafted)[0].pk,
        expected_revision=1,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    client.force_login(accessioner)
    assert client.get(reverse("coding:remove", args=[drafted.pk, value.pk])).status_code == 404


def test_a_cancelled_case_has_no_coding_page(client, drafted, supervisor):
    from cases.tests.issued import cancel_case

    cancel_case(actor=supervisor, case_id=drafted.pk, reason="Sent in error")
    client.force_login(supervisor)
    assert client.get(page(drafted.pk)).status_code == 404


def test_the_uncoded_list(client, drafted, signer, histotechnologist, codes_loaded):
    client.force_login(histotechnologist)
    assert client.get(reverse("coding:uncoded")).status_code == 403
    client.force_login(signer)
    response = client.get(reverse("coding:uncoded"))
    body = response.content.decode()
    assert response.status_code == 200
    assert body.count(page(drafted.pk)) == 2
    assert "signer" in body
    coding.add_diagnosis_code(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=drafts_of(drafted)[0].pk,
        expected_revision=1,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    assert client.get(reverse("coding:uncoded")).content.decode().count(page(drafted.pk)) == 1
    searched = client.get(reverse("coding:uncoded"), {"q": "no-such-number"})
    assert page(drafted.pk) not in searched.content.decode()


def test_the_uncoded_list_keeps_its_query_budget(
    client, signer, supervisor, accessioner, accession_args, punch, formalin, assistant
):
    from histology.tests.helpers import accession_case
    from signout.diagnosis import save_diagnosis
    from signout.services import assign_case
    from signout.tests.conftest import gross_all

    for index in range(30):
        case = accession_case(
            actor=accessioner,
            **accession_args(
                parts=[{"site_text": f"Skin {index}", "procedure": punch, "fixative": formalin}]
            ),
        )
        gross_all(assistant, case)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        save_diagnosis(
            actor=signer, case_id=case.pk, parts=[case.parts.get().pk], text="Benign skin."
        )
    client.force_login(signer)
    client.get(reverse("coding:uncoded"))  # warm the session and menu caches
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("coding:uncoded"))
    assert response.status_code == 200
    assert response.content.decode().count("Benign") == 0  # the list shows no wording
    assert len(queries) < 40, len(queries)


@pytest.mark.parametrize("retired", ["concept", "system"])
def test_the_concept_lookup_offers_active_concepts_only(
    client, histotechnologist, supervisor, codes_loaded, retired
):
    from codes.services import load_concepts, update_code_system
    from codes.tests.conftest import read

    if retired == "concept":
        load_concepts(
            actor=supervisor,
            system_id=codes_loaded.pk,
            expected_revision=codes_loaded.revision,
            version="v2",
            read=read("code,display\nX-2,Invented site two\nX-3,Invented site three\n"),
        )
    url = reverse("lookup", args=["active-concepts"])
    client.force_login(histotechnologist)
    texts = [row["text"] for row in client.get(url, {"q": "invented"}).json()["results"]]
    if retired == "concept":
        assert texts == [
            "X-2 · Invented site two (Invented site codes)",
            "X-3 · Invented site three (Invented site codes)",
        ]
        return
    assert len(texts) == 3
    codes_loaded.refresh_from_db()
    update_code_system(
        actor=supervisor,
        system_id=codes_loaded.pk,
        expected_revision=codes_loaded.revision,
        reason="Retired",
        is_active=False,
    )
    assert client.get(url, {"q": "invented"}).json()["results"] == []


def test_a_refused_stale_form_is_drawn_again_at_the_revision_shown(
    client, drafted, signer, codes_loaded
):
    from signout.diagnosis import save_diagnosis

    draft = drafts_of(drafted)[0]
    url = reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk])
    client.force_login(signer)
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=draft.pk,
        expected_revision=1,
        parts=[parts_of(drafted)[0].pk],
        text="Compound melanocytic nevus, excised.",
    )
    chosen = str(concept(codes_loaded, "X-1").pk)
    stale = client.post(url, {"concept": chosen, "expected_revision": "1"})
    assert stale.status_code == 200
    assert stale.context["form"]["expected_revision"].value() == "2"
    # Add code again from the redrawn form, without opening the page afresh.
    again = client.post(url, {"concept": chosen, "expected_revision": "2"})
    assert again.status_code == 302
    assert CodedValue.objects.get().diagnosis_revision == 2


def test_a_removed_drafts_codes_code_nothing(client, drafted, signer, codes_loaded):
    from signout.diagnosis import remove_diagnosis

    draft = drafts_of(drafted)[0]
    value = coding.add_diagnosis_code(
        actor=signer,
        case_id=drafted.pk,
        diagnosis_id=draft.pk,
        expected_revision=1,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    remove_diagnosis(actor=signer, case_id=drafted.pk, diagnosis_id=draft.pk, expected_revision=1)
    client.force_login(signer)
    assert client.get(reverse("coding:remove", args=[drafted.pk, value.pk])).status_code == 404
    with pytest.raises(ValidationError) as refused:
        coding.remove_code(actor=signer, case_id=drafted.pk, value_id=value.pk, reason="Gone")
    assert coding.DRAFT_REMOVED in refused.value.messages
    body = client.get(page(drafted.pk)).content.decode()
    assert "X-1 added to the diagnosis (revision 1)" in body  # kept in its history


def test_a_signed_out_cases_forms_return_to_its_coding_page(
    client, drafted, signer, accessioner, codes_loaded, renderer
):
    from codes.tests.coding_fixtures import sign

    value = coding.add_site_code(
        actor=accessioner,
        case_id=drafted.pk,
        part_id=parts_of(drafted)[0].pk,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    sign(signer, drafted)
    client.force_login(accessioner)
    for url in (
        reverse("coding:site-add", args=[drafted.pk, parts_of(drafted)[1].pk]),
        reverse("coding:remove", args=[drafted.pk, value.pk]),
    ):
        response = client.get(url, follow=True)
        assert response.redirect_chain == [(page(drafted.pk), 302)]
        assert escape(coding.CLOSED) in response.content.decode()


def test_the_code_forms_and_the_remove_page_leave_an_access_record(
    client, drafted, signer, accessioner, codes_loaded
):
    from core.models import AccessKind

    part, draft = parts_of(drafted)[0], drafts_of(drafted)[0]
    value = coding.add_site_code(
        actor=accessioner,
        case_id=drafted.pk,
        part_id=part.pk,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    client.force_login(signer)
    for url in (
        reverse("coding:site-add", args=[drafted.pk, part.pk]),
        reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk]),
        reverse("coding:remove", args=[drafted.pk, value.pk]),
    ):
        noted = AccessRecord.objects.filter(
            account=signer,
            kind=AccessKind.RECORD,
            object_type="cases.case",
            object_id=str(drafted.pk),
        )
        before = noted.count()
        assert client.get(url).status_code == 200
        assert noted.count() == before + 1, url


def test_a_draft_saved_after_the_page_read_it_is_drawn_again_as_it_now_stands(
    client, drafted, signer, codes_loaded, monkeypatch
):
    """The draft moves between the page's reading and the change: the form shows the revision
    the refusal found, not the one the page read first."""
    from signout.diagnosis import save_diagnosis

    draft, part = drafts_of(drafted)[0], parts_of(drafted)[0]
    url = reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk])
    real = coding.add_diagnosis_code

    def saved_meanwhile(**kwargs):
        save_diagnosis(
            actor=signer,
            case_id=drafted.pk,
            diagnosis_id=draft.pk,
            expected_revision=1,
            parts=[part.pk],
            text="Compound melanocytic nevus, excised.",
        )
        return real(**kwargs)

    monkeypatch.setattr(coding, "add_diagnosis_code", saved_meanwhile)
    client.force_login(signer)
    chosen = str(concept(codes_loaded, "X-1").pk)
    stale = client.post(url, {"concept": chosen, "expected_revision": "1"})
    assert stale.status_code == 200
    assert stale.context["form"]["expected_revision"].value() == "2"
    assert stale.context["target"].revision == 2
    assert (
        stale.context["page_title"]
        == f"Code the diagnosis of {stale.context['target'].parts_phrase}"
    )
    assert b"Compound melanocytic nevus, excised." in stale.content
    monkeypatch.setattr(coding, "add_diagnosis_code", real)
    again = client.post(url, {"concept": chosen, "expected_revision": "2"})
    assert again.status_code == 302
    assert CodedValue.objects.get().diagnosis_revision == 2


def test_a_draft_removed_after_the_page_read_it_returns_to_the_coding_page(
    client, drafted, signer, codes_loaded, monkeypatch
):
    from signout.diagnosis import remove_diagnosis, save_diagnosis

    draft, part = drafts_of(drafted)[0], parts_of(drafted)[0]
    real = coding.add_diagnosis_code

    def moved_then_removed(**kwargs):
        save_diagnosis(
            actor=signer,
            case_id=drafted.pk,
            diagnosis_id=draft.pk,
            expected_revision=1,
            parts=[part.pk],
            text="Compound melanocytic nevus, excised.",
        )
        try:
            return real(**kwargs)
        finally:
            remove_diagnosis(
                actor=signer, case_id=drafted.pk, diagnosis_id=draft.pk, expected_revision=2
            )

    monkeypatch.setattr(coding, "add_diagnosis_code", moved_then_removed)
    client.force_login(signer)
    response = client.post(
        reverse("coding:diagnosis-add", args=[drafted.pk, draft.pk]),
        {"concept": str(concept(codes_loaded, "X-1").pk), "expected_revision": "1"},
    )
    assert response.status_code == 302 and response.url == page(drafted.pk)
    assert not CodedValue.objects.exists()
    shown = [str(message) for message in client.get(page(drafted.pk)).context["messages"]]
    assert coding.DRAFT_REMOVED in shown
