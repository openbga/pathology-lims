"""Operator guidance at overlapping limits and on replacement steps that can change availability."""

import re
from html import unescape

import pytest
from django.core.exceptions import ValidationError

from catalog.models import Stain
from catalog.selectors import current_revision
from core.models import AuditEvent
from histology import microtomy_views
from histology.microtomy import MAX_SLIDE_NUMBER, Cut, cut_slides
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import (
    after_refusal,
    button,
    cut,
    main_text,
    reject,
)
from histology.tests.test_staining_review_round4_number_limit import fill_source
from histology.tests.test_staining_review_round6_capacity_controls import ordinary
from histology.tests.test_staining_review_round6_capacity_pages import page_source
from histology.tests.test_staining_review_round6_catalog import restore

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def action_links(page):
    """Links in the workflow area whose visible label offers to cut a slide again."""
    body = page.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
    anchors = re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S)
    links = {}
    for href, html in anchors:
        label = " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())
        if re.fullmatch(r"cut .+ again", label, re.I):
            links[href] = label
    return links


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_an_integer_over_both_limits_gives_the_current_allowance(
    client, case, supervisor, parts, blocks, he, route
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 3)
    opened = client.get(address)
    # The native max=50 check is deliberately disabled on this HTML form. A bench user can
    # type 51 and send the entry to Django through the ordinary interface.
    assert re.search(r'<form\b[^>]*\bmethod="post"[^>]*\bnovalidate', opened.content.decode())
    data = rendered_inputs(opened.content.decode())
    changed_before = AuditEvent.objects.count()
    refusal = client.post(address, {**data, "count": "51"})
    assert refusal.status_code == 200 and button(refusal, action)
    assert rendered_inputs(refusal.content.decode())["count"] == "51"
    assert source.count() == MAX_SLIDE_NUMBER - 3 and AuditEvent.objects.count() == changed_before
    # Trying 50 still cannot save. The technician can record exactly three from this reading.
    second = client.post(address, {**data, "count": "50"})
    assert second.status_code == 200 and source.count() == MAX_SLIDE_NUMBER - 3
    assert client.post(address, {**data, "count": "3"}).status_code == 302
    assert source.count() == MAX_SLIDE_NUMBER
    message = " ".join(refusal.context["form"]["count"].errors)
    assert re.search(r"\b(?:3|three)\b", message, re.I), message


def test_block_offers_only_replacements_possible_with_the_current_catalog(
    client, case, supervisor, histotechnologist, blocks, pas
):
    block = blocks[0]
    stained = cut(histotechnologist, case, block, 1, pas)
    unstained = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(block.pk, 2, 1)],
        kind="unstained",
    )[0]
    for slide in (stained, unstained):
        reject(supervisor, case, slide, replace=True)
    client.force_login(histotechnologist)
    block_url = url("cut", case.pk, block.pk)
    stained_url = url("cut-again", case.pk, stained.pk)
    unstained_url = url("cut-again", case.pk, unstained.pk)
    opened = client.get(block_url)
    assert set(action_links(opened)) == {stained_url, unstained_url}
    shown = rendered_inputs(opened.content.decode())
    retire(supervisor, pas)
    assert not Stain.objects.filter(is_active=True).exists()
    pages = {"GET": client.get(block_url), "POST": client.post(block_url, {**shown, "count": ""})}
    for page in pages.values():
        assert page.status_code == 200
    # The two targets have different possibilities on these same records.
    unavailable = client.get(stained_url)
    assert not button(unavailable, "Record the slide") and "offers no stain" in main_text(
        unavailable
    )
    available = client.get(unstained_url)
    assert button(available, "Record the slide")
    assert (
        client.post(unstained_url, rendered_inputs(available.content.decode())).status_code == 302
    )
    assert Slide.objects.get(replaces=unstained).kind == "unstained"
    assert not Slide.objects.filter(replaces=stained).exists()
    restore(supervisor, pas)
    assert set(action_links(client.get(block_url))) == {stained_url}
    available = client.get(stained_url)
    assert button(available, "Record the slide")
    assert client.post(stained_url, rendered_inputs(available.content.decode())).status_code == 302
    assert Slide.objects.get(replaces=stained).stain_revision.stain_id == pas.pk
    offered = {method: set(action_links(page)) for method, page in pages.items()}
    assert all(links == {unstained_url} for links in offered.values()), offered


def test_cut_help_explains_when_waiting_slides_have_no_recut_link(
    client, case, supervisor, parts, blocks, he
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, "cut", 1)
    rejected = source.get(number=1)
    reject(supervisor, case, rejected, replace=True)
    recut_url = url("cut-again", case.pk, rejected.pk)
    assert recut_url in action_links(client.get(address))
    # A valid legacy source whose last physical number was taken by ordinary cutting.
    fill_source(
        parts[0], blocks[0], current_revision(he), supervisor, MAX_SLIDE_NUMBER, MAX_SLIDE_NUMBER
    )
    page = client.get(address)
    assert not button(page, action) and recut_url not in action_links(page)
    assert "cannot be cut again" in main_text(page)
    help_data = page.context["page_documentation"]
    entry = next(
        item["description"]
        for section in help_data["sections"]
        for item in section["items"]
        if item["label"] == "To cut again"
    )
    assert entry in unescape(page.content.decode())
    # A simple description of the warning is also valid. If the drawer promises a link
    # for every waiting slide, the full-source exception must be expressed with it.
    unconditional = re.search(r"\beach is a link\b", entry, re.I)
    exception = re.search(r"\b(number|capacity|full|unavailable|possible|can still)\b", entry, re.I)
    assert not unconditional or exception, entry


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_overflow_still_identifies_a_number_that_moved_after_the_refusal(
    client, monkeypatch, case, supervisor, parts, blocks, he, route
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 3)
    block = blocks[0] if route == "cut" else None
    reject(supervisor, case, source.get(number=1), replace=True)
    opened = rendered_inputs(client.get(address).content.decode())
    service = "cut_slides" if block else "prepare_from_part"
    with monkeypatch.context() as patch:
        after_refusal(
            patch,
            microtomy_views,
            service,
            lambda: ordinary(supervisor, case, block, parts[0], int(opened["first"]), he),
        )
        refused = client.post(address, {**opened, "count": "3"})
    assert refused.status_code == 200 and button(refused, action)
    fresh = rendered_inputs(refused.content.decode())
    assert int(fresh["first"]) == int(opened["first"]) + 1
    assert re.search(r"\b(?:1|one)\b", " ".join(refused.context["form"]["count"].errors), re.I)
    message = " ".join(refused.context["form"].non_field_errors())
    assert opened["first"] in message and fresh["first"] in message
    assert "changed while you were saving" not in message
    assert client.post(address, {**fresh, "count": "1"}).status_code == 302
    assert source.count() == MAX_SLIDE_NUMBER - 1


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_a_genuine_state_refusal_with_no_remaining_explanation_keeps_the_fallback(
    client, monkeypatch, case, supervisor, histotechnologist, parts, blocks, pas, route
):
    target = blocks[0] if route == "cut" else parts[0]
    address = url(route, case.pk, target.pk)
    client.force_login(histotechnologist)
    issued = rendered_inputs(client.get(address).content.decode())
    issued.update(count="1", stain=f"{pas.pk}.1")
    service = "cut_slides" if route == "cut" else "prepare_from_part"
    write = getattr(microtomy_views, service)
    calls = []

    def attempt(**kwargs):
        commit_elsewhere(lambda: retire(supervisor, pas))
        try:
            return write(**kwargs)
        except ValidationError as exc:
            calls.append(exc)
            commit_elsewhere(lambda: restore(supervisor, pas))
            raise

    with monkeypatch.context() as patch:
        patch.setattr(microtomy_views, service, attempt)
        retry = client.post(address, issued)
    assert len(calls) == 1 and retry.status_code == 200 and not Slide.objects.exists()
    assert list(pas.revisions.values_list("sequence", flat=True)) == [1]
    assert "changed while you were saving" in main_text(retry)
    assert not retry.context["form"]["count"].errors and not retry.context["form"]["stain"].errors
    fresh = rendered_inputs(retry.content.decode())
    assert (fresh["first"], fresh["stain"]) == (issued["first"], issued["stain"])
    assert client.post(address, fresh).status_code == 302
    assert Slide.objects.get().stain_revision.stain_id == pas.pk
