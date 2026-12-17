"""The slide bench and case readers use the same frozen control evidence."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from cases import selectors as case_selectors
from catalog.services import create_stain
from core.models import AccessKind, AccessRecord, AuditEvent
from histology.checking import CONTROLS_CHANGED, record_stained, reject_slide
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import Slide
from histology.selectors import case_slides
from histology.tests.test_review_slides_round1 import rendered_inputs
from labels.tests.test_concurrency import waiting
from stain_runs import eligibility
from stain_runs import selectors as run_selectors
from stain_runs import services as run_services
from stain_runs.tests.helpers import abandon_args, close, scan, start

from .helpers import accession_case

pytestmark = pytest.mark.django_db


def histology(name, *args):
    return reverse(f"histology:{name}", args=args)


def runs(name, *args, query=None):
    return reverse(f"stain_runs:{name}", args=args, query=query)


def cut(user, case, block, stain, first=1):
    (slide,) = cut_slides(
        actor=user,
        case_id=case.pk,
        kind="initial",
        cuts=[Cut(block.pk, first, 1)],
        stain=stain.pk,
    )
    return slide


@pytest.fixture
def work(case, parts, grossed, he, supervisor):
    block = parts[0].blocks.order_by("number").first()
    stain = create_stain(
        actor=supervisor,
        code="EX1",
        name="Example control stain",
        kind="special",
        needs_control=True,
    )
    slide = cut(supervisor, case, block, stain)
    ordinary = cut(supervisor, case, block, he, first=2)
    (direct,) = prepare_from_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first=1,
        count=1,
        kind="touch",
        stain=stain.pk,
    )
    return slide, ordinary, direct, stain


def _checkbox(slide):
    return f'name="checked-slides" value="{slide.pk}"'.encode()


def _run_link(pk):
    return f'href="{runs("workspace", pk)}"'.encode()


def _noted_cases(response):
    return set(
        AccessRecord.objects.filter(
            kind=AccessKind.RECORD, request_ref=response.wsgi_request.request_id
        ).values_list("object_id", flat=True)
    )


def _reject_data(page):
    fields = rendered_inputs(page.content.decode())
    return {**fields, "reason": "Example fold.", "to_cut_again": "no"}


@pytest.mark.django_db(transaction=True)
def test_waiting_rejection_sees_the_committed_repeat_even_without_a_revision_change(
    client, case, work, supervisor, histotechnologist
):
    slide = work[0]
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    close(supervisor, first, "unacceptable")
    client.force_login(histotechnologist)
    url = histology("reject", case.pk, slide.pk)
    opened = client.get(url)
    assert b"The control was not acceptable." in opened.content
    data = _reject_data(opened)
    repeat = start(supervisor, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            scan(supervisor, repeat, slide)
            close(supervisor, repeat)
            pending = waiting(
                pool,
                reject_slide,
                actor=histotechnologist,
                case_id=case.pk,
                slide_id=slide.pk,
                expected_revision=int(data["expected_revision"]),
                seen_controls=data["seen_controls"],
                reason=data["reason"],
                to_cut_again=False,
            )
        with pytest.raises(ValidationError, match="stain runs"):
            pending.result(timeout=20)

    refused = client.post(url, data)
    assert refused.status_code == 200 and CONTROLS_CHANGED.encode() in refused.content
    assert refused.context["target"].control.latest.run_id == repeat
    assert (
        "Reaction · Acceptable" in refused.content.decode() and _run_link(first) in refused.content
    )
    assert refused.context["form"]["reason"].value() == data["reason"]
    assert refused.context["form"]["to_cut_again"].value() == "no"
    assert _noted_cases(refused) == {str(case.pk)}
    slide.refresh_from_db()
    assert not slide.rejected_at and str(slide.revision) == data["expected_revision"]
    assert not AuditEvent.objects.filter(action="slide.rejected").exists()
    reviewed = _reject_data(refused)
    assert reviewed["seen_controls"] != data["seen_controls"]
    assert client.post(url, reviewed).status_code == 302
    slide.refresh_from_db()
    assert slide.rejected_by == histotechnologist and not slide.to_cut_again
    assert AuditEvent.objects.get(action="slide.rejected").reason == data["reason"]


def test_rejection_remembers_open_ended_and_abandoned_runs_but_not_unscanned_plans(
    client, case, work, supervisor, histotechnologist
):
    slide, _, direct, _ = work
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide])
    client.force_login(histotechnologist)
    url = histology("reject", case.pk, slide.pk)
    before = _reject_data(client.get(url))
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    opened = client.post(url, before)
    assert CONTROLS_CHANGED.encode() in opened.content and b"Run open" in opened.content
    close(supervisor, first, "missing")
    ended = client.post(url, _reject_data(opened))
    assert CONTROLS_CHANGED.encode() in ended.content and b"Missing" in ended.content
    same = start(supervisor, slide)
    scan(supervisor, same, slide)
    close(supervisor, same, "missing")
    repeated = client.post(url, _reject_data(ended))
    assert CONTROLS_CHANGED.encode() in repeated.content and _run_link(same) in repeated.content
    last = start(supervisor, slide, direct)
    scan(supervisor, last, direct)
    scan(supervisor, last, slide)
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=direct.pk,
        expected_revision=direct.revision,
        reason="Example damage.",
        to_cut_again=True,
    )
    run_services.abandon(**abandon_args(supervisor, last))
    abandoned = client.post(url, _reject_data(repeated))
    assert CONTROLS_CHANGED.encode() in abandoned.content and b"Abandoned" in abandoned.content
    assert abandoned.context["target"].control.latest.run_id == same
    assert not AuditEvent.objects.filter(action="slide.rejected", object_id=str(slide.pk)).exists()
    start(supervisor, slide)
    assert client.post(url, _reject_data(abandoned)).status_code == 302


def test_rejection_rechecks_the_displayed_step_even_if_only_checked_at_changed(
    client, case, work, supervisor, histotechnologist
):
    slide = work[1]
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide])
    client.force_login(histotechnologist)
    url = histology("reject", case.pk, slide.pk)
    data = _reject_data(client.get(url))
    Slide.objects.filter(pk=slide.pk).update(checked_by=supervisor, checked_at=timezone.now())
    refused = client.post(url, data)
    assert refused.status_code == 200 and CONTROLS_CHANGED.encode() in refused.content
    assert refused.context["target"].step == "Checked"
    assert not AuditEvent.objects.filter(action="slide.rejected").exists()
    assert client.post(url, _reject_data(refused)).status_code == 302


def test_rejection_needs_one_complete_claim_from_the_same_slide_and_account(
    client, case, work, supervisor, histotechnologist
):
    slide, _, direct, _ = work
    url = histology("reject", case.pk, slide.pk)
    client.force_login(supervisor)
    other_actor = _reject_data(client.get(url))
    client.force_login(histotechnologist)
    other_slide = _reject_data(client.get(histology("reject", case.pk, direct.pk)))
    data = _reject_data(client.get(url))
    token, revision = data["seen_controls"], data["expected_revision"]
    for posted in (
        other_actor,
        other_slide,
        {k: v for k, v in data.items() if k != "seen_controls"},
        {**data, "seen_controls": "a" * 64},
        {**data, "seen_controls": " " + token},
        {**data, "seen_controls": [other_actor["seen_controls"], token]},
        {**data, "expected_revision": ["2", revision]},
        {**data, "expected_revision": revision + ".0"},
        {**data, "to_cut_again": ["yes", "no"]},
        {**data, "reason": ["Other reason.", data["reason"]]},
    ):
        refused = client.post(url, posted)
        assert refused.status_code == 200 and refused.context["form"].errors
        assert _reject_data(refused)["seen_controls"] == token
        assert refused.context["form"]["reason"].value() == data["reason"]
        assert b"changed by someone else" not in refused.content
    assert not AuditEvent.objects.filter(action="slide.rejected").exists()
    assert client.post(url, data).status_code == 302


def test_a_failed_repeat_blocks_both_a_previously_offered_batch_and_a_scan(
    client, case, work, supervisor, histotechnologist
):
    slide, ordinary, _, _ = work
    record_stained(actor=supervisor, case_id=case.pk, slides=[ordinary])
    first = start(supervisor, slide)
    scan(supervisor, first, slide)
    close(supervisor, first)
    client.force_login(histotechnologist)
    opened = client.get(histology("staining-case", case.pk))
    assert _checkbox(slide) in opened.content and _checkbox(ordinary) in opened.content
    last = start(supervisor, slide)
    scan(supervisor, last, slide)
    close(supervisor, last, "unacceptable")
    refused = client.post(
        histology("checked", case.pk), {"checked-slides": [ordinary.pk, slide.pk]}
    )
    assert b"The control was not acceptable." in refused.content
    assert _checkbox(slide) not in refused.content and _checkbox(ordinary) in refused.content
    refused = client.post(histology("scan", case.pk), {"identifier": "A1-1"})
    assert b"The control was not acceptable." in refused.content
    assert not AuditEvent.objects.filter(action="slide.checked").exists()
    for target in (slide, ordinary):
        target.refresh_from_db()
        assert not target.checked_at


def test_blocked_rows_remain_outstanding_and_cannot_be_selected_or_checked(
    client, case, work, supervisor, make_user
):
    slide, ordinary, direct, _ = work
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide.pk, ordinary.pk, direct.pk])
    failed = start(supervisor, slide)
    scan(supervisor, failed, slide)
    close(supervisor, failed, "unacceptable")
    client.force_login(make_user("control-bench", "histotechnologist"))

    url = histology("staining-case", case.pk)
    page = client.get(url)
    assert len(page.context["to_check"]) == 3 and not page.context["complete"]
    assert _checkbox(ordinary) in page.content
    assert all(_checkbox(blocked) not in page.content for blocked in (slide, direct))
    assert b"Select every available slide to check" in page.content
    assert b"Check slide" in page.content
    assert b"The control was not acceptable." in page.content
    assert b"No recorded control result" in page.content
    assert _run_link(failed) in page.content
    assert runs("start", query={"slide": direct.pk}).encode() in page.content
    queue = client.get(histology("staining"), {"waiting": "checking"})
    assert (
        next(row for row in queue.context["page_obj"] if row["case_pk"] == case.pk)["to_check"] == 3
    )

    forged = client.post(histology("checked", case.pk), {"checked-slides": [ordinary.pk, slide.pk]})
    assert b"The control was not acceptable." in forged.content
    assert _checkbox(ordinary) in forged.content
    ordinary.refresh_from_db()
    assert ordinary.checked_at is None
    blocked = client.post(histology("scan", case.pk), {"identifier": "A1-1"})
    assert blocked.context["scan_form"].errors["identifier"] == [
        "Slide A1-1. The control was not acceptable."
    ]
    checked = client.post(histology("scan", case.pk), {"identifier": "A1-2"})
    assert checked.status_code == 302
    page = client.get(url)
    assert len(page.context["to_check"]) == 2 and not page.context["complete"]
    assert b"No slides are available to check." in page.content
    assert b"checked-form" not in page.content and b'name="identifier"' not in page.content
    for identifier, message in [
        ("A1-1", b"The control was not acceptable."),
        ("", b"This field is required."),
        ("A" * 61, b"Ensure this value has at most 60 characters"),
    ]:
        unoffered_scan = client.post(histology("scan", case.pk), {"identifier": identifier})
        assert message in unoffered_scan.content
        assert b'name="identifier"' not in unoffered_scan.content


def test_case_reader_sees_controls_and_history_without_links(
    client, case, work, supervisor, make_user
):
    slide, _, direct, _ = work
    old = start(supervisor, slide)
    scan(supervisor, old, slide)
    close(supervisor, old, "missing")
    abandoned = start(supervisor, slide, direct)
    scan(supervisor, abandoned, slide)
    scan(supervisor, abandoned, direct)
    direct.refresh_from_db()
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=direct.pk,
        expected_revision=direct.revision,
        reason="Example section damage.",
        to_cut_again=True,
    )
    run_services.abandon(**abandon_args(supervisor, abandoned))
    new = start(supervisor, slide)
    scan(supervisor, new, slide)
    reader = make_user("control-reader", "pathologist")
    client.force_login(reader)
    for name in ("staining-case", "slides"):
        page = client.get(histology(name, case.pk))
        assert page.status_code == 200
        assert b"Run open" in page.content
        assert b"Other runs" in page.content and b"Missing" in page.content
        assert b"Abandoned" in page.content and b"Example reason." in page.content
        assert b"Run " + str(abandoned).encode() in page.content
        assert b"Checking blocked" in page.content
        assert b"/stain-runs/" not in page.content
        assert b'name="identifier"' not in page.content
    assert client.get(runs("workspace", new)).status_code == 403

    close(supervisor, new)
    client.force_login(supervisor)
    for name in ("staining-case", "slides"):
        page = client.get(histology(name, case.pk))
        assert all(_run_link(run) in page.content for run in (old, abandoned, new))
        assert b"Acceptable" in page.content and b"ZZ-001" in page.content
    rejected = client.get(histology("rejected"))
    assert b"Abandoned" in rejected.content and _run_link(abandoned) in rejected.content
    assert rejected.context["page_obj"][0]["pk"] == direct.pk
    assert b"Start new run" not in rejected.content
    recut = client.get(histology("cut-again", case.pk, direct.pk))
    assert b"Abandoned" in recut.content and _run_link(abandoned) in recut.content
    replacement = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=direct.pk, first=2, stain=work[3].pk
    )
    page = client.get(histology("slides", case.pk))
    assert runs("start", query={"slide": replacement.pk}).encode() in page.content
    assert not next(
        row for row in case_slides(supervisor, case.pk) if row.pk == direct.pk
    ).can_check


def test_unreadable_roster_still_shows_only_the_readable_slides_control(
    client, case, work, supervisor, assistant, accessioner, accession_args, monkeypatch
):
    from histology.services import gross_part

    slide, _, _, stain = work
    other = accession_case(actor=accessioner, **accession_args())
    _, (block,) = gross_part(
        actor=assistant,
        case_id=other.pk,
        part_id=other.parts.get().pk,
        description="Example section.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example block"],
    )
    private_slide = cut(supervisor, other, block, stain)
    run = start(supervisor, slide, private_slide)
    for member in (slide, private_slide):
        scan(supervisor, run, member)
    close(supervisor, run, "unacceptable")
    unrestricted = case_selectors.case_records

    def scoped(user):
        return unrestricted(user).exclude(pk=other.pk)

    monkeypatch.setattr(case_selectors, "case_records", scoped)
    monkeypatch.setattr(run_selectors, "case_records", scoped)
    monkeypatch.setattr(eligibility, "case_records", scoped)
    client.force_login(supervisor)
    assert client.get(runs("workspace", run)).status_code == 404
    proposal = runs("start", query={"slide": slide.pk})
    for url in (histology("staining-case", case.pk), histology("slides", case.pk)):
        page = client.get(url)
        assert page.status_code == 200
        assert b"The control was not acceptable." in page.content
        assert b"ZZ-001" in page.content and _run_link(run) not in page.content
        assert other.number.encode() not in page.content
        assert proposal.encode() in page.content
        assert _noted_cases(page) == {str(case.pk)}
    repeat = client.get(runs("repeat"))
    assert repeat.status_code == 200
    assert b"Unacceptable" in repeat.content and b"ZZ-001" in repeat.content
    assert _run_link(run) not in repeat.content and other.number.encode() not in repeat.content
    assert proposal.encode() in repeat.content and not _noted_cases(repeat)
    starting = client.get(proposal)
    assert starting.context["form"]["slide_ids"].value() == [slide.pk]
    assert _noted_cases(starting) == {str(case.pk)}
