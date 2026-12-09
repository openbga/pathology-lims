"""The microtomy pages: queue, a case's slides page, and the cutting forms."""

from django.urls import reverse

from histology.models import Block, Slide


def test_microtomy_pages_draw_and_cut(client, histotechnologist, case, parts, grossed):
    blocks = list(Block.objects.filter(part=parts[0]).order_by("number"))
    client.force_login(histotechnologist)
    queue = client.get(reverse("histology:microtomy"))
    assert queue.status_code == 200
    assert f"{case.number}-A1".encode() in queue.content
    page = client.get(reverse("histology:slides", args=[case.pk]))
    assert page.status_code == 200
    assert client.get(reverse("histology:cut", args=[case.pk, blocks[0].pk])).status_code == 200
    assert client.get(reverse("histology:prepare", args=[case.pk, parts[0].pk])).status_code == 200
    form = client.get(reverse("histology:cut-case", args=[case.pk]))
    assert form.status_code == 200 and b"Block A2" in form.content
    answer = client.post(
        reverse("histology:cut", args=[case.pk, blocks[0].pk]),
        {"first": "1", "count": "2", "kind": "unstained"},
    )
    assert answer.status_code == 302
    answer = client.post(
        reverse("histology:cut-case", args=[case.pk]),
        {
            "kind": "unstained",
            "cut-TOTAL_FORMS": "1",
            "cut-INITIAL_FORMS": "1",
            "cut-0-block": str(blocks[1].pk),
            "cut-0-first": "1",
            "cut-0-count": "1",
        },
    )
    assert answer.status_code == 302, answer.content.decode()[:2000]
    assert Slide.objects.count() == 3
    queue = client.get(reverse("histology:microtomy"))
    assert f"{case.number}-A1".encode() not in queue.content
    stale = client.post(
        reverse("histology:cut", args=[case.pk, blocks[0].pk]),
        {"first": "1", "count": "1", "kind": "unstained"},
    )
    assert stale.status_code == 200 and b"meanwhile" in stale.content
    assert Slide.objects.count() == 3
