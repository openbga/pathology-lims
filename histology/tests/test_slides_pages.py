"""The microtomy pages: who may open them, the queue, the slides page and the cutting forms."""

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from catalog.models import Priority
from core.models import AccessKind, AccessRecord, AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

STAFF = ["accessioner", "histotechnologist", "billing", "pathologist", "assistant", "supervisor"]
CUTTERS = ["histotechnologist", "supervisor"]
NON_CUTTERS = ["accessioner", "billing", "pathologist", "assistant"]


@pytest.fixture
def users(accessioner, histotechnologist, billing, pathologist, assistant, supervisor):
    return {
        "accessioner": accessioner,
        "histotechnologist": histotechnologist,
        "billing": billing,
        "pathologist": pathologist,
        "assistant": assistant,
        "supervisor": supervisor,
    }


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def gross(assistant, case, part, notes):
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=notes,
    )
    return list(Block.objects.filter(part=part).order_by("number"))


def cut_post(first="1", count="1", kind="unstained"):
    return {"first": first, "count": count, "kind": kind}


def case_post(rows, kind="unstained"):
    data = {"kind": kind, "cut-TOTAL_FORMS": str(len(rows)), "cut-INITIAL_FORMS": str(len(rows))}
    for index, (block, first, count) in enumerate(rows):
        data[f"cut-{index}-block"] = str(block)
        data[f"cut-{index}-first"] = str(first)
        data[f"cut-{index}-count"] = str(count)
    return data


def form_urls(case, part, block):
    return {
        "cut": reverse("histology:cut", args=[case.pk, block.pk]),
        "prepare": reverse("histology:prepare", args=[case.pk, part.pk]),
        "cut-case": reverse("histology:cut-case", args=[case.pk]),
    }


# --- Authorization ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", STAFF)
def test_every_staff_role_reads_the_queue_and_the_slides_page(client, users, case, grossed, name):
    client.force_login(users[name])
    assert client.get(reverse("histology:microtomy")).status_code == 200
    page = client.get(reverse("histology:slides", args=[case.pk]))
    assert page.status_code == 200 and case.number in page.content.decode()


def test_portal_and_roleless_accounts_are_refused(client, make_user, clinic, case, parts, blocks):
    urls = form_urls(case, parts[0], blocks[0])
    for user in (make_user("portal", client=clinic), make_user("no-roles")):
        client.force_login(user)
        assert client.get(reverse("histology:microtomy")).status_code in (403, 404)
        assert client.get(reverse("histology:slides", args=[case.pk])).status_code in (403, 404)
        for url in urls.values():
            assert client.get(url).status_code in (403, 404)
            assert client.post(url, {}).status_code in (403, 404)
    assert not Slide.objects.exists()


def test_anonymous_visitors_are_sent_to_sign_in(client, case, parts, blocks):
    for url in (
        reverse("histology:microtomy"),
        reverse("histology:slides", args=[case.pk]),
        *form_urls(case, parts[0], blocks[0]).values(),
    ):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"]


@pytest.mark.parametrize("name", NON_CUTTERS)
def test_forms_are_refused_to_other_roles(client, users, case, parts, blocks, name):
    client.force_login(users[name])
    urls = form_urls(case, parts[0], blocks[0])
    for url in urls.values():
        assert client.get(url).status_code == 403
    assert client.post(urls["cut"], cut_post()).status_code == 403
    assert client.post(urls["prepare"], cut_post(kind="touch")).status_code == 403
    assert client.post(urls["cut-case"], case_post([(blocks[0].pk, 1, 1)])).status_code == 403
    assert not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()


@pytest.mark.parametrize("name", CUTTERS)
def test_forms_open_for_histotechnologists_and_supervisors(
    client, users, case, parts, blocks, name
):
    client.force_login(users[name])
    for url in form_urls(case, parts[0], blocks[0]).values():
        assert client.get(url).status_code == 200


@pytest.mark.parametrize("name", STAFF)
def test_slides_page_offers_cutting_only_to_cutters(client, users, case, grossed, name):
    client.force_login(users[name])
    body = client.get(reverse("histology:slides", args=[case.pk])).content.decode()
    link = reverse("histology:cut-case", args=[case.pk])
    assert (link in body) is (name in CUTTERS)


# --- Patient information ------------------------------------------------------------------------


@pytest.mark.parametrize("name", STAFF)
def test_queue_and_slides_page_never_name_the_patient(client, users, case, grossed, patient, name):
    client.force_login(users[name])
    for url in (reverse("histology:microtomy"), reverse("histology:slides", args=[case.pk])):
        body = client.get(url).content.decode()
        assert case.number in body
        assert "Zzcasefamily" not in body and "Qqcasegiven" not in body
        assert patient.number not in body


@pytest.mark.parametrize("name", CUTTERS)
def test_form_pages_never_name_the_patient(client, users, case, parts, blocks, patient, name):
    client.force_login(users[name])
    for url in form_urls(case, parts[0], blocks[0]).values():
        body = client.get(url).content.decode()
        assert "Zzcasefamily" not in body and "Qqcasegiven" not in body
        assert patient.number not in body


def test_opening_the_slides_page_is_noted(client, histotechnologist, case, grossed):
    client.force_login(histotechnologist)
    assert not AccessRecord.objects.filter(kind=AccessKind.RECORD).exists()
    client.get(reverse("histology:slides", args=[case.pk]))
    record = AccessRecord.objects.get(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    )
    assert record.account_id == histotechnologist.pk


# --- The right record ---------------------------------------------------------------------------


def test_block_or_part_of_another_case_is_not_found(
    client, assistant, histotechnologist, accessioner, accession_args, case, parts, blocks
):
    other = accession_case(actor=accessioner, **accession_args())
    foreign_part = other.parts.get()
    foreign_block = gross(assistant, other, foreign_part, ["Foreign"])[0]
    client.force_login(histotechnologist)
    before = (Slide.objects.count(), AuditEvent.objects.count())
    cut_url = reverse("histology:cut", args=[case.pk, foreign_block.pk])
    prepare_url = reverse("histology:prepare", args=[case.pk, foreign_part.pk])
    assert client.get(cut_url).status_code == 404
    assert client.post(cut_url, cut_post()).status_code == 404
    assert client.get(prepare_url).status_code == 404
    assert client.post(prepare_url, cut_post(kind="touch")).status_code == 404
    assert (Slide.objects.count(), AuditEvent.objects.count()) == before


def test_nonexistent_records_are_not_found(client, histotechnologist, case, parts, blocks):
    client.force_login(histotechnologist)
    for url in (
        reverse("histology:slides", args=[10**9]),
        reverse("histology:cut-case", args=[10**9]),
        reverse("histology:cut", args=[case.pk, 10**9]),
        reverse("histology:prepare", args=[case.pk, 10**9]),
    ):
        assert client.get(url).status_code == 404


def test_a_withdrawn_blocks_cut_page_redirects(client, histotechnologist, assistant, case, blocks):
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=blocks[1].pk, expected_revision=1, reason="x"
    )
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[1].pk])
    assert client.get(url).status_code == 302
    # A form posted for a withdrawn block is drawn retired: the entries kept, no button.
    answer = client.post(url, cut_post())
    assert answer.status_code == 200 and answer.context["retired"]
    assert "was withdrawn by" in answer.content.decode()
    assert ">Record slides</button>" not in answer.content.decode()
    assert not Slide.objects.exists()


def test_the_cut_case_page_lists_only_blocks_without_slides(
    client, histotechnologist, assistant, case, parts, blocks
):
    b_blocks = gross(assistant, case, parts[1], ["One", "Two"])
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=b_blocks[1].pk, expected_revision=1, reason="x"
    )
    client.force_login(histotechnologist)
    page = client.get(reverse("histology:cut-case", args=[case.pk]))
    # The rows the form offers (the page help elsewhere on the page names blocks as examples).
    rows = [row.code for row in page.context["counts"].forms]
    assert rows == ["A2", "B1"]


def test_the_cut_case_page_redirects_when_every_block_has_slides(
    client, histotechnologist, case, blocks
):
    cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1), Cut(blocks[1].pk, 1, 1)],
        kind="unstained",
    )
    client.force_login(histotechnologist)
    assert client.get(reverse("histology:cut-case", args=[case.pk])).status_code == 302


# --- The forms ----------------------------------------------------------------------------------


def test_cut_form_records_slides_and_shows_them(client, histotechnologist, case, blocks):
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    answer = client.post(url, cut_post(count="2"))
    assert answer.status_code == 302 and answer["Location"] == reverse(
        "histology:slides", args=[case.pk]
    )
    assert list(Slide.objects.values_list("number", flat=True).order_by("number")) == [1, 2]
    page = client.get(answer["Location"]).content.decode()
    assert "A1-1" in page and "A1-2" in page
    assert AuditEvent.objects.filter(action="slide.cut", actor=histotechnologist).count() == 2


def test_cut_post_with_a_stale_first_is_refused_and_redrawn(
    client, histotechnologist, supervisor, case, blocks
):
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    cut_slides(actor=supervisor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 2)], kind="unstained")
    answer = client.post(url, cut_post(first="1", count="1"))
    body = answer.content.decode()
    assert answer.status_code == 200
    assert "nothing was saved" in body.lower() or "meanwhile" in body
    assert "A1-3" in body  # the note: numbered from A1-3 on
    hidden = re.search(r"<input[^>]*name=\"first\"[^>]*>", body).group(0)
    assert 'value="3"' in hidden
    assert Slide.objects.count() == 2


def test_cut_post_invalid_input_is_shown_again(client, histotechnologist, case, blocks):
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    for data in (cut_post(count="0"), cut_post(count="51"), cut_post(kind="touch"), {}):
        assert client.post(url, data).status_code == 200
    assert client.post(url, cut_post(kind="initial")).status_code == 200  # stain pending
    assert not Slide.objects.exists()


def test_prepare_form_refuses_for_want_of_a_stain(client, histotechnologist, case, parts):
    client.force_login(histotechnologist)
    url = reverse("histology:prepare", args=[case.pk, parts[0].pk])
    answer = client.post(url, cut_post(kind="touch"))
    assert answer.status_code == 200 and "Choose the stain" in answer.content.decode()
    assert client.post(url, cut_post(kind="unstained")).status_code == 200
    assert not Slide.objects.exists()


def test_cut_case_form_records_the_first_slides_of_several_blocks(
    client, histotechnologist, assistant, case, parts, blocks
):
    b_blocks = gross(assistant, case, parts[1], ["One"])
    client.force_login(histotechnologist)
    rows = [(blocks[0].pk, 1, 2), (blocks[1].pk, 1, 0), (b_blocks[0].pk, 1, 1)]
    answer = client.post(reverse("histology:cut-case", args=[case.pk]), case_post(rows))
    assert answer.status_code == 302
    assert Slide.objects.count() == 3 and not Slide.objects.filter(block=blocks[1]).exists()


def test_cut_case_post_naming_a_block_of_another_case_saves_nothing(
    client, histotechnologist, assistant, accessioner, accession_args, case, blocks
):
    other = accession_case(actor=accessioner, **accession_args())
    foreign = gross(assistant, other, other.parts.get(), ["Foreign"])[0]
    client.force_login(histotechnologist)
    rows = [(blocks[0].pk, 1, 1), (foreign.pk, 1, 1)]
    answer = client.post(reverse("histology:cut-case", args=[case.pk]), case_post(rows))
    assert answer.status_code == 200
    assert not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()


def test_cut_case_post_with_a_stale_first_saves_nothing(
    client, histotechnologist, supervisor, case, blocks
):
    cut_slides(actor=supervisor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained")
    client.force_login(histotechnologist)
    rows = [(blocks[0].pk, 1, 1), (blocks[1].pk, 1, 1)]
    answer = client.post(reverse("histology:cut-case", args=[case.pk]), case_post(rows))
    # A1 was cut meanwhile: it is left out and named, A2 is kept with its count.
    text = answer.content.decode()
    assert answer.status_code == 200 and "were withdrawn meanwhile: A1." in text
    assert [row.code for row in answer.context["counts"]] == ["A2"]
    assert Slide.objects.count() == 1


# --- The queue ----------------------------------------------------------------------------------


def test_queue_lists_unwithdrawn_blocks_without_slides_in_order(
    client, histotechnologist, assistant, accessioner, accession_args, case, parts, blocks
):
    urgent_priority = Priority.objects.create(code="URGENT", name="Urgent", position=1)
    now = timezone.now()

    def received(**changes):
        return accession_args(collected_on=(now - timedelta(days=1)).date(), **changes)

    older = accession_case(actor=accessioner, **received(received_at=now - timedelta(hours=9)))
    newer = accession_case(actor=accessioner, **received(received_at=now - timedelta(hours=2)))
    urgent = accession_case(
        actor=accessioner,
        **received(received_at=now - timedelta(minutes=5), priority=urgent_priority),
    )
    gross(assistant, case, parts[1], ["B one"])
    older_blocks = gross(assistant, older, older.parts.get(), ["x", "y"])
    newer_blocks = gross(assistant, newer, newer.parts.get(), ["x", "y"])
    gross(assistant, urgent, urgent.parts.get(), ["x"])
    cut_slides(
        actor=histotechnologist,
        case_id=older.pk,
        cuts=[Cut(older_blocks[0].pk, 1, 1)],
        kind="unstained",
    )
    withdraw_block(
        actor=assistant,
        case_id=newer.pk,
        block_id=newer_blocks[1].pk,
        expected_revision=1,
        reason="x",
    )
    client.force_login(histotechnologist)
    body = client.get(reverse("histology:microtomy")).content.decode()
    assert f"{older.number}-A1" not in body
    assert f"{newer.number}-A2" not in body
    expected = [
        f"{urgent.number}-A1",
        f"{older.number}-A2",
        f"{newer.number}-A1",
        f"{case.number}-A1",
        f"{case.number}-A2",
        f"{case.number}-B1",
    ]
    for label in expected:
        assert label in body, label
    assert sorted(expected, key=body.index) == expected


def test_queue_drops_a_block_once_it_has_slides(client, histotechnologist, case, blocks):
    client.force_login(histotechnologist)
    url = reverse("histology:microtomy")
    assert f"{case.number}-A1" in client.get(url).content.decode()
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )
    body = client.get(url).content.decode()
    assert f"{case.number}-A1" not in body and f"{case.number}-A2" in body


def test_queue_query_count_does_not_grow_with_blocks(
    client, histotechnologist, assistant, case, parts
):
    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(reverse("histology:microtomy")).status_code == 200
        return len(queries)

    client.force_login(histotechnologist)
    gross(assistant, case, parts[0], [f"n{i}" for i in range(5)])
    few = count()
    gross(assistant, case, parts[1], [f"n{i}" for i in range(25)])
    many = count()
    assert Block.objects.count() == 30
    assert many <= few
    assert many <= 25
