import pytest
from django.urls import reverse

from cases import selectors as case_selectors
from cases.tests.issued import cancel_case
from catalog.services import create_stain, update_stain
from core.models import AccessKind, AccessRecord
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides
from stain_runs import selectors
from stain_runs.models import REASON_MAX, Attempt, Member, Outcome, Result, Run
from stain_runs.tests.helpers import close, scan, start

pytestmark = pytest.mark.django_db


def url(name, *args, query=None):
    return reverse(f"stain_runs:{name}", args=args, query=query)


def initial(response):
    return response.context["form"].initial


def end_confirmation(client, route, **data):
    page = client.get(route)
    reviewed = client.post(route, {**initial(page), **data})
    assert reviewed.status_code == 200
    return reviewed, {
        **reviewed.context["form"].cleaned_data,
        **reviewed.context["confirmation"].initial,
    }


def noted(response):
    return set(
        AccessRecord.objects.filter(
            kind=AccessKind.RECORD, request_ref=response.wsgi_request.request_id
        ).values_list("object_id", flat=True)
    )


def test_roles_can_open_runs_only_with_bench_permission(
    client, billing, clinic, make_user, supervisor, histotechnologist, roster
):
    pk = start(supervisor, roster[0])
    routes = [
        url("runs"),
        url("repeat"),
        url("start"),
        url("workspace", pk),
        url("end", pk),
        url("abandon", pk),
        reverse("lookup", args=["stain-run-slides"]),
    ]
    portal = make_user("example-portal", client=clinic)
    for user in (billing, portal):
        client.force_login(user)
        for route in routes:
            assert client.get(route).status_code == 403
        for route in routes[2:6]:
            assert client.post(route).status_code == 403
    client.force_login(histotechnologist)
    assert all(client.get(route).status_code == 200 for route in routes)
    assert client.get(url("workspace", 10**19 - 1)).status_code == 404


def test_start_proposal_and_review_include_scoped_cases_and_frozen_stain(
    client, histotechnologist, roster
):
    slide, direct, other = roster
    client.force_login(histotechnologist)
    entry = client.get(url("start", query={"slide": other.pk}), headers={"X-VR-Form": "1"})
    assert entry.status_code == 200 and b"stain-run-slides" in entry.content
    assert entry.context["form"]["slide_ids"].value() == [other.pk]
    assert noted(entry) == {str(other.part.case_id)}
    assert (
        b"proposed slide is no longer available"
        in client.get(url("start", query={"slide": 2**63 - 1})).content
    )
    route = url("start")
    selection = {"stainer": "Example stainer", "slide_ids": [slide.pk, direct.pk, other.pk]}
    reviewed = client.post(route, selection)
    assert not Run.objects.exists()
    assert {row.item.pk for row in reviewed.context["review"].rows} == set(selection["slide_ids"])
    assert noted(reviewed) == {str(slide.part.case_id), str(other.part.case_id)}
    assert b"Example one" in reviewed.content and b"Revision 1" in reviewed.content
    assert b"Is this run fluorescent?" in reviewed.content
    assert reviewed.context["form"]["fluorescent"].value() is None
    confirmation = initial(reviewed)
    missing = client.post(route, confirmation)
    assert missing.context["form"].has_error("fluorescent") and not Run.objects.exists()
    edited = client.post(route, {**confirmation, "action": "edit"})
    assert edited.context["review"] is None
    assert set(edited.context["form"]["slide_ids"].value()) == set(selection["slide_ids"])
    post = {**confirmation, "fluorescent": "no"}
    saved = client.post(route, post, headers={"X-VR-Form": "1"})
    run = Run.objects.get()
    assert saved.status_code == 204 and saved["HX-Redirect"] == url("workspace", run.pk)
    assert client.post(route, post)["Location"] == url("workspace", run.pk)
    assert run.fluorescent is False and run.expected_count == 3


def test_stale_start_holds_out_unavailable_and_inaccessible_slides(
    client, histotechnologist, supervisor, roster, monkeypatch
):
    slide, direct, other = roster
    client.force_login(histotechnologist)
    route = url("start")
    review = client.post(route, {"stainer": "Example stainer", "slide_ids": [s.pk for s in roster]})
    displayed = {row.item.pk: row.item for row in review.context["review"].rows}
    payload = {**initial(review), "fluorescent": "no"}
    reject_slide(
        actor=supervisor,
        case_id=slide.part.case_id,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        to_cut_again=False,
        reason="Synthetic correction.",
    )
    unscoped = case_selectors.case_records

    def narrowed(user):
        return unscoped(user).exclude(pk=other.part.case_id)

    monkeypatch.setattr(case_selectors, "case_records", narrowed)
    monkeypatch.setattr(selectors, "case_records", narrowed)
    for action in ({}, {"action": "edit"}):
        response = client.post(route, {**payload, **action})
        assert response.status_code == 200 and response.context["review"] is None
        assert response.context["form"]["slide_ids"].value() == [direct.pk]
        assert displayed[slide.pk].identifier.encode() in response.content
        assert b"Rejected" in response.content
        assert b"Some previously selected slides could not be opened" in response.content
        assert displayed[other.pk].identifier.encode() not in response.content
        assert noted(response) == {str(slide.part.case_id)}
    assert not Run.objects.exists()


def test_picker_search_paging_duplicates_and_mixed_revisions(
    client, histotechnologist, supervisor, required_stain, roster
):
    slide, direct, other = roster
    more = cut_slides(
        actor=supervisor,
        case_id=slide.part.case_id,
        kind="initial",
        cuts=[Cut(slide.block_id, 4, 20)],
        stain=required_stain.pk,
    )
    client.force_login(histotechnologist)
    picker = reverse("lookup", args=["stain-run-slides"])
    first = client.get(picker).json()
    second = client.get(picker, {"page": 2}).json()
    assert len(first["results"]) == 20 and first["more"]
    assert len(second["results"]) == 3 and not second["more"]
    assert client.get(picker, {"page": 3}).json() == {"results": [], "more": False}
    key = selectors.available(supervisor).get(pk=other.pk).identifier
    assert client.get(picker, {"q": key}).json()["results"] == [
        {"value": str(other.pk), "text": key}
    ]
    update_stain(
        actor=supervisor,
        stain_id=required_stain.pk,
        expected_revision=required_stain.revision,
        name="Example revised",
        kind="special",
        needs_control=True,
        note="",
        reason="Example.",
    )
    (fresh,) = cut_slides(
        actor=supervisor,
        case_id=slide.part.case_id,
        kind="initial",
        cuts=[Cut(slide.block_id, more[-1].number + 1, 1)],
        stain=required_stain.pk,
    )
    route = url("start")
    for keys, message in (
        ([slide.pk, direct.pk, slide.pk], b"Select each slide only once"),
        ([slide.pk, fresh.pk], b"Choose slides with the same stain revision"),
    ):
        refused = client.post(route, {"stainer": "Example stainer", "slide_ids": keys})
        assert refused.context["review"] is None and message in refused.content
    pk = start(supervisor, other)
    scan(supervisor, pk, other)
    assert client.get(picker, {"q": key}).json()["results"] == []


def test_scan_displays_only_resolved_labels_with_no_raw_echo_or_default_location(
    client, histotechnologist, supervisor, roster
):
    slide, direct, other = roster
    pk = start(supervisor, slide, direct)
    workspace = url("workspace", pk)
    client.force_login(histotechnologist)
    before = client.get(workspace)
    assert "camera=(self)" in before["Permissions-Policy"] and "no-store" in before["Cache-Control"]
    selected = before.context["selected"]
    unseen = initial(client.get(workspace))
    key = selectors.available(supervisor).get(pk=other.pk).identifier
    mismatch = client.post(workspace, {**initial(before), "identifier": key})
    assert b"Mismatch" in mismatch.content and key.encode() in mismatch.content
    assert noted(mismatch) == {str(slide.part.case_id), str(other.part.case_id)}
    for name in ("identifier", "location_id"):
        assert mismatch.context["form"][name].value() is None
    raw = "SYNTHETIC-RAW-SCAN-TEXT"
    unknown = client.post(workspace, {**initial(mismatch), "identifier": raw})
    assert raw.encode() not in unknown.content and b"No record found" in unknown.content
    hit = {**initial(unknown), "identifier": selected.item.identifier}
    counted = client.post(workspace, hit)
    assert counted.context["page"].counted == 1 and b"Counted" in counted.content
    stale = client.post(workspace, {**unseen, "identifier": selected.item.identifier})
    assert b"Work changed" in stale.content
    replay = client.post(workspace, hit)
    assert replay.context["result"].scan_id == counted.context["result"].scan_id
    fresh = client.get(url("workspace", pk, query={"slide": selected.expected_id}))
    repeated = client.post(workspace, {**initial(fresh), "identifier": selected.item.identifier})
    assert repeated.context["result"].already and b"Already counted" in repeated.content
    assert Member.objects.count() == 1 and Attempt.objects.count() == 5


@pytest.mark.parametrize(
    ("kind", "fluorescent", "fields", "outcome"),
    [
        ("special", "no", {"reaction": "acceptable"}, Outcome.ACCEPTABLE),
        (
            "special",
            "yes",
            {"positive": "acceptable", "negative": "unacceptable"},
            Outcome.UNACCEPTABLE,
        ),
        ("ihc", None, {"positive": "missing", "negative": "acceptable"}, Outcome.MISSING),
        ("special", None, {}, Outcome.NOT_REQUIRED),
    ],
)
def test_applicable_control_fields_are_blank_then_reviewed_with_exact_values(
    client, histotechnologist, supervisor, roster, kind, fluorescent, fields, outcome
):
    slide, direct, _ = roster
    stain = create_stain(
        actor=supervisor,
        code="ZZ9",
        name="Example form stain",
        kind=kind,
        needs_control=bool(fields),
    )
    first, second = cut_slides(
        actor=supervisor,
        case_id=slide.part.case_id,
        kind="initial",
        cuts=[Cut(slide.block_id, 4, 2)],
        stain=stain.pk,
    )
    client.force_login(histotechnologist)
    started = client.post(
        url("start"), {"stainer": "Example stainer", "slide_ids": [first.pk, second.pk]}
    )
    assert ("fluorescent" in started.context["form"].fields) == (fluorescent is not None)
    choice = {"fluorescent": fluorescent} if fluorescent is not None else {}
    assert client.post(url("start"), {**initial(started), **choice}).status_code == 302
    pk = Run.objects.get().pk
    scan(supervisor, pk, first)
    end = url("end", pk)
    entry = client.get(end)
    form = entry.context["form"]
    expected = {"token", *fields, *({"control_reference"} if fields else ())}
    assert set(form.fields) == expected
    assert all(form[name].value() is None for name in fields)
    assert not Result.objects.exists()
    if fields:
        missing = client.post(end, {**initial(entry), **fields})
        assert missing.context["form"].has_error("control_reference")
        assert not Result.objects.exists()
    control = {**fields, **({"control_reference": " CTRL-DEMO-9 "} if fields else {})}
    reviewed, proof = end_confirmation(client, end, **control)
    assert not Result.objects.exists()
    assert b"Review control result" in reviewed.content and b"1 of 2 counted" in reviewed.content
    assert all(
        row.item.identifier.encode() in reviewed.content for row in reviewed.context["page"].rows
    )
    for name, value in fields.items():
        assert reviewed.context["reactions"][name].lower() == value
    if fields:
        assert reviewed.context["reference"] == "CTRL-DEMO-9"
        tampered = client.post(end, {**proof, "control_reference": "CHANGED-REFERENCE"})
        assert tampered.context["confirmation"] is None and not Result.objects.exists()
    assert client.post(end, proof)["Location"] == url("workspace", pk)
    assert client.post(end, proof)["Location"] == url("workspace", pk)
    result = Result.objects.get()
    assert result.outcome == outcome
    assert result.control_reference == ("CTRL-DEMO-9" if fields else "")
    second.refresh_from_db()
    assert second.stained_at is None
    history = client.get(url("workspace", pk))
    assert "camera=()" in history["Permissions-Policy"] and b"1 unscanned" in history.content


def test_stale_confirmation_requires_review_and_abandonment_has_a_reason(
    client, histotechnologist, supervisor, roster
):
    slide, direct, _ = roster
    pk = start(supervisor, slide, direct)
    scan(supervisor, pk, slide)
    client.force_login(histotechnologist)
    end = url("end", pk)
    _, proof = end_confirmation(client, end, reaction="missing")
    scan(supervisor, pk, direct)
    changed = client.post(end, proof)
    assert changed.context["confirmation"] is None
    assert changed.context["form"]["reaction"].value() is None
    assert b"The work changed" in changed.content and b"2 of 2 counted" in changed.content
    assert b"enter the control reference and statuses again" in changed.content
    assert not Result.objects.exists()
    reject_slide(
        actor=supervisor,
        case_id=slide.part.case_id,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        to_cut_again=False,
        reason="Synthetic withdrawal.",
    )
    blocked = client.get(url("workspace", pk))
    assert b"Run cannot end" in blocked.content and blocked.context["form"] is None
    abandon = url("abandon", pk)
    form = client.get(abandon)
    assert client.post(abandon, initial(form)).context["form"].has_error("reason")
    assert client.post(abandon, {**initial(form), "reason": "Example reason."}).status_code == 302
    assert Result.objects.get().outcome == Outcome.ABANDONED
    assert Member.objects.count() == 2


def test_repeat_queue_prefills_exact_slide_and_follows_effective_membership(
    client, histotechnologist, supervisor, roster
):
    slide, direct, other = roster
    early = start(supervisor, slide)
    scan(supervisor, early, slide)
    close(supervisor, early, "unacceptable")
    late = start(supervisor, other)
    scan(supervisor, late, other)
    close(supervisor, late, "missing")
    client.force_login(histotechnologist)
    address = url("repeat")
    repeat = client.get(address)
    assert [row["pk"] for row in repeat.context["page_obj"]] == [slide.pk, other.pk]
    proposal = repeat.context["page_obj"][0]["proposal_url"]
    assert proposal == url("start", query={"slide": slide.pk})
    assert client.get(proposal).context["form"]["slide_ids"].value() == [slide.pk]
    assert b"Control not acceptable" in repeat.content and b"ZZ-001" in repeat.content
    planned = start(supervisor, slide, direct)
    assert [row["pk"] for row in client.get(address).context["page_obj"]] == [slide.pk, other.pk]
    scan(supervisor, planned, slide)
    assert [row["pk"] for row in client.get(address).context["page_obj"]] == [other.pk]
    open_run = client.get(url("workspace", planned))
    assert b"This run" in open_run.content and b"Current counted run" in open_run.content
    assert b"Unacceptable" in open_run.content and b"Unscanned" in open_run.content
    close(supervisor, planned, "acceptable")
    assert (
        client.get(url("runs", query={"q": "Example bench", "state": "ended"})).status_code == 200
    )


def test_abandon_reason_counts_browser_line_break_once(
    client, histotechnologist, supervisor, roster
):
    pk = start(supervisor, roster[0])
    address = url("abandon", pk)
    client.force_login(histotechnologist)
    fields = initial(client.get(address))
    reason = "x" * (REASON_MAX - 2) + "\ny"
    entered = reason.replace("\n", "\r\n")
    too_long = client.post(address, {**fields, "reason": entered + "z"})
    assert too_long.context["form"].has_error("reason") and not Result.objects.exists()
    assert client.post(address, {**fields, "reason": entered}).status_code == 302
    assert Result.objects.get().reason == reason


def test_cancelled_member_remains_readable_and_links_to_its_case(
    client, histotechnologist, supervisor, roster
):
    slide, _, other = roster
    pk = start(supervisor, slide, other)
    scan(supervisor, pk, other)
    cancel_case(actor=supervisor, case_id=other.part.case_id, reason="Synthetic duplicate.")
    client.force_login(histotechnologist)
    workspace = client.get(url("workspace", pk))
    assert b"Cancelled" in workspace.content and b"Run cannot end" in workspace.content
    template = workspace.content.decode()
    cancelled = next(row for row in workspace.context["page"].rows if row.item.pk == other.pk)
    case = reverse("cases:detail", args=[other.part.case_id])
    link = f'href="{case}">{cancelled.item.identifier}</a>'
    assert link in template and client.get(case).status_code == 200
    assert noted(workspace) == {str(slide.part.case_id), str(other.part.case_id)}


def test_changed_abandonment_requires_a_fresh_reason_and_review(
    client, histotechnologist, supervisor, roster
):
    pk = start(supervisor, roster[0])
    client.force_login(histotechnologist)
    abandon = url("abandon", pk)
    seen = initial(client.get(abandon))
    workspace = url("workspace", pk)
    reading = initial(client.get(workspace))
    client.post(workspace, {**reading, "identifier": "SYNTHETIC-UNKNOWN"})
    stale = client.post(abandon, {**seen, "reason": "Example earlier reason."})
    assert stale.context["form"]["reason"].value() is None
    assert b"The work changed" in stale.content and b"enter the reason again" in stale.content
    assert not Result.objects.exists()
    payload = {**initial(stale), "reason": "Example reviewed reason."}
    assert client.post(abandon, payload)["Location"] == workspace
    assert Result.objects.get().reason == payload["reason"]
