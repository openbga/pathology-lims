"""Show current send-out availability without hiding ordinary bench work."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases import selectors as case_selectors
from core.models import AccessKind, AccessRecord
from custody.tests.helpers import move
from further_work import services as orders
from further_work.tests.test_domain import action, placement
from histology import staining_views
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from histology.selectors import case_slides
from histology.services import add_blocks
from histology.tests.test_dashboard import figures, listed
from histology.tests.test_staining_services import done, reject, stain
from processing.tests import helpers as processing
from processing.tests.conftest import other_block as other_block
from referrals import dispatch, returns
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from stain_runs.tests import helpers as runs
from stain_runs.tests.conftest import required_stain as required_stain
from stain_runs.tests.conftest import roster as roster
from stations import views
from stations.models import Scan
from stations.tests.helpers import start

from .test_pages import content, start_data, submit, token, url

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("matches", [True, False])
def test_send_after_verification_keeps_a_mismatch_but_retires_a_match(
    client, monkeypatch, case, material, supervisor, outside, matches
):
    user, block = supervisor, material.block
    client.force_login(user)
    path = url(case, "embedding", block)
    page = client.get(path)
    verify = views.services.verify

    def verify_and_send(**kwargs):
        result = verify(**kwargs)
        dispatch.send(**sending(user, case, outside, block))
        return result

    monkeypatch.setattr(views.services, "verify", verify_and_send)
    identifier = f"{case.number}-A1" if matches else f"{case.number}-A-1"
    result = submit(client, path, page, identifier)
    body = content(result)
    assert "Out on a send-out" in body
    assert "No slides recorded" not in body
    assert result.context["form"] is None
    assert outside.name not in body
    if matches:
        assert "Work changed" in body and "Verified at" not in body
        assert result.context["result"] is None
    else:
        assert "Mismatch" in body and identifier in body and "Work changed" not in body
    assert Scan.objects.get().outcome == ("matched" if matches else "mismatch")


def test_inventory_redraw_retains_rows_and_restores_the_prior_count(
    client, case, material, supervisor, outside, inside
):
    client.force_login(supervisor)
    path = url(case, "assembly")
    start(supervisor, case)
    counted = submit(client, path, client.get(path), f"{case.number}-A1-1")
    assert counted.context["assembly"].scanned == 1
    new_count = start_data(counted)
    old = client.get(path)
    sent = dispatch.send(**sending(supervisor, case, outside, material.slide))
    body = content(client.get(path))
    assert "Out on a send-out" in body and f"{case.number}-A1-1" in body
    assert f"{case.number}-A-1" in body and "No slides for review" not in body
    assert "Start new inventory" not in body and "Verify identifier" not in body
    assert "Out on a send-out" in content(client.post(path, new_count))
    assert "Out on a send-out" in content(submit(client, path, old, f"{case.number}-A-1"))
    returns.scan(**scanning(supervisor, sent, inside))
    resumed = client.get(path)
    assert resumed.context["assembly"].scanned == 1
    assert resumed.context["assembly"].inventory_id == counted.context["assembly"].inventory_id
    assert "Start new inventory" in content(resumed) and "Out on a send-out" not in content(resumed)


def test_custody_and_cut_forms_resume_only_for_available_items(
    client, case, material, supervisor, outside, inside, he
):
    client.force_login(supervisor)
    args = (case.pk, "block", material.uncut.pk)
    history = reverse("custody:history", args=args)
    handover = reverse("custody:handover", args=args)
    correct = reverse("custody:correct", args=args)
    cut = reverse("histology:cut", args=(case.pk, material.uncut.pk))
    sibling = reverse("histology:cut", args=(case.pk, material.block.pk))
    all_cuts = reverse("histology:cut-case", args=(case.pk,))
    handling = client.get(handover)
    assert token(handling)
    sent = dispatch.send(**sending(supervisor, case, outside, material.uncut))
    for path in (history, handover, correct, cut, all_cuts):
        body = content(client.get(path))
        assert "Out on a send-out" in body
        assert "Record its return" in body or "return before" in body
        assert 'name="token"' not in body and 'id="cut-form"' not in body
    assert "Record slides" in content(client.get(sibling))
    stale = client.post(handover, {"token": token(handling), "destination_id": inside.location_id})
    assert "Out on a send-out" in content(stale)
    stale = client.post(cut, {"first": 1, "count": 1, "kind": "initial", "stain": he.pk})
    assert "Out on a send-out" in content(stale)
    assert not Slide.objects.filter(block=material.uncut).exists()
    returns.scan(**scanning(supervisor, sent, inside))
    assert "Record handling" in content(client.get(history))
    assert "Correct handling</a>" not in content(client.get(history))
    assert "cannot be corrected here" in content(client.get(correct))
    assert "Record slides" in content(client.get(cut))
    move(supervisor, case, material.uncut, outside.location_revision.location)
    assert correct in content(client.get(history))


def test_parent_availability_blocks_checking_but_not_staining_or_sibling_work(
    client, case, material, supervisor, billing, outside, inside
):
    page = reverse("histology:staining-case", args=(case.pk,))
    direct = reverse("histology:reject", args=(case.pk, material.slide.pk))
    client.force_login(supervisor)
    sent = dispatch.send(**sending(supervisor, case, outside, material.block))
    response = client.get(page)
    assert "Source block out on a send-out" in content(response)
    assert {row.pk for row in response.context["to_stain"]} == {
        material.slide.pk,
        material.direct.pk,
    }
    assert client.get(direct).context["retired"] is False
    stain(supervisor, case, material.slide, material.direct)
    response = client.get(page)
    assert {row.pk for row in response.context["to_check"] if row.can_check} == {material.direct.pk}
    assert "Record checked" in content(response)
    check = reverse("histology:checked", args=(case.pk,))
    blocked = client.post(check, {"checked-slides": [material.slide.pk, material.direct.pk]})
    assert "Record its return before continuing" in content(blocked)
    assert not Slide.objects.filter(checked_at__isnull=False).exists()

    client.force_login(billing)
    assert client.get(direct).status_code == 403
    client.force_login(supervisor)
    reject(supervisor, case, material.slide)
    recut = reverse("histology:cut-again", args=(case.pk, material.slide.pk))
    assert recut not in content(client.get(page))
    assert "Source block out on a send-out" in content(client.get(recut))
    returns.scan(**scanning(supervisor, sent, inside))
    assert recut in content(client.get(page))
    assert "Record the slide" in content(client.get(recut))


def test_recut_link_uses_the_internal_order_parent_and_the_reader_role(
    client, slide_case, signer, histotechnologist, supervisor, billing, outside, inside
):
    case, source = slide_case
    order = orders.place(**placement(case, source, signer, source=f"slide:{source.pk}"))
    output = orders.produce(**action(histotechnologist, order, "produce")).slide
    reject(histotechnologist, case, output)
    detail = reverse("further_work:detail", args=(case.pk, order.pk))
    recut = reverse("histology:cut-again", args=(case.pk, output.pk))
    client.force_login(histotechnologist)
    assert recut in content(client.get(detail))
    sent = dispatch.send(**sending(supervisor, case, outside, source.block))
    blocked = content(client.get(detail))
    assert recut not in blocked and "Record its return before cutting" in blocked
    client.force_login(signer)
    assert reverse("further_work:cancel", args=(case.pk, order.pk)) in content(client.get(detail))
    returns.scan(**scanning(supervisor, sent, inside))
    client.force_login(histotechnologist)
    assert recut in content(client.get(detail))
    client.force_login(billing)
    assert recut not in content(client.get(detail))


def test_repeat_queue_keeps_outstanding_count_and_protects_the_direct_proposal(
    client, case, roster, supervisor, histotechnologist, outside, inside
):
    slide, sibling, _ = roster
    run = runs.start(supervisor, slide, sibling)
    runs.scan(supervisor, run, slide)
    runs.scan(supervisor, run, sibling)
    runs.close(supervisor, run, "missing")
    client.force_login(histotechnologist)
    repeat = reverse("stain_runs:repeat")
    start_url = reverse("stain_runs:start", query={"slide": slide.pk})
    sibling_url = reverse("stain_runs:start", query={"slide": sibling.pk})
    assert start_url in content(client.get(repeat))
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    body = content(client.get(repeat))
    assert start_url not in body and sibling_url in body and "Out on a send-out" in body
    direct = client.get(start_url)
    assert "Out on a send-out" in content(direct)
    assert not direct.context["form"]["slide_ids"].value()
    figure = figures(client.get(reverse("dashboard")))["slides_to_stain_again"]
    assert figure["count"] == listed(client, figure["url"]) == 2
    returns.scan(**scanning(supervisor, sent, inside))
    assert start_url in content(client.get(repeat))
    assert client.get(start_url).context["form"]["slide_ids"].value() == [slide.pk]


@pytest.mark.parametrize("app", ["processing", "stain_runs"])
def test_run_roster_and_confirmation_preserve_eligible_material(
    client, case, material, roster, supervisor, histotechnologist, outside, inside, app
):
    actor = histotechnologist
    client.force_login(actor)
    if app == "processing":
        run = processing
        item, sibling = material.block, material.uncut
        key, choice, lookup = "block_ids", "cassette", "processing-cassettes"
        fields = {"processor": "Example processor", "program": "Example program"}
    else:
        run = runs
        item, sibling, _ = roster
        key, choice, lookup = "slide_ids", "slide", "stain-run-slides"
        fields = {"stainer": "Example stainer"}
    start_url = reverse(f"{app}:start")
    reviewed = client.post(start_url, {**fields, key: [item.pk, sibling.pk]})
    assert reviewed.context["review"]
    initial = reviewed.context["form"].initial
    pk = run.start(actor, item, sibling)
    workspace = reverse(f"{app}:workspace", args=(pk,))
    before = client.get(workspace)
    missing = next(row for row in before.context["page"].rows if row.item.pk == item.pk)
    stale = client.get(workspace, {choice: missing.expected_id}).context["form"].initial

    sent = dispatch.send(**sending(supervisor, case, outside, item))
    edit = client.post(start_url, {**initial, "action": "edit"})
    assert edit.context["form"][key].value() == [sibling.pk]
    assert "Out on a send-out" in content(edit)
    assert item.pk not in {row.pk for row in edit.context["form"].fields[key].queryset}
    lookup_results = client.get(reverse("lookup", args=(lookup,)), {"q": case.number})
    assert str(item.pk) not in {str(row["value"]) for row in lookup_results.json()["results"]}
    page = client.post(workspace, {**stale, "identifier": missing.item.identifier})
    assert "Out on a send-out" in content(page)
    assert page.context["page"].expected == 2 and page.context["page"].missing == 2
    assert page.context["selected"].item.pk == sibling.pk
    if app == "processing":
        embed = reverse("processing:embed", args=(case.pk, item.pk))
        assert "Out on a send-out" in content(client.get(embed))
        assert client.get(embed).context["form"] is None
    returns.scan(**scanning(supervisor, sent, inside))
    page = client.get(workspace, {choice: missing.expected_id})
    assert page.context["selected"].item.pk == item.pk and page.context["form"] is not None


def test_no_processing_choices_when_every_cassette_is_out(
    client, case, material, supervisor, outside
):
    client.force_login(supervisor)
    path = reverse("processing:start")
    dispatch.send(**sending(supervisor, case, outside, material.block, material.uncut))
    assert "No eligible cassettes" in content(client.get(path))
    body = content(
        client.post(
            path,
            {"processor": "Example", "program": "Example", "block_ids": [material.uncut.pk]},
        )
    )
    assert "Out on a send-out" in body and "Review run" not in body


def test_whole_case_redraw_keeps_counts_for_available_siblings(
    client, case, material, supervisor, outside
):
    client.force_login(supervisor)
    away = material.uncut
    (available,) = add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Synthetic sibling"],
    )
    path = reverse("histology:cut-case", args=(case.pk,))
    page = client.get(path)
    assert [row["block"].value() for row in page.context["counts"].forms] == [
        away.pk,
        available.pk,
    ]
    dispatch.send(**sending(supervisor, case, outside, away))
    stale = client.post(
        path,
        {
            "kind": "unstained",
            "cut-TOTAL_FORMS": "2",
            "cut-INITIAL_FORMS": "2",
            "cut-0-block": str(away.pk),
            "cut-0-first": "1",
            "cut-0-count": "2",
            "cut-1-block": str(available.pk),
            "cut-1-first": "1",
            "cut-1-count": "3",
        },
    )
    assert "Out on a send-out" in content(stale)
    assert not Slide.objects.filter(block_id__in=[away.pk, available.pk]).exists()
    (offered,) = stale.context["counts"].forms
    assert offered["block"].value() == str(available.pk)
    assert offered["count"].value() == "3"


def test_paired_mismatch_keeps_the_observation_when_source_goes_out(
    client, monkeypatch, case, material, supervisor, outside
):
    client.force_login(supervisor)
    path = url(case, "microtomy", material.block)
    source = f"{case.number}-A1"
    confirmed = submit(client, path, client.get(path), source)
    ordinary = submit(client, path, confirmed, source)
    body = content(ordinary)
    assert "Mismatch" in body and "<strong>Expected</strong>" in body
    assert f"{source}-1" in body and ordinary.context["page"].confirmed

    verify = views.services.verify

    def verify_and_send(**kwargs):
        result = verify(**kwargs)
        assert result.outcome == "mismatch"
        dispatch.send(**sending(supervisor, case, outside, material.block))
        return result

    monkeypatch.setattr(views.services, "verify", verify_and_send)
    redrawn = submit(client, path, ordinary, source)
    body = content(redrawn)
    assert redrawn.context["page"].confirmed is None
    assert "Mismatch" in body and "<strong>Expected</strong>" not in body
    assert "<strong>Scanned</strong>" in body and source in body
    assert "differed from the items expected at the time" in body
    assert "Work changed" not in body and "Out on a send-out" in body
    assert outside.name not in body


@pytest.mark.parametrize("source_kind", ["block", "slide"])
def test_rejecting_completed_output_waits_for_its_exact_source(
    client,
    monkeypatch,
    slide_case,
    signer,
    histotechnologist,
    supervisor,
    outside,
    inside,
    source_kind,
):
    case, original = slide_case
    source = original.block if source_kind == "block" else original
    order = orders.place(**placement(case, original, signer, source=f"{source_kind}:{source.pk}"))
    output = orders.produce(**action(histotechnologist, order, "produce")).slide
    done(histotechnologist, case, output)
    client.force_login(histotechnologist)
    list_url = reverse("histology:staining-case", args=(case.pk,))
    reject_url = reverse("histology:reject", args=(case.pk, output.pk))
    assert reject_url in content(client.get(list_url))
    original_form = client.get(reject_url).context["form"].initial
    fields = {**original_form, "reason": "Synthetic correction.", "to_cut_again": "yes"}
    service = staining_views.reject_slide
    sent = []

    def send_and_reject(**kwargs):
        sent.append(dispatch.send(**sending(supervisor, case, outside, source)))
        return service(**kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(staining_views, "reject_slide", send_and_reject)
        refused = client.post(reject_url, fields)
    assert len(sent) == 1
    output.refresh_from_db()
    assert not output.is_rejected
    for response in (refused, client.get(reject_url)):
        body = content(response)
        assert "Order source out on a send-out" in body
        assert "return of the order’s source" in body
        assert 'name="expected_revision"' not in body and "while you were saving" not in body
        assert outside.name not in body
    body = content(client.get(list_url))
    assert reject_url not in body
    if source_kind == "block":
        sibling_rejection = reverse("histology:reject", args=(case.pk, original.pk))
        assert sibling_rejection in body
    returns.scan(**scanning(supervisor, sent[0], inside))
    assert reject_url in content(client.get(list_url))
    assert client.post(reject_url, fields).status_code == 302


def test_cancelled_order_does_not_block_output_rejection(
    client, slide_case, signer, histotechnologist, supervisor, outside
):
    case, original = slide_case
    order = orders.place(**placement(case, original, signer))
    output = orders.produce(**action(histotechnologist, order, "produce")).slide
    orders.cancel(**action(signer, order, "cancel"), reason="Synthetic cancellation.")
    dispatch.send(**sending(supervisor, case, outside, original.block))
    client.force_login(histotechnologist)
    reject_url = reverse("histology:reject", args=(case.pk, output.pk))
    page = client.get(reject_url)
    assert not page.context["retired"]
    assert "return of the order’s source" not in content(page)
    assert (
        client.post(
            reject_url,
            {
                **page.context["form"].initial,
                "reason": "Synthetic correction.",
                "to_cut_again": "no",
            },
        ).status_code
        == 302
    )


def test_reject_availability_has_fixed_query_count(case, material, supervisor):
    with CaptureQueriesContext(connection) as before:
        case_slides(supervisor, case.pk, with_rejection=True)
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 8)],
        kind="unstained",
    )
    with CaptureQueriesContext(connection) as after:
        rows = case_slides(supervisor, case.pk, with_rejection=True)
    assert len(rows) == 11
    assert len(after) == len(before)


def start_reads(response):
    return sorted(
        AccessRecord.objects.filter(
            kind=AccessKind.RECORD,
            request_ref=response.wsgi_request.request_id,
        ).values_list("object_id", flat=True)
    )


@pytest.mark.parametrize("app", ["processing", "stain_runs"])
def test_start_redraw_notes_each_displayed_case_exactly_once(
    client, monkeypatch, request, case, material, supervisor, histotechnologist, outside, app
):
    client.force_login(histotechnologist)
    if app == "processing":
        field, names = "block_ids", {"processor": "Example bench", "program": "Example program"}
        item, other = material.block, request.getfixturevalue("other_block")
        selectors = processing.selectors
    else:
        field, names = "slide_ids", {"stainer": "Example bench"}
        item, _, other = request.getfixturevalue("roster")
        selectors = runs.selectors
    start_url = reverse(f"{app}:start")
    other_case = other.part.case_id
    other_identifier = selectors.reviewed_rows(histotechnologist, [other.pk])[0].item.identifier
    cases = sorted(map(str, [case.pk, other_case]))
    submitted = {**names, field: [item.pk, other.pk]}
    review = client.post(start_url, submitted)
    assert review.context["review"] and start_reads(review) == cases
    invalid = client.post(start_url, {**submitted, next(iter(names)): ""})
    assert other_identifier in content(invalid) and start_reads(invalid) == cases
    confirmation = review.context["form"].initial

    dispatch.send(**sending(supervisor, case, outside, item))
    for payload in (submitted, confirmation, {**confirmation, "action": "edit"}):
        response = client.post(start_url, payload)
        assert "Out on a send-out" in content(response)
        assert other_identifier in content(response)
        assert start_reads(response) == cases

    unscoped = case_selectors.case_records

    def restricted(user):
        return unscoped(user).exclude(pk=other_case)

    monkeypatch.setattr(case_selectors, "case_records", restricted)
    monkeypatch.setattr(selectors, "case_records", restricted)
    for payload in (submitted, confirmation, {**confirmation, "action": "edit"}):
        response = client.post(start_url, payload)
        body = content(response)
        assert "Out on a send-out" in body and other_identifier not in body
        assert start_reads(response) == [str(case.pk)]


@pytest.mark.parametrize("app", ["processing", "stain_runs"])
def test_empty_start_redraw_retains_run_names_without_a_submit(
    client, request, case, material, supervisor, histotechnologist, outside, app
):
    client.force_login(histotechnologist)
    if app == "processing":
        field = "block_ids"
        names = {"processor": "Example <bench>", "program": "Example & program"}
        material_to_send = [material.block, material.uncut]
    else:
        field = "slide_ids"
        names = {"stainer": "Example <bench>"}
        roster = request.getfixturevalue("roster")
        material_to_send = list(roster[:2])
    start_url = reverse(f"{app}:start")
    submitted = {**names, field: [item.pk for item in material_to_send]}
    review = client.post(start_url, submitted)
    assert review.context["review"]
    dispatch.send(**sending(supervisor, case, outside, *material_to_send))
    if app == "stain_runs":
        other = roster[2]
        dispatch.send(**sending(supervisor, other.part.case, outside, other))
    confirmation = review.context["form"].initial
    for payload in (submitted, confirmation, {**confirmation, "action": "edit"}):
        response = client.post(start_url, payload)
        body = content(response)
        assert "No eligible" in body and "Out on a send-out" in body
        assert "Review run" not in body and "Start run" not in body
        assert "Example &lt;bench&gt;" in body
        if app == "processing":
            assert "Example &amp; program" in body
        assert start_reads(response) == [str(case.pk)]
