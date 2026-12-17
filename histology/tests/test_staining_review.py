"""Regressions from the independent review of staining and checking (findings S1 to S8), with the
variants beside them, on synthetic records: a ready case reached from Cases, a send-back form older
than a completed handoff, pages drawn from one reading, refusals that stay visible, and reverse
guards that keep the steps' history."""

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from importlib import import_module
from urllib.parse import urlsplit

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.urls import reverse

from cases.status import status_of
from catalog.services import update_stain
from core.audit import record_event
from core.models import AuditEvent
from histology import forms, staining_views
from histology.checking import (
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_slides
from histology.models import SendBack, Slide
from histology.tests import test_staining_concurrency as bench

# The synthetic bench of the concurrency tests: part A grossed with blocks A1 and A2, slide A1-1
# cut with the routine stain, and a case ready for review.
blocks = bench.blocks
ready = bench.ready
slide = bench.slide

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(name, args=args)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            self.paths.add(urlsplit(href).path)


def hidden(form):
    return {field.html_name: field.value() for field in form.hidden_fields()}


def commit_elsewhere(operation):
    """Run `operation` in its own transaction on another connection, and wait for its commit."""

    def work():
        try:
            with transaction.atomic():
                operation()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as workers:
        workers.submit(work).result(timeout=15)


# --- S1: a ready case is reached from Cases -----------------------------------------------------


def test_ready_case_is_reachable_for_send_back_from_cases(client, pathologist, case, ready):
    client.force_login(pathologist)
    target = url("histology:send-back", case.pk)
    allowed = {url("cases:detail", case.pk)} | {
        url("histology:" + name, case.pk) for name in ("case", "slides", "staining-case")
    }
    visited, pending = set(), {url("cases:list")}
    while pending:
        current = pending.pop()
        visited.add(current)
        response = client.get(current)
        assert response.status_code == 200
        links = Links()
        links.feed(response.content.decode())
        if target in links.paths:
            return
        pending.update((allowed & links.paths) - visited)
    pytest.fail(f"No link to send this ready case back via {sorted(visited)}")


def test_the_case_page_links_its_histology_pages_once_a_part_is_grossed(
    client, pathologist, case, parts
):
    client.force_login(pathologist)
    body = client.get(url("cases:detail", case.pk)).content.decode()
    assert url("histology:case", case.pk) in body
    assert url("histology:staining-case", case.pk) not in body  # nothing grossed yet


# --- S2: a send-back form older than a completed handoff ----------------------------------------


def test_old_send_back_form_cannot_reopen_a_completed_handoff(
    client, pathologist, supervisor, histotechnologist, case, ready
):
    client.force_login(pathologist)
    address = url("histology:send-back", case.pk)
    data = {**hidden(client.get(address).context["form"]), "reason": "Review the orientation."}
    previous = send_back(actor=supervisor, case_id=case.pk, reason=data["reason"], seen_handoffs=0)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=previous.pk)
    response = client.post(address, data)
    assert response.status_code == 200
    body = response.content.decode()
    assert "marked ready again by" in body and "Review the orientation." in body
    assert "send-backs changed after this page was drawn" in body
    assert list(SendBack.objects.values_list("pk", flat=True)) == [previous.pk]
    assert status_of(pathologist, case) == "ready_for_review"
    assert AuditEvent.objects.filter(action="case.sent_back").count() == 1
    # The page now carries the handoff it shows: a second, informed save is a new decision.
    again = {**hidden(response.context["form"]), "reason": "Review the orientation."}
    assert client.post(address, again).status_code == 302
    assert SendBack.objects.filter(resolved_at__isnull=True).count() == 1


def test_a_send_back_form_corrected_after_a_handoff_says_so(
    client, pathologist, supervisor, histotechnologist, case, ready
):
    client.force_login(pathologist)
    address = url("histology:send-back", case.pk)
    data = {**hidden(client.get(address).context["form"]), "reason": ""}
    previous = send_back(actor=supervisor, case_id=case.pk, reason="Labels.", seen_handoffs=0)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=previous.pk)
    response = client.post(address, data)
    assert response.status_code == 200
    body = response.content.decode()
    assert "send-backs changed after this page was drawn" in body and "marked ready again" in body
    assert hidden(response.context["form"])["seen_handoffs"] == "2"


def test_the_service_refuses_a_send_back_claim_that_is_out_of_date(
    pathologist, supervisor, histotechnologist, case, ready
):
    from django.core.exceptions import ValidationError

    previous = send_back(actor=supervisor, case_id=case.pk, reason="Labels.", seen_handoffs=0)
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=previous.pk)
    with pytest.raises(ValidationError, match="changed after this page was drawn"):
        send_back(actor=pathologist, case_id=case.pk, reason="Again.", seen_handoffs=0)
    assert SendBack.objects.count() == 1


@pytest.mark.parametrize("claim", [-1, True, "0", None, 1.0])
def test_the_send_back_claim_is_typed(pathologist, case, ready, claim):
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        send_back(actor=pathologist, case_id=case.pk, reason="Labels.", seen_handoffs=claim)
    assert not SendBack.objects.exists()


# --- S3: one reading for the number and the stain a form shows -----------------------------------


def _rename_and_cut(supervisor, case, block_id, he, first):
    def change():
        update_stain(
            actor=supervisor,
            stain_id=he.pk,
            expected_revision=he.revision,
            reason="Renamed on the bench.",
            name="Bench routine",
        )
        cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(block_id, first, 1)],
            kind="initial",
            stain=he.pk,
        )

    return change


@pytest.mark.django_db(transaction=True)
def test_number_and_stain_on_cut_again_form_are_one_reading(
    client, monkeypatch, histotechnologist, supervisor, case, slide, he
):
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=True,
    )
    client.force_login(histotechnologist)
    original = forms.stain_choices

    def choices():
        commit_elsewhere(_rename_and_cut(supervisor, case, slide.block_id, he, 2))
        return original()

    monkeypatch.setattr(forms, "stain_choices", choices)
    form = client.get(url("histology:cut-again", case.pk, slide.pk)).context["form"]
    assert (int(form["first"].value()), form["stain"].value()) in {
        (2, f"{he.pk}.1"),
        (3, f"{he.pk}.2"),
    }


@pytest.mark.django_db(transaction=True)
def test_number_and_stain_on_the_cut_slides_form_are_one_reading(
    client, monkeypatch, histotechnologist, supervisor, case, slide, he
):
    client.force_login(histotechnologist)
    original = forms.stain_choices

    def choices():
        commit_elsewhere(_rename_and_cut(supervisor, case, slide.block_id, he, 2))
        return original()

    monkeypatch.setattr(forms, "stain_choices", choices)
    form = client.get(url("histology:cut", case.pk, slide.block_id)).context["form"]
    stain = form.fields["stain"].initial
    assert (int(form["first"].value()), stain) in {(2, f"{he.pk}.1"), (3, f"{he.pk}.2")}


@pytest.mark.django_db(transaction=True)
def test_number_and_stain_on_the_preparations_form_are_one_reading(
    client, monkeypatch, histotechnologist, supervisor, case, slide, parts, he
):
    client.force_login(histotechnologist)
    original = forms.stain_choices

    def change():
        update_stain(
            actor=supervisor,
            stain_id=he.pk,
            expected_revision=he.revision,
            reason="Renamed on the bench.",
            name="Bench routine",
        )
        from histology.microtomy import prepare_from_part

        prepare_from_part(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="touch",
            stain=he.pk,
        )

    def choices():
        commit_elsewhere(change)
        return original()

    monkeypatch.setattr(forms, "stain_choices", choices)
    form = client.get(url("histology:prepare", case.pk, parts[0].pk)).context["form"]
    stain = form.fields["stain"].initial
    assert (int(form["first"].value()), stain) in {(1, f"{he.pk}.1"), (2, f"{he.pk}.2")}


# --- S4: a refused send-back shows the status that refused it ----------------------------------


@pytest.mark.django_db(transaction=True)
def test_refused_send_back_shows_the_case_status_that_caused_the_refusal(
    client, monkeypatch, pathologist, histotechnologist, case, ready, slide, he
):
    client.force_login(pathologist)
    address = url("histology:send-back", case.pk)
    data = {**hidden(client.get(address).context["form"]), "reason": "Review the label."}
    original = staining_views.send_back

    def send_after_cut(**kwargs):
        commit_elsewhere(
            lambda: cut_slides(
                actor=histotechnologist,
                case_id=case.pk,
                cuts=[Cut(slide.block_id, 2, 1)],
                kind="initial",
                stain=he.pk,
            )
        )
        return original(**kwargs)

    monkeypatch.setattr(staining_views, "send_back", send_after_cut)
    response = client.post(address, data)
    assert not SendBack.objects.exists()
    assert response.status_code == 200
    body = response.content.decode()
    assert "not ready for review" in body and "Review the label." in body
    assert response.context["case"].status == status_of(pathologist, case) == "in_histology"


# --- S5: a refusal stays visible when no row is left -------------------------------------------


@pytest.mark.parametrize("step", ["stained", "checked"])
def test_last_bulk_slide_refusal_is_visible(
    client, supervisor, histotechnologist, case, slide, step
):
    if step == "checked":
        record_stained(actor=histotechnologist, case_id=case.pk, slides=[slide.pk])
    client.force_login(histotechnologist)
    field = f"{step}-slides"
    assert f'name="{field}"' in client.get(url("histology:staining-case", case.pk)).content.decode()
    service = record_stained if step == "stained" else record_checked
    service(actor=supervisor, case_id=case.pk, slides=[slide.pk])
    response = client.post(url("histology:" + step, case.pk), {field: [slide.pk]})
    assert AuditEvent.objects.filter(action="slide." + step).count() == 1
    assert f"A1-1 was recorded {step} already" in response.content.decode()


# --- S6: a corrected rejection is made against the slide just shown ----------------------------


def test_correcting_an_invalid_rejection_uses_the_slide_just_shown(
    client, case, slide, histotechnologist, supervisor
):
    client.force_login(histotechnologist)
    address = url("histology:reject", case.pk, slide.pk)
    initial = hidden(client.get(address).context["form"])
    record_stained(actor=supervisor, case_id=case.pk, slides=[slide.pk])
    invalid = client.post(address, {**initial, "reason": "", "to_cut_again": "yes"})
    assert invalid.status_code == 200
    assert invalid.context["target"].stained_at is not None
    assert "changed by someone else meanwhile" in invalid.content.decode()
    assert not Slide.objects.filter(rejected_at__isnull=False).exists()
    corrected = {**hidden(invalid.context["form"]), "reason": "Folded.", "to_cut_again": "yes"}
    client.post(address, corrected)
    slide.refresh_from_db()
    assert slide.rejected_by_id == histotechnologist.pk


def test_an_invalid_rejection_of_an_unchanged_slide_keeps_its_claim(
    client, case, slide, histotechnologist
):
    client.force_login(histotechnologist)
    address = url("histology:reject", case.pk, slide.pk)
    initial = hidden(client.get(address).context["form"])
    invalid = client.post(address, {**initial, "reason": "", "to_cut_again": "yes"})
    assert "changed by someone else meanwhile" not in invalid.content.decode()
    assert str(hidden(invalid.context["form"])["expected_revision"]) == str(
        initial["expected_revision"]
    )


# --- S8: the reverse guards keep the steps' history --------------------------------------------


@pytest.mark.parametrize("migration", ["0005_slide_staining", "0006_staining_database_rules"])
@pytest.mark.parametrize("action", ["slide.stained", "slide.checked", "slide.rejected"])
def test_reverse_preserves_staining_audit_history_on_its_own(migration, action, supervisor):
    with transaction.atomic():
        record_event(actor=supervisor, action=action, obj=Slide(pk=1), after={"slide": "A1-1"})
    guard = import_module(f"histology.migrations.{migration}").Migration.operations[-1]
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(guard.reverse_sql)


@pytest.mark.parametrize("migration", ["0005_slide_staining", "0006_staining_database_rules"])
def test_reverse_guards_pass_an_empty_history(migration):
    guard = import_module(f"histology.migrations.{migration}").Migration.operations[-1]
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(guard.reverse_sql)


# --- S9: a notice naming a demonstration case says so -------------------------------------------


def test_send_back_notice_marks_the_demonstration_case_it_names(
    client, case, pathologist, assistant, accessioner, accession_args, demonstration_patient
):
    from histology.services import gross_part
    from histology.tests.helpers import accession_case

    demo = accession_case(
        actor=accessioner, demonstration=True, **accession_args(patient=demonstration_patient)
    )
    gross_part(
        actor=assistant,
        case_id=demo.pk,
        part_id=demo.parts.get().pk,
        description="Demonstration examination.",
        submission="none",
        tissue_kept=False,
        blocks=[],
    )
    client.force_login(pathologist)
    address = url("histology:send-back", demo.pk)
    form = client.get(address).context["form"]
    response = client.post(address, {**hidden(form), "reason": "Review the example."})
    assert response.status_code == 302
    # Messages belong to the session: another tab can show this one first.
    other = client.get(url("histology:staining-case", case.pk))
    assert not other.context["case"].is_demonstration
    notices = [str(message) for message in other.context["messages"] if demo.number in str(message)]
    assert notices and all("(demonstration)" in notice for notice in notices), notices
