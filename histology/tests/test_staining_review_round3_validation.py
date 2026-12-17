"""A colleague completes a step before the bound form finishes validating."""

import pytest

from histology import forms
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, cut, hold, reject

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["slide-cut", "sent-back", "slide-rejected"])
def test_invalid_form_retires_a_step_completed_before_the_redraw(
    client,
    monkeypatch,
    supervisor,
    pathologist,
    histotechnologist,
    case,
    ready,
    slide,
    blocks,
    he,
    change,
):
    if change == "slide-rejected":
        actor, address, form_type, label = (
            histotechnologist,
            url("reject", case.pk, slide.pk),
            forms.RejectForm,
            "Reject slide",
        )

        def colleague():
            reject(supervisor, case, slide)
    else:
        actor, address, form_type, label = (
            pathologist,
            url("send-back", case.pk),
            forms.SendBackForm,
            "Send back to histology",
        )

        def colleague():
            if change == "slide-cut":
                cut(supervisor, case, blocks[0], 2, he)
            else:
                hold(supervisor, case)

    client.force_login(actor)
    data = rendered_inputs(client.get(address).content.decode())
    data["reason"] = ""
    if change == "slide-rejected":
        data["to_cut_again"] = "yes"
    original = form_type.is_valid
    changed = False

    def validate(form):
        nonlocal changed
        if not changed:
            changed = True
            commit_elsewhere(colleague)
        return original(form)

    monkeypatch.setattr(form_type, "is_valid", validate)
    page = client.post(address, data)
    assert changed and page.status_code == 200
    assert page.context["form"]["reason"].errors
    assert not button(page, label)
    if change == "slide-rejected":
        assert page.context["target"].rejected
    else:
        assert page.context["case"].status == "in_histology"
