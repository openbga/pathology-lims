"""Queue, scan and grossing regressions for mixed consultations."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.status import status_of
from catalog.selectors import current_revision
from consultations.tests.arrivals import MARKING, item
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from consultations.tests.test_material import arrive as arrive
from consultations.tests.test_material import assert_stage
from histology.microtomy import prepare_from_part
from histology.selectors import microtomy_queue
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from histology.tests.helpers import accession_case
from histology.tests.test_dashboard import dashboard, figures
from histology.tests.test_staining_review_round3_redraw import main_text
from histology.tests.test_staining_services import cut, done, gross, recut, reject
from reports.stage import SIGNED_OUT
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.consultations import diagnose
from stations.identifiers import resolve
from stations.models import Scan
from stations.selectors import workspace
from stations.tests.helpers import scan, target

pytestmark = pytest.mark.django_db


def listed(response):
    assert response.status_code == 200
    page = response.context["page_obj"]
    rows = {row["block_pk"] for row in page}
    assert page.paginator.count == len(rows)
    return rows


def test_dashboard_links_to_received_blocks_needing_new_slides(
    client, arrive, case, he, histotechnologist, supervisor
):
    bench = histotechnologist
    ordinary, ordinary_aside = gross(supervisor, case, case.parts.first(), ["First", "Set aside"])
    cut(bench, case, ordinary_aside, kind="unstained")
    outside = arrive(
        item("bare", "block"),
        item("rejected", "block"),
        item("aside", "block"),
        item("recut", "block"),
        item("covered", "block"),
        item("rejected-slide", parent_key="rejected"),
        item("recut-slide", parent_key="recut"),
        item("covered-slide", parent_key="covered"),
        item("independent"),
    )
    bare, rejected, aside, again, covered = outside.parts.get().blocks.order_by("number")
    reject(bench, outside, rejected.slides.get(), to_cut_again=False)
    abandoned = again.slides.get()
    reject(bench, outside, abandoned)
    cut(bench, outside, aside, kind="unstained")
    assert_stage(bench, outside, IN_HISTOLOGY)

    queue = reverse("histology:microtomy")
    current = figures(dashboard(client, bench))
    new = current["blocks_to_cut"]
    assert new["url"] == f"{queue}?waiting=first_slides"
    assert new["count"] == 4
    filtered = client.get(new["url"])
    assert listed(filtered) == {ordinary.pk, bare.pk, rejected.pk, aside.pk}
    assert "New slides" in main_text(filtered)
    assert listed(client.get(queue)) == {ordinary.pk, bare.pk, rejected.pk, aside.pk, again.pk}
    assert listed(client.get(queue, {"waiting": "cutting_again"})) == {again.pk}
    recuts = current["slides_to_cut_again"]
    assert recuts["count"] == client.get(recuts["url"]).context["page_obj"].paginator.count == 1

    slides_url = reverse("histology:slides", args=[outside.pk])
    bulk_cut = reverse("histology:cut-case", args=[outside.pk])
    assert f'href="{bulk_cut}"' in client.get(slides_url).content.decode()
    batch = client.get(bulk_cut)
    assert batch.status_code == 200
    assert [row["block"].value() for row in batch.context["counts"]] == [bare.pk]
    assert "Block A1" in main_text(batch)
    for block in (rejected, aside):
        individual = reverse("histology:cut", args=[outside.pk, block.pk])
        assert f'href="{individual}"' in client.get(slides_url).content.decode()
        assert client.get(individual).status_code == 200

    replacement = recut(bench, outside, abandoned)
    assert replacement.replaces_id == abandoned.pk
    assert listed(client.get(queue, {"waiting": "cutting_again"})) == set()
    pending = [replacement] + [cut(bench, outside, block)[0] for block in (bare, rejected, aside)]
    assert listed(client.get(new["url"])) == {ordinary.pk}
    assert f'href="{bulk_cut}"' not in client.get(slides_url).content.decode()
    assert_stage(bench, outside, IN_HISTOLOGY)
    done(bench, outside, *pending)
    assert_stage(bench, outside, READY_FOR_REVIEW)
    assert (covered.slides.get().cut_at, ordinary_aside.slides.get().kind) == (None, "unstained")


def test_blocks_to_cut_uses_received_time_for_incoming_material(
    client, arrive, case, histotechnologist, supervisor
):
    [ordinary] = gross(supervisor, case, case.parts.first(), ["Local block"])
    initial = figures(dashboard(client, histotechnologist))["blocks_to_cut"]
    assert initial["count"] == 1 and initial["oldest_at"] == ordinary.created_at
    received_at = timezone.now() - timedelta(days=4)
    consultation = arrive(
        item(kind="block"), received_at=received_at, collected_on=timezone.localdate(received_at)
    )
    block = consultation.parts.get().blocks.get()
    receipt = block.receipt_line
    assert receipt.received_at == received_at < ordinary.created_at < block.created_at
    response = dashboard(client, histotechnologist)
    figure = figures(response)["blocks_to_cut"]
    assert figure["count"] == 2 and figure["oldest_at"] == receipt.received_at
    assert "Oldest created or received" in main_text(response)
    assert listed(client.get(figure["url"])) == {ordinary.pk, block.pk}


def test_mixed_microtomy_filter_queries_do_not_grow_with_the_count(
    client, arrive, histotechnologist
):
    def add():
        case = arrive(item(kind="block"))
        return case.parts.get().blocks.get().pk

    client.force_login(histotechnologist)
    url = reverse("histology:microtomy")
    client.get(url)  # Establish the signed-in session and its initial settings.
    first = add()
    with CaptureQueriesContext(connection) as one:
        assert listed(client.get(url, {"waiting": "first_slides"})) == {first}
    further = {add() for _ in range(8)}
    with CaptureQueriesContext(connection) as many:
        assert listed(client.get(url, {"waiting": "first_slides"})) == further | {first}
    assert len(many) == len(one)


def test_signed_consultation_stays_out_of_microtomy(
    arrive, histotechnologist, supervisor, signer, lab, synthetic_pdf
):
    case = arrive(item(kind="block"), item("linked", parent_key="a"))
    diagnose(case, signer, supervisor)
    sign(signer, case)
    assert status_of(histotechnologist, case) == SIGNED_OUT
    assert not microtomy_queue(histotechnologist).exists()


def test_staining_workspace_shows_only_a_selected_slides_physical_origin(
    client, arrive, he, histotechnologist
):
    bench = histotechnologist
    revision = current_revision(he).pk
    case = arrive(
        item(kind="tissue"),
        item("received-block", "block"),
        item("independent", stain_revision=revision),
        item("linked", parent_key="received-block", stain_revision=revision),
    )
    part = case.parts.get()
    block = part.blocks.get()
    incoming = part.slides.get(block=None)
    linked = block.slides.get()
    [local_linked] = cut(bench, case, block)
    [local_direct] = prepare_from_part(
        actor=bench, case_id=case.pk, part_id=part.pk, first=2, count=1, kind="touch", stain=he
    )
    client.force_login(bench)
    for slide, suffix, origin, label in (
        (linked, "A1-1", f"{part.label}1", "From block"),
        (local_linked, "A1-2", f"{part.label}1", "From block"),
        (local_direct, "A-2", part.label, "From part"),
        (incoming, "A-1", None, None),
    ):
        identifier = f"{case.number}-{suffix}"
        scope = target(case, "staining", slide)
        expected = workspace(bench, **scope)
        assert expected.source.identifier == identifier
        assert resolve(bench, identifier).pk == slide.pk
        assert scan(bench, scope, part.label).outcome == "mismatch"
        assert scan(bench, scope, identifier).outcome == "matched"
        matches = Scan.objects.filter(case=case, source_id=slide.pk, outcome="matched")
        matched = matches.get()
        assert (matched.scanned_id, matched.actor_id) == (slide.pk, bench.pk)
        page = client.get(reverse("stations:check", kwargs=scope))
        assert page.status_code == 200
        assert identifier in main_text(page)
        assert MARKING.strip() not in main_text(page)
        assert (expected.origin.identifier if expected.origin else None) == origin
        if label:
            assert f"{label} {origin}" in main_text(page)
        else:
            assert "From part" not in main_text(page) and "From block" not in main_text(page)


def test_grossing_omits_legacy_container_label_for_a_marked_receipt(
    client, arrive, accessioner, accession_args, punch, formalin, supervisor, histotechnologist
):
    consultation = arrive(item(kind="tissue"))
    ordinary = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {
                    "site_text": "Example site",
                    "procedure": punch,
                    "fixative": formalin,
                    "container_label": "Synthetic local marking",
                }
            ]
        ),
    )
    for reader in (supervisor, histotechnologist):
        client.force_login(reader)
        received_page = client.get(reverse("histology:case", args=[consultation.pk]))
        ordinary_page = client.get(reverse("histology:case", args=[ordinary.pk]))
        assert received_page.status_code == ordinary_page.status_code == 200
        assert "Containers" in main_text(received_page)
        assert "Container label" not in main_text(received_page)
        assert MARKING.strip() not in main_text(received_page)
        assert "Synthetic local marking" not in main_text(ordinary_page)
        text = main_text(ordinary_page)
        if reader == supervisor:
            assert "Container label Reveal container label" in text
        else:
            assert "Container label Recorded" in text
            assert "Reveal container label" not in text
