"""Bench pages distinguish a requisition hold from the permanent rejection of a part."""

import pytest
from django.urls import reverse

from catalog.services import create_reason
from core.models import AccessKind, AccessRecord
from histology.models import Block, Grossing, Slide
from histology.tests.test_pages import gross_post
from histology.tests.test_staining_services import cut, reject, stain
from requisitions.tests.helpers import decided, gross, raised
from snippets.models import Scope, Target
from snippets.services import create_snippet

pytestmark = pytest.mark.django_db


@pytest.fixture
def reason(supervisor):
    return create_reason(actor=supervisor, code="BENCH-HOLD", name="Container issue")


@pytest.fixture
def shared_gross_snippet(supervisor):
    return create_snippet(
        supervisor,
        scope=Scope.SHARED,
        target=Target.GROSS,
        code="BENCH-NOTE",
        text="Reusable bench wording.",
    )


def _assert_no_snippet_controls(response):
    assert response.context["gross_snippets"] == {}
    assert b"data-snippet-insert" not in response.content
    assert b"data-snippet-code" not in response.content
    assert b"Reusable bench wording." not in response.content


@pytest.mark.usefixtures("shared_gross_snippet")
def test_grossing_hold_applies_to_its_own_part_and_reopens_after_decision(
    client, assistant, accessioner, case, parts, reason
):
    held, other = parts
    gross(assistant, other, ["Existing block"])
    issue = raised(accessioner, case, reason, held)
    client.force_login(assistant)

    queue = client.get(reverse("histology:queue"))
    assert b"Requisition hold" in queue.content
    assert queue.context["page_obj"][0]["to_gross"] == 1
    address = reverse("histology:case", args=[case.pk])
    bench = client.get(address)
    gross_url = reverse("histology:gross", args=[case.pk, held.pk])
    blocks_url = reverse("histology:blocks", args=[case.pk, other.pk])
    assert f'href="{gross_url}"'.encode() not in bench.content
    assert f'href="{blocks_url}"'.encode() in bench.content
    assert b"#requisition-deficiencies" in bench.content
    assert b"Internal intake note" not in bench.content
    direct = client.get(gross_url)
    assert direct.context["blocked"]
    _assert_no_snippet_controls(direct)
    refused = client.post(gross_url, gross_post(held, "Example section"))
    assert refused.context["blocked"]
    _assert_no_snippet_controls(refused)
    assert refused.context["formset"].forms[0]["content_note"].value() == "Example section"
    assert not Grossing.objects.filter(part=held).exists()

    case_hold = raised(accessioner, case, reason)
    bench = client.get(address)
    assert f'href="{blocks_url}"'.encode() not in bench.content
    refused = client.post(blocks_url, gross_post(other, "Example block", first_number="2"))
    assert refused.context["blocked"]
    assert Block.objects.filter(part=other).count() == 1
    correction = client.get(reverse("histology:correct", args=[case.pk, other.pk]))
    assert not correction.context["blocked"]
    assert correction.context["gross_snippets"] == {"BENCH-NOTE": "Reusable bench wording."}
    decided(accessioner, case_hold)
    assert not client.get(blocks_url).context["blocked"]
    assert client.get(gross_url).context["blocked"]
    decided(accessioner, issue)
    reopened = client.get(gross_url)
    assert reopened.context["gross_snippets"] == {"BENCH-NOTE": "Reusable bench wording."}
    assert client.post(gross_url, gross_post(held, "Example section")).status_code == 302
    assert Grossing.objects.filter(part=held).exists()


@pytest.mark.usefixtures("shared_gross_snippet")
def test_rejected_part_keeps_histology_facts_and_refuses_direct_work(
    client, assistant, accessioner, histotechnologist, case, parts, grossed, reason, he
):
    first, second = parts
    a1, a2 = Block.objects.filter(part=first).order_by("number")
    pending, stained, recut = cut(histotechnologist, case, a1, count=3)
    stain(histotechnologist, case, stained)
    reject(histotechnologist, case, recut)
    gross(assistant, second, ["Remaining worked block", "Remaining uncut block"])
    b1, b2 = Block.objects.filter(part=second).order_by("number")
    live, live_stained = cut(histotechnologist, case, b1, count=2)
    stain(histotechnologist, case, live_stained)

    def url(name, pk=None):
        return reverse(f"histology:{name}", args=[case.pk] if pk is None else [case.pk, pk])

    client.force_login(histotechnologist)
    before = client.get(url("cut-case"))
    assert [row["block"].value() for row in before.context["counts"]] == [a2.pk, b2.pk]
    issue = raised(accessioner, case, reason, first)
    decided(accessioner, issue, "reject", reviewed_material=True)
    after = client.get(url("slides"))
    assert [block.pk for block in after.context["uncut"]] == [b2.pk]
    assert b"No slides recorded" in after.content
    for kind, target in (
        ("prepare", first),
        ("cut", a2),
        ("cut-again", recut),
        ("reject", pending),
    ):
        address = url(kind, target.pk)
        assert client.get(address).context["retired"], kind
        assert client.post(address, {}).context["retired"], kind
        assert f'href="{address}"'.encode() not in after.content

    after = client.get(url("staining-case"))
    assert after.context["to_stain"][0].pk == live.pk
    assert after.context["to_check"][0].pk == live_stained.pk
    assert len(after.context["expected"]) == 2
    assert len(after.context["slides"]) == 5
    assert (
        b"Recut stopped after part rejection" in client.get(reverse("histology:rejected")).content
    )
    assert b"A2" not in after.content
    assert b"B2" in after.content
    assert b"#requisition-deficiencies" in after.content
    assert AccessRecord.objects.filter(kind=AccessKind.RECORD, account=histotechnologist).exists()

    batch = {
        "kind": "initial",
        "stain": f"{he.pk}.1",
        "cut-TOTAL_FORMS": 2,
        "cut-INITIAL_FORMS": 2,
        "cut-0-block": a2.pk,
        "cut-0-first": 1,
        "cut-0-count": 1,
        "cut-1-block": b2.pk,
        "cut-1-first": 1,
        "cut-1-count": 2,
    }
    refused = client.post(url("cut-case"), batch)
    assert b"specimen parts were rejected: A2" in refused.content
    [row] = list(refused.context["counts"])
    assert row["block"].value() == str(b2.pk) and row["count"].value() == "2"
    assert not Slide.objects.filter(block=b2).exists()

    for name, prefix, one, two, field in (
        ("stained", "stained-slides", pending, live, "stained_at"),
        ("checked", "checked-slides", stained, live_stained, "checked_at"),
    ):
        refused = client.post(url(name), {prefix: [one.pk, two.pk]})
        assert b"A rejected part takes no new work." in refused.content
        two.refresh_from_db()
        assert getattr(two, field) is None
    assert (
        b"A rejected part takes no new work."
        in client.post(url("scan"), {"identifier": "A1-2"}).content
    )

    client.force_login(assistant)
    for name, target in (
        ("withdraw", a2),
        ("blocks", first),
        ("correct", first),
        ("photographs", first),
    ):
        address = url(name, target.pk)
        direct = client.get(address)
        assert direct.context["blocked"], name
        refused = client.post(address, {})
        assert refused.context["blocked"], name
        if name == "correct":
            _assert_no_snippet_controls(direct)
            _assert_no_snippet_controls(refused)

    typed = gross_post(
        first,
        description="Example wording kept for review.",
        expected_revision=grossed.revision,
        reason="Example correction.",
    )
    refused = client.post(url("correct", first.pk), typed)
    assert refused.context["blocked"]
    assert refused.context["form"]["description"].value() == typed["description"]
    assert refused.context["form"]["reason"].value() == typed["reason"]
    _assert_no_snippet_controls(refused)
    grossed.refresh_from_db()
    assert grossed.revision == 1
    bench = client.get(url("case"))
    assert b"Bisected" in bench.content
    assert f'href="{url("withdraw", a2.pk)}"'.encode() not in bench.content
    assert f'href="{url("photographs", first.pk)}"'.encode() not in bench.content
    assert not Block.objects.exclude(withdrawn_at=None).exists()

    client.force_login(histotechnologist)
    assert client.get(url("withdraw", a2.pk)).status_code == 403
    client.force_login(assistant)
    assert client.get(url("prepare", first.pk)).status_code == 403


@pytest.mark.usefixtures("shared_gross_snippet")
def test_rejection_before_grossing_leaves_only_a_remaining_part_in_the_queue(
    client, assistant, accessioner, case, parts, reason
):
    first, second = parts
    decided(accessioner, raised(accessioner, case, reason, first), "reject")
    client.force_login(assistant)

    queue = client.get(reverse("histology:queue"))
    [row] = list(queue.context["page_obj"])
    assert (row["part_count"], row["remaining_parts"], row["to_gross"]) == (2, 1, 1)
    assert b"1 of 1" in queue.content
    gross(assistant, second)
    page = client.get(reverse("histology:case", args=[case.pk]))
    main = page.content.partition(b"<main")[2].partition(b"</main>")[0]
    assert b"Part rejected" in main
    assert b"No remaining parts to gross" in main
    assert b"Not grossed" not in main
    for action in ("gross", "blocks", "correct", "photographs"):
        direct = client.get(reverse(f"histology:{action}", args=[case.pk, first.pk]))
        assert direct.context["blocked"], action
        main = direct.content.partition(b"<main")[2].partition(b"</main>")[0]
        assert b"Work unavailable" in main and b"#requisition-deficiencies" in main
        assert b'class="vr-form' not in main, action
        if action in {"gross", "correct"}:
            _assert_no_snippet_controls(direct)
    review = client.get(reverse("signout:case", args=[case.pk]))
    assert review.context["uncovered"] == [review.context["work_parts"][1]["part"]]
    main = review.content.partition(b"<main")[2].partition(b"</main>")[0]
    assert f"{case.number}-A".encode() in main and b"Part rejected" in main
    assert b"Not grossed yet" not in main
