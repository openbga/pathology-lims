"""The Retention rules page, the case page's Retention panel and the hold forms."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import AccessKind, AccessRecord, AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import block_label, slide_label
from reports.tests.conftest import sign
from retention import services
from retention.dates import add_period
from retention.models import RetentionHold, RetentionRule

pytestmark = pytest.mark.django_db

RULES = reverse("retention:rules")


def rule(actor, item_type, amount, unit="years", starts_from="receipt", source="Policy RP-1"):
    return services.create_rule(
        actor=actor,
        item_type=item_type,
        amount=amount,
        unit=unit,
        starts_from=starts_from,
        source=source,
    )


def iso(day):
    return day.isoformat().encode()


def panel(response):
    """The case page's Retention panel as drawn."""
    [shown] = [
        extra["panel"]
        for extra in response.context["case_panels"]
        if extra["template"] == "retention/_case_panel.html"
    ]
    return shown


def test_every_staff_role_reads_the_rules_and_only_keepers_change_them(
    client, supervisor, pathologist, portal_user
):
    assert client.get(RULES).status_code == 302
    client.force_login(portal_user)
    assert client.get(RULES).status_code == 403
    client.force_login(pathologist)
    response = client.get(RULES)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert b"No rules yet" in response.content and b"Items without a rule" in response.content
    assert f'href="{reverse("retention:rule-create")}"'.encode() not in response.content
    assert client.get(reverse("retention:rule-create")).status_code == 403
    form = {"item_type": "block", "amount": "2", "unit": "years", "starts_from": "receipt"}
    assert client.post(reverse("retention:rule-create"), {**form, "source": "X"}).status_code == 403
    assert not RetentionRule.objects.exists()

    client.force_login(supervisor)
    assert f'href="{reverse("retention:rule-create")}"'.encode() in client.get(RULES).content
    response = client.post(reverse("retention:rule-create"), {**form, "source": "Policy RP-1"})
    assert response.status_code == 302 and response["Location"] == RULES
    created = RetentionRule.objects.get()
    response = client.get(RULES)
    assert b"2 years from receipt in the laboratory" in response.content
    assert b"Rule added: Blocks" in response.content
    edit = reverse("retention:rule-edit", args=[created.pk])
    assert edit.encode() in response.content
    client.force_login(pathologist)
    assert client.get(edit).status_code == 403


def test_a_stale_or_empty_rule_edit_keeps_the_typing_and_names_the_problem(client, supervisor):
    created = rule(supervisor, "report", 10, starts_from="report")
    edit = reverse("retention:rule-edit", args=[created.pk])
    services.update_rule(
        actor=supervisor, rule_id=created.pk, expected_revision=1, reason="Longer", amount=20
    )
    client.force_login(supervisor)
    form = {
        "expected_revision": "1",
        "amount": "25",
        "unit": "years",
        "starts_from": "report",
        "source": "Policy RP-1",
        "is_active": "on",
        "reason": "Stale",
    }
    response = client.post(edit, form)
    assert response.status_code == 200
    assert b"This rule changed" in response.content and b'value="25"' in response.content
    response = client.post(edit, {**form, "expected_revision": "2", "amount": "20"})
    assert b"Change at least one detail" in response.content
    response = client.post(edit, {**form, "expected_revision": "2", "is_active": ""})
    assert response.status_code == 302
    created.refresh_from_db()
    assert not created.is_active and created.revision == 3
    response = client.get(RULES)
    assert b"Retired" in response.content and b"Rule changed: Reports" in response.content


def test_the_case_page_shows_each_item_until_the_latest_date_of_its_rules(
    client, case, material, supervisor, he
):
    received = timezone.localdate(case.received_at)
    rule(supervisor, "block", 2)
    rule(supervisor, "block", 20, starts_from="collection")
    rule(supervisor, "histology_slide", 10)
    rule(supervisor, "requisition", 2, unit="years")
    rule(supervisor, "residual_tissue", 14, unit="days")
    rule(supervisor, "cytology_slide", 5)
    client.force_login(supervisor)
    path = reverse("cases:detail", args=[case.pk])
    with CaptureQueriesContext(connection) as small:
        response = client.get(path)
    assert response.status_code == 200
    shown = panel(response)
    rows = {row.identifier: row for row in shown.rows}
    designator = material.part.designator
    block = rows[block_label(case.number, designator, material.block.number)]
    assert block.kept.until == add_period(case.collected_on, 20, "years")
    assert block.kept.basis == "20 years from collection"
    for slide in (material.slide, material.aside, material.direct):
        block_number = slide.block.number if slide.block_id else None
        row = rows[slide_label(case.number, designator, block_number, slide.number)]
        assert row.label == "Histopathology slide"
        assert row.kept.until == add_period(received, 10, "years")
    assert rows[case.number].kept.until == add_period(received, 2, "years")
    part = rows[material.part.label]
    assert part.label == "Residual tissue" and part.kept.until is None
    assert part.kept.waits == "sign-out"
    content = response.content
    assert iso(add_period(case.collected_on, 20, "years")) in content
    assert b"After sign-out" in content and b"Place retention hold" in content
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 30)],
        kind="initial",
        stain=he.pk,
    )
    with CaptureQueriesContext(connection) as large:
        assert client.get(path).status_code == 200
    assert len(large) <= len(small)


def test_a_signed_case_dates_its_report_and_tissue_from_the_signing(
    client, drafted, supervisor, signer
):
    rule(supervisor, "report", 10, starts_from="report")
    rule(supervisor, "residual_tissue", 14, unit="days", starts_from="report")
    rule(supervisor, "requisition", 3, starts_from="report")
    sign(signer, drafted)
    signed = timezone.localdate()
    client.force_login(supervisor)
    shown = panel(client.get(reverse("cases:detail", args=[drafted.pk])))
    [report] = [row for row in shown.rows if row.item_type == "report"]
    assert report.identifier.endswith("-R1")
    assert report.kept.until == add_period(signed, 10, "years")
    tissue = [row for row in shown.rows if row.item_type == "residual_tissue"]
    assert tissue and all(row.kept.until == add_period(signed, 14, "days") for row in tissue)
    [requisition] = [row for row in shown.rows if row.item_type == "requisition"]
    assert requisition.kept.until == add_period(signed, 3, "years")


def test_a_keeper_places_and_releases_a_hold_from_the_case_page(
    client, case, material, supervisor, pathologist
):
    place = reverse("retention:hold-place", args=[case.pk])
    release = reverse("retention:hold-release", args=[case.pk])
    detail = reverse("cases:detail", args=[case.pk])
    client.force_login(pathologist)
    response = client.get(detail)
    assert panel(response).can_keep is False and f'href="{place}"'.encode() not in response.content
    assert client.get(place).status_code == 403
    assert client.post(place, {"reason": "Not allowed"}).status_code == 403

    client.force_login(supervisor)
    assert client.get(reverse("retention:hold-place", args=[case.pk + 1000])).status_code == 404
    response = client.get(place)
    assert response.status_code == 200 and b"What a hold does" in response.content
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_id=str(case.pk), account=supervisor
    ).exists()
    response = client.post(place, {"reason": "  "})
    assert response.status_code == 200 and not RetentionHold.objects.exists()
    response = client.post(place, {"reason": "Litigation notice"})
    assert response.status_code == 302 and response["Location"].startswith(detail)
    response = client.get(detail)
    assert panel(response).hold.reason == "Litigation notice"
    assert b"Litigation notice" in response.content
    assert f'href="{release}"'.encode() in response.content
    assert b"already on a retention hold" in client.get(place).content
    hold = RetentionHold.objects.get()
    response = client.get(release)
    assert response.context["form"]["hold"].value() == hold.pk
    response = client.post(release, {"hold": hold.pk, "reason": "Notice withdrawn"})
    assert response.status_code == 302
    response = client.get(detail)
    assert panel(response).hold is None and panel(response).released[0].release_reason == (
        "Notice withdrawn"
    )
    assert b"Notice withdrawn" in response.content
    assert b"no retention hold to release" in client.get(release).content
    actions = set(
        AuditEvent.objects.filter(action__startswith="retentionhold.").values_list(
            "action", flat=True
        )
    )
    assert actions == {"retentionhold.placed", "retentionhold.released"}


def test_a_stale_release_names_the_change(client, case, supervisor):
    hold = services.place_hold(actor=supervisor, case_id=case.pk, reason="First")
    services.release_hold(actor=supervisor, case_id=case.pk, hold_id=hold.pk, reason="Ended")
    services.place_hold(actor=supervisor, case_id=case.pk, reason="Second")
    client.force_login(supervisor)
    response = client.post(
        reverse("retention:hold-release", args=[case.pk]), {"hold": hold.pk, "reason": "Old form"}
    )
    assert response.status_code == 200 and b"retention hold changed" in response.content
    assert RetentionHold.objects.filter(released_at__isnull=True).count() == 1


def test_a_cancelled_case_counts_report_rules_from_its_cancellation(
    client, case, material, supervisor, accessioner
):
    from cases.tests.issued import cancel_case

    rule(supervisor, "block", 10, starts_from="report")
    rule(supervisor, "residual_tissue", 14, unit="days", starts_from="report")
    rule(supervisor, "requisition", 2)
    cancel_case(actor=accessioner, case_id=case.pk, reason="Duplicate accession")
    cancelled = timezone.localdate()
    client.force_login(supervisor)
    shown = panel(client.get(reverse("cases:detail", args=[case.pk])))
    kinds = {row.item_type: row.kept for row in shown.rows}
    assert kinds["block"].until == add_period(cancelled, 10, "years")
    assert kinds["residual_tissue"].until == add_period(cancelled, 14, "days")
    assert kinds["requisition"].until == add_period(
        timezone.localdate(case.received_at), 2, "years"
    )
    slides = [row.kept for row in shown.rows if row.item_type == "histology_slide"]
    assert slides and all(kept.until is None and not kept.waits for kept in slides)


def test_a_hold_placed_meanwhile_keeps_the_typing_and_names_the_change(client, case, supervisor):
    place = reverse("retention:hold-place", args=[case.pk])
    client.force_login(supervisor)
    assert client.get(place).status_code == 200
    services.place_hold(actor=supervisor, case_id=case.pk, reason="Placed by a colleague")
    response = client.post(place, {"reason": "My own reason"})
    assert response.status_code == 200
    assert b"retention hold changed" in response.content and b"My own reason" in response.content
    assert b"already on a retention hold" in response.content
    response = client.post(place, {"reason": ""})
    assert response.context["form"].errors and response.context["blocked"]
    assert RetentionHold.objects.filter(case=case).count() == 1
