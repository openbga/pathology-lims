"""A colleague commits after the case facts but before the rest of a reading is collected."""

import pytest
from django.db import transaction

from histology import microtomy_views, staining_views
from histology.microtomy import prepare_from_part
from histology.services import add_blocks
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, cut, hold, reject

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "route", ["reject", "send-back", "cut-again", "cut", "prepare", "cut-case"]
)
@pytest.mark.parametrize("method", ["get", "invalid-post"])
def test_one_snapshot_even_when_a_colleague_commits_in_the_middle_of_the_read(
    client,
    supervisor,
    case,
    parts,
    blocks,
    slide,
    he,
    request,
    monkeypatch,
    route,
    method,
):
    if route == "send-back":
        request.getfixturevalue("ready")
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = {
        "cut": [blocks[0].pk],
        "prepare": [parts[0].pk],
        "cut-case": [],
        "reject": [slide.pk],
        "cut-again": [slide.pk],
        "send-back": [],
    }[route]
    address = url(route, case.pk, *target)
    client.force_login(supervisor)
    before = client.get(address)
    data = rendered_inputs(before.content.decode())
    invalid = {
        "cut": "count",
        "prepare": "count",
        "cut-case": "kind",
        "reject": "reason",
        "cut-again": "stain",
        "send-back": "reason",
    }[route]
    data[invalid] = ""
    views = microtomy_views if route in {"cut", "cut-case", "prepare"} else staining_views
    facts = views.case_facts
    commits = 0
    calls = 0

    @transaction.atomic
    def colleague():
        if route == "send-back":
            hold(supervisor, case)
        elif route == "reject":
            reject(supervisor, case, slide)
        else:
            rename(supervisor, he, "New example label")
            if route == "cut-case":
                add_blocks(
                    actor=supervisor,
                    case_id=case.pk,
                    part_id=parts[0].pk,
                    first_number=3,
                    blocks=["New synthetic block"],
                )
            elif route == "prepare":
                prepare_from_part(
                    actor=supervisor,
                    case_id=case.pk,
                    part_id=parts[0].pk,
                    kind="touch",
                    first=1,
                    count=1,
                    stain=he.pk,
                )
            else:
                cut(supervisor, case, blocks[0], 2, he)

    def interleave(*args, **kwargs):
        nonlocal calls, commits
        value = facts(*args, **kwargs)
        calls += 1
        if calls == (1 if method == "get" else 2):
            commit_elsewhere(colleague)
            commits += 1
        return value

    monkeypatch.setattr(views, "case_facts", interleave)
    page = client.get(address) if method == "get" else client.post(address, data)
    assert page.status_code == 200 and commits == 1
    current = rendered_inputs(page.content.decode())
    if route == "reject":
        assert not page.context["target"].rejected and button(page, "Reject slide")
        assert current["expected_revision"] == data["expected_revision"]
        assert client.get(address).status_code == 302
    elif route == "send-back":
        assert page.context["case"].status == "ready_for_review" and current["seen_handoffs"] == "0"
        assert button(page, "Send back to histology") and client.get(address).status_code == 302
    else:
        assert f'value="{he.pk}.1"' in page.content.decode()
        assert f'value="{he.pk}.2"' not in page.content.decode()
        after = client.get(address)
        assert f'value="{he.pk}.2"' in after.content.decode()
        if route == "cut-case":
            assert [r.code for r in page.context["counts"]] == ["A2"]
            assert [r.code for r in after.context["counts"]] == ["A2", "A3"]
        else:
            assert current["first"] == data["first"]
            assert int(rendered_inputs(after.content.decode())["first"]) == int(data["first"]) + 1
