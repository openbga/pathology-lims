"""A hold leaves room to relabel. A rejection ends issuance for the entire part."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from core import access
from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block
from labels import services
from labels.models import LabelIssue
from labels.selectors import label_options
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, gross, raised

from .helpers import configure, selected
from .test_concurrency import waiting
from .test_pages import data_from

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("kind", "removed", "remaining"),
    [
        ("container", {"A"}, "B"),
        ("cassette", {"A1", "A2"}, "B1"),
        ("slide", {"A1-1", "A-1"}, "B1-1"),
    ],
)
def test_rejection_preserves_history_and_refuses_the_entire_stale_selection(
    client,
    renderer,
    case,
    grossed,
    parts,
    supervisor,
    histotechnologist,
    accessioner,
    he,
    reason,
    kind,
    removed,
    remaining,
):
    first, second = parts
    gross(supervisor, second, ["Synthetic material"])
    cuts = [Cut(pk, 1, 1) for pk in Block.objects.filter(number=1).values_list("pk", flat=True)]
    cut_slides(actor=histotechnologist, case_id=case.pk, cuts=cuts, kind="initial", stain=he.pk)
    prepare_from_part(
        actor=histotechnologist,
        case_id=case.pk,
        part_id=first.pk,
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    configure(supervisor, kind)
    issue = raised(accessioner, case, reason, first)
    # Staff may need both a first issue and a replacement while the part is on hold.
    client.force_login(histotechnologist)
    path = reverse("labels:print", args=[case.pk, kind])
    page = client.get(path)
    all_items = range(len(removed) + 1)
    assert client.post(path, data_from(page, *all_items))["Content-Type"] == "application/pdf"
    replacement = data_from(client.get(path), 0, reason="Replace a damaged label.")
    assert client.post(path, replacement)["Content-Type"] == "application/pdf"
    page = client.get(path)
    history = page.context["options"].history
    assert {row.identifier for row in history} == {
        f"{case.number}-{code}" for code in removed | {remaining}
    }
    assert history[0].ordinal == 2 and history[0].reason == replacement["reason"]
    stale = data_from(page, *all_items, reason="Check all labels again.")
    decided(accessioner, issue, "reject", reviewed_material=True)

    refused = client.post(path, stale)
    assert services.STALE.encode() in refused.content
    assert not refused.context["selected"]
    current = refused.context["options"]
    assert current.history == history
    (item,) = current.items
    assert item.identifier == f"{case.number}-{remaining}" and item.issued == 1
    assert LabelIssue.objects.count() == len(history)
    assert AuditEvent.objects.filter(action=services.REPRINTED).count() == 1
    fresh = data_from(refused, 0, reason="Replace the remaining label.")
    assert client.post(path, fresh)["Content-Type"] == "application/pdf"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rollback", [False, True])
def test_named_labels_wait_for_the_rejection_before_reading_a_name(
    renderer, supervisor, assistant, accessioner, case, parts, reason, rollback, monkeypatch
):
    configure(supervisor, include_name=True)
    issue = raised(accessioner, case, reason, parts[0])
    args = selected(assistant, case, all_items=True)
    if not rollback:
        monkeypatch.setattr(
            services, "_name", lambda pk: pytest.fail("Read the name after rejection")
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            decided(accessioner, issue, "reject")
            result = waiting(pool, services.issue_labels, **args)
            if rollback:
                transaction.set_rollback(True)
        if rollback:
            assert result.result(timeout=20).startswith(b"%PDF-")
            assert LabelIssue.objects.count() == 2
            assert len(access.noted(args["request"])) == 1
        else:
            with pytest.raises(ValidationError, match="labels changed"):
                result.result(timeout=20)
            assert not LabelIssue.objects.exists() and not access.noted(args["request"])
            assert not AuditEvent.objects.filter(action=services.ISSUED).exists()
            (remaining,) = label_options(assistant, case.pk, "container").items
            assert remaining.pk == parts[1].pk
