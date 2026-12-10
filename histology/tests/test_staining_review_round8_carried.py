"""First-cut redraws preserve block identities and say what happened to the blocks shown."""

import re

import pytest

from core.models import AuditEvent
from histology.models import Block, Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_review_slides_round1 as prior
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round3_redraw import button, cut
from histology.tests.test_staining_review_round6_batch_rows import opened

blocks = bench.blocks
demo_case = prior.demo_case
pytestmark = pytest.mark.django_db(transaction=True)


def rows(page):
    return {row.code: str(row["count"].value()) for row in page.context["counts"]}


def notices(page):
    return list(page.context["form"].non_field_errors())


def recorded():
    return Slide.objects.count(), AuditEvent.objects.filter(action="slide.cut").count()


@pytest.mark.parametrize("plain_remains", [False, True])
def test_redraw_names_a_colleagues_new_block_even_when_every_original_count_is_carried(
    client, histotechnologist, supervisor, case, parts, blocks, he, plain_remains
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-count"] = ["2", "7"]
    if not plain_remains:
        data["cut-1-count"] = ["4", "8"]
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Example cassette added after the form opened"],
    )
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A1": "0", "A2": "4" if plain_remains else "0", "A3": "0"}
    messages = notices(page)
    assert any("A1 (2, 7)" in message for message in messages)
    if not plain_remains:
        assert any("A2 (4, 8)" in message for message in messages)
    added = [message for message in messages if "A3" in message]
    assert added and all("A1" not in message and "A2" not in message for message in added), messages


@pytest.mark.parametrize("change", ["cut", "withdrawn"])
@pytest.mark.parametrize("carried", [True, False])
def test_redraw_identifies_a_previously_listed_block_that_can_no_longer_be_cut(
    client, histotechnologist, supervisor, case, blocks, he, change, carried
):
    address, data = opened(client, histotechnologist, case)
    if carried:
        data["cut-0-count"] = ["2", "7"]
    if change == "cut":
        cut(supervisor, case, blocks[0], 1, he)
    else:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=blocks[0].revision,
            reason="Synthetic cassette withdrawn.",
        )
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A2": "4"} and button(page, "Record slides")
    messages = notices(page)
    if carried:
        assert any("A1 (2, 7)" in message for message in messages)
    assert any(
        "A1" in message
        and re.search(r"withdrawn|already cut|slides were cut|no longer", message, re.I)
        for message in messages
    ), messages


def test_when_a_plain_block_is_withdrawn_redraw_does_not_say_the_other_counts_were_kept(
    client, histotechnologist, supervisor, case, blocks, he
):
    address, data = opened(client, histotechnologist, case)
    data["cut-1-count"] = ["4", "8"]
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=blocks[0].pk,
        expected_revision=blocks[0].revision,
        reason="Synthetic cassette withdrawn.",
    )
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A2": "0"}
    messages = notices(page)
    assert any("A1" in message and "withdrawn" in message for message in messages)
    assert any("A2 (4, 8)" in message for message in messages)
    assert not any("other rows are kept as you typed them" in message for message in messages), (
        messages
    )


@pytest.mark.parametrize("alias", ["01", "0001", "00001"])
def test_a_noncanonical_row_with_identifiable_fields_is_given_back_before_a_retry_can_save(
    client, histotechnologist, case, blocks, he, alias
):
    address, data = opened(client, histotechnologist, case)
    # Only the textual index is damaged. The full row still names A2 and asks for four slides.
    for field in ("block", "first", "count"):
        data[f"cut-{alias}-{field}"] = data.pop(f"cut-1-{field}")
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A1": "2", "A2": "0"}
    messages = notices(page)
    assert any("incomplete or out of date" in message for message in messages)
    if any("A2 (4)" in message for message in messages) and not any(
        "Not on the form" in message and "A2" in message for message in messages
    ):
        return
    reply = client.post(address, rendered_inputs(page.content.decode()))
    assert reply.status_code != 302 and recorded() == before, (
        messages,
        list(Slide.objects.order_by("number").values_list("block__number", "number")),
    )


@pytest.mark.parametrize("exists", [False, True])
def test_a_carried_row_accounts_for_an_unusable_identity_without_inventing_its_membership(
    client, histotechnologist, case, demo_case, blocks, he, exists
):
    address, data = opened(client, histotechnologist, case)
    # An existing block in a second synthetic case and a PK that no block has ever had.
    if exists:
        other = Block.objects.filter(part__case=demo_case).order_by("pk").first()
        identity = other.pk
    else:
        identity = Block.objects.latest("pk").pk + 1
        assert not Block.objects.filter(pk=identity).exists()
    data["cut-0-block"] = [str(blocks[0].pk), str(identity)]
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A1": "0", "A2": "4"}
    issues = notices(page)
    carried = next(message for message in issues if "A1" in message and "(2)" in message)
    if exists:
        # An unknown/other-case reference is enough; do not require the page to look up
        # any record outside this case or expose its label.
        assert re.search(r"another case|not (?:in|on) this case|unknown|no block", carried, re.I)
    else:
        assert "a block of another case" not in carried, carried


@pytest.mark.parametrize("replacement", ["", "malformed", None])
def test_active_form_distinguishes_missing_and_blank_counts_and_resets_only_the_carried_row(
    client, histotechnologist, case, blocks, he, replacement
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-first"] = ["1", "1"]
    if replacement is None:
        del data["cut-0-count"]
        expected = "no count"
    else:
        data["cut-0-count"] = replacement
        expected = replacement or "blank"
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert rows(page) == {"A1": "0", "A2": "4"}
    assert any(f"A1 ({expected})" in message for message in notices(page))
    assert not any("Not on the form" in message for message in notices(page))
    body = rendered_inputs(page.content.decode())
    body["cut-0-count"] = "2"
    assert client.post(address, body).status_code == 302
    assert [Slide.objects.filter(block=block).count() for block in blocks] == [2, 4]


def test_retired_form_names_both_carried_counts_without_prompting_for_unavailable_rows(
    client, histotechnologist, supervisor, case, blocks, he
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-count"] = ["2", "7"]
    data["cut-1-first"] = ["1", "1"]
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic cassette withdrawn.",
        )
    before = recorded()
    page = client.post(address, data)
    assert page.status_code == 200 and recorded() == before
    assert not rows(page) and not button(page, "Record slides")
    messages = notices(page)
    assert any("A1 (2, 7)" in message and "A2 (4)" in message for message in messages)
    assert not any("counts again" in message for message in messages)
    assert any("No block" in message for message in messages)
