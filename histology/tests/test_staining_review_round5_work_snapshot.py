"""The new work claim, the status and the reason on a single Send back response."""

import pytest

from cases.status import status_of
from histology import staining_views
from histology.checking import histology_work
from histology.models import Grossing, SendBack
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import after_refusal, button, cut, main_text
from histology.tests.test_staining_review_round5_work_controls import correct

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("method", ["get", "invalid-post"])
def test_shown_work_claim_matches_the_status_when_work_commits_mid_read(
    client, case, ready, supervisor, pathologist, blocks, he, method, monkeypatch
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = rendered_inputs(client.get(address).content.decode())
    old = int(original["seen_work"])
    original["reason"] = ""
    calls = 0
    read_facts = staining_views.case_facts

    def interleave(*args, **kwargs):
        nonlocal calls
        facts = read_facts(*args, **kwargs)
        calls += 1
        if calls == (1 if method == "get" else 2):
            commit_elsewhere(lambda: cut(supervisor, case, blocks[0], 2, he))
        return facts

    monkeypatch.setattr(staining_views, "case_facts", interleave)
    page = client.get(address) if method == "get" else client.post(address, original)
    assert status_of(pathologist, case) == "in_histology" and histology_work(case.pk) > old
    assert page.context["case"].status == "ready_for_review" and button(
        page, "Send back to histology"
    )
    fields = rendered_inputs(page.content.decode())
    assert int(fields["seen_work"]) == old
    retired = client.post(address, {**fields, "reason": "Review example."})
    assert not button(retired, "Send back to histology")
    fields = rendered_inputs(retired.content.decode())
    assert not fields["seen_work"] and not fields["seen_handoffs"]
    assert not SendBack.objects.filter(case=case).exists()


def test_redraw_after_two_grossing_edits_carries_the_latest_work_and_saved_reason(
    client, case, ready, supervisor, pathologist, parts, monkeypatch
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = rendered_inputs(client.get(address).content.decode())
    gross = Grossing.objects.get(part=parts[0])
    initial_description = gross.description
    correct(supervisor, gross, "Example edit.")
    after_refusal(
        monkeypatch,
        staining_views,
        "send_back",
        lambda: correct(supervisor, gross, initial_description),
    )
    reason = "Review this example."
    page = client.post(address, {**original, "reason": reason})
    assert page.status_code == 200 and not SendBack.objects.filter(case=case).exists()
    assert "changed" in main_text(page) and button(page, "Send back to histology")
    assert page.context["form"]["reason"].value() == reason
    current = rendered_inputs(page.content.decode())
    assert int(current["seen_work"]) == histology_work(case.pk) > int(original["seen_work"])
    assert client.post(address, {**current, "reason": reason}).status_code == 302
    assert SendBack.objects.filter(case=case).count() == 1
