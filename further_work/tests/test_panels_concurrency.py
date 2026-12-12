"""Competing submissions see all or none of a panel on independent connections."""

import pytest
from django.core.exceptions import ValidationError

from cases.tests.issued import correct_part
from further_work import selectors, services
from further_work.models import Order, PanelOrder
from further_work.status import outstanding
from reports.models import ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import seen_by
from reports.tests.test_concurrency import race, reassigning, signing

from .test_domain import placement
from .test_panels import audits, marker_change, requested, revise
from .test_panels import panel as panel

pytestmark = pytest.mark.django_db(transaction=True)


def test_concurrent_exact_and_changed_retries_share_one_submission(slide_case, signer, panel):
    case, source = slide_case
    request = requested(case, source, signer, panel)

    def submit():
        return services.place_panel(**request)

    first, second = race([submit, submit])
    assert first[0] == second[0] == "ok"
    assert first[1] == second[1] == tuple(Order.objects.order_by("sequence"))
    assert audits().count() == 2 and PanelOrder.objects.count() == 1
    next_request = requested(case, source, signer, panel)
    different = next_request | {"reason": "A different reason."}
    results = race(
        [
            lambda: services.place_panel(**next_request),
            lambda: services.place_panel(**different),
        ]
    )
    assert sorted(state for state, _ in results) == ["ok", "refused"]
    assert audits().count() == Order.objects.count() == 4 and PanelOrder.objects.count() == 2


def test_panel_and_single_review_compete_for_the_same_history(slide_case, signer, panel):
    case, source = slide_case
    request = requested(case, source, signer, panel)
    single = placement(case, source, signer)
    together, alone = race(
        [lambda: services.place_panel(**request), lambda: services.place(**single)]
    )
    assert sorted((together[0], alone[0])) == ["ok", "refused"]
    assert audits().count() == outstanding().count() == (2 if together[0] == "ok" else 1)
    assert PanelOrder.objects.exists() == (together[0] == "ok")


def test_first_signature_and_panel_have_one_winner(slide_case, signer, panel, synthetic_pdf):
    case, source = slide_case
    request = requested(case, source, signer, panel)
    ordered, signed = race(
        [lambda: services.place_panel(**request), signing(signer, case, seen_by(signer, case))]
    )
    assert sorted((ordered[0], signed[0])) == ["ok", "refused"]
    assert ReportVersion.objects.exists() == (signed[0] == "ok")
    assert audits().count() == outstanding().count() == (2 if ordered[0] == "ok" else 0)
    assert PanelOrder.objects.exists() == (ordered[0] == "ok")


@pytest.mark.parametrize("change", ["marker", "panel", "procedure", "assignment"])
def test_competing_correction_or_retirement_never_changes_the_reviewed_roster(
    slide_case, signer, panel, supervisor, excision, pathologist, change
):
    case, source = slide_case
    request = requested(case, source, signer, panel)
    member = panel.members.first().stain_revision
    procedure_id = source.part.procedure_id

    def edit():
        if change == "marker":
            return marker_change(supervisor, member.stain, is_active=False)
        if change == "panel":
            return revise(supervisor, panel, is_active=False)
        if change == "procedure":
            return correct_part(
                actor=supervisor,
                case_id=case.pk,
                part_id=source.part_id,
                reason="Correct the example procedure.",
                procedure=excision,
            )
        return reassigning(supervisor, case, pathologist)()

    order, changed = race([lambda: services.place_panel(**request), edit])
    assert changed[0] == "ok"
    if order[0] == "ok":
        assert audits().count() == Order.objects.count() == 2
        first, _ = order[1]
        assert first.ordered_by == signer and first.stain_revision_id == member.pk
        assert first.panel_order.procedure_id == procedure_id
        assert selectors.detail(supervisor, case.pk, first.pk).panel.panel_revision_id == panel.pk
    else:
        assert not PanelOrder.objects.exists() and not audits().exists()
        assert not Order.objects.exists()
        if change != "assignment":
            with pytest.raises(ValidationError):
                services.place_panel(**request)
