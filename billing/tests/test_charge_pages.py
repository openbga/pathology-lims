"""The charge pages: Charge rules, a case's Charge lines, the Charge lines list, Charge exports and
an export's file; the case page's panel, the case list's Charge line filter and Billing's figures.
Synthetic data and invented codes only."""

import csv
import datetime
import html
import io
import re
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from billing import charges, rules, selectors, services
from billing.models import ChargeEvent, ChargeExport, ChargeLine, ChargeRule, LineState
from billing.selectors import signed_cutoff
from cases.days import day_start
from cases.turnaround import Turnaround
from core.models import AccessKind, AccessRecord, AuditEvent
from patients.models import Patient

pytestmark = pytest.mark.django_db

FAMILY_NAME = "Zzfamily"  # the patient fixture's family name is checked in the file below


def text(response):
    return html.unescape(response.content.decode())


def lines_url(case):
    return reverse("billing:case-lines", args=[case.pk])


@pytest.fixture
def block_rule(supervisor):
    return rules.create_rule(
        actor=supervisor, event=ChargeEvent.BLOCK, code="ZZ-BLK", description="Demo block charge"
    )


@pytest.fixture
def signed_rule(supervisor):
    return rules.create_rule(
        actor=supervisor,
        event=ChargeEvent.SIGNED_OUT,
        code="ZZ-SIGN",
        description="Demo interpretation charge",
        component="Professional",
    )


def panel(response):
    [shown] = [
        extra["panel"]
        for extra in response.context["case_panels"]
        if extra["template"] == "billing/_case_panel.html"
    ]
    return shown


# --- Rules --------------------------------------------------------------------------------------


def test_a_keeper_adds_a_rule_on_its_page_and_billing_reads_it(
    client, supervisor, biller, histotechnologist, he
):
    client.force_login(supervisor)
    response = client.post(
        reverse("billing:rule-create"),
        {
            "event": "stain",
            "stain": he.pk,
            "procedure": "",
            "code": "ZZ-HE",
            "description": "Demo routine stain",
            "units": "1",
            "component": "Technical",
        },
    )
    assert response.status_code == 302
    made = ChargeRule.objects.get()
    assert (made.stain, made.component) == (he, "Technical")
    response = client.post(
        reverse("billing:rule-edit", args=[made.pk]),
        {
            "expected_revision": "1",
            "code": "ZZ-HE",
            "description": "Demo routine stain",
            "units": "2",
            "component": "Technical",
            "is_active": "on",
            "reason": "Two units per slide",
        },
    )
    assert response.status_code == 302 and ChargeRule.objects.get().units == 2

    client.force_login(biller)
    response = client.get(reverse("billing:rules"))
    assert response.status_code == 200
    body = text(response)
    assert "Stain: Hematoxylin and eosin" in body and "Two units per slide" in body
    assert not response.context["can_keep"]
    assert client.get(reverse("billing:rule-create")).status_code == 403

    client.force_login(histotechnologist)
    assert client.get(reverse("billing:rules")).status_code == 403


def test_a_stain_rule_without_its_stain_is_refused_on_the_form(client, supervisor):
    client.force_login(supervisor)
    response = client.post(
        reverse("billing:rule-create"),
        {"event": "stain", "code": "ZZ-S", "description": "Stain", "units": "1"},
    )
    assert response.status_code == 200 and "stain" in response.context["form"].errors
    assert not ChargeRule.objects.exists()


# --- A case's lines -----------------------------------------------------------------------------


def test_billing_makes_reviews_adds_and_voids_lines_on_the_case_page(
    client, signed, block_rule, signed_rule, biller
):
    case = signed.case
    client.force_login(biller)
    response = client.get(lines_url(case))
    assert response.status_code == 200 and response.context["can_make"]
    assert "No charge lines yet" in text(response)
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).exists()

    response = client.post(reverse("billing:lines-make", args=[case.pk]))
    assert response.status_code == 302 and response["Location"] == lines_url(case)
    assert ChargeLine.objects.filter(case=case).count() == 2
    response = client.get(lines_url(case))
    body = text(response)
    assert f"{case.number}-A1" in body and "Mark 2 lines reviewed" in body
    assert sorted(response.context["to_review"]) == sorted(
        ChargeLine.objects.values_list("pk", flat=True)
    )

    block_line = ChargeLine.objects.get(code="ZZ-BLK")
    void = reverse("billing:line-void", args=[case.pk, block_line.pk])
    assert client.post(void, {"reason": ""}).status_code == 200  # a reason is required
    assert client.post(void, {"reason": "Block not charged"}).status_code == 302
    block_line.refresh_from_db()
    assert block_line.state == LineState.VOIDED

    signed_line = ChargeLine.objects.get(code="ZZ-SIGN")
    response = client.post(
        reverse("billing:lines-review", args=[case.pk]), {"lines": [block_line.pk]}
    )
    assert response.status_code == 302
    assert not ChargeLine.objects.filter(reviewed_at__isnull=False).exists()  # refused
    client.post(reverse("billing:lines-review", args=[case.pk]), {"lines": [signed_line.pk]})
    signed_line.refresh_from_db()
    assert signed_line.state == LineState.READY

    response = client.post(
        reverse("billing:line-add", args=[case.pk]),
        {
            "code": "ZZ-COURIER",
            "description": "Courier pickup",
            "units": "1",
            "component": "",
            "service_date": "2026-12-01",
            "reason": "Pickup requested by the clinic",
        },
    )
    assert response.status_code == 302
    added = ChargeLine.objects.get(code="ZZ-COURIER")
    assert added.added_reason == "Pickup requested by the clinic"
    # A void page of a voided line offers no form.
    response = client.get(void)
    assert response.context["form"] is None and charges.VOIDED in text(response)


def test_the_case_page_buttons_post_the_lines_shown_to_review(
    client, signed, block_rule, signed_rule, biller
):
    """Make lines from rules and Mark reviewed, posted as the page draws them, the browser's way."""

    def posted(body, url):
        [form] = re.findall(rf'<form method="post" action="{re.escape(url)}".*?</form>', body, re.S)
        inputs = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form)
        assert any(name == "csrfmiddlewaretoken" for name, _ in inputs)
        return form, [value for name, value in inputs if name == "lines"]

    case = signed.case
    make = reverse("billing:lines-make", args=[case.pk])
    review = reverse("billing:lines-review", args=[case.pk])
    client.force_login(biller)
    body = text(client.get(lines_url(case)))
    form, lines = posted(body, make)
    assert "Make lines from rules" in form and lines == []
    assert review not in body  # nothing to review yet
    client.post(make)

    shown = ChargeLine.objects.filter(case=case).values_list("pk", flat=True)
    form, lines = posted(text(client.get(lines_url(case))), review)
    assert "Mark 2 lines reviewed" in form
    assert sorted(map(int, lines)) == sorted(shown)
    client.post(review, {"lines": lines})
    assert {line.state for line in ChargeLine.objects.filter(case=case)} == {LineState.READY}
    assert review not in text(client.get(lines_url(case)))


def test_the_keeper_reads_a_case_lines_and_other_roles_are_refused(
    client, signed, block_rule, biller, supervisor, histotechnologist, portal_user
):
    charges.make_lines(actor=biller, case_id=signed.case.pk)
    client.force_login(supervisor)
    response = client.get(lines_url(signed.case))
    assert response.status_code == 200 and not response.context["can_bill"]
    assert not response.context["can_make"]
    assert reverse("billing:lines-make", args=[signed.case.pk]) not in text(response)
    assert client.post(reverse("billing:lines-make", args=[signed.case.pk])).status_code == 403
    client.force_login(histotechnologist)
    assert client.get(lines_url(signed.case)).status_code == 403
    client.force_login(portal_user)
    assert client.get(lines_url(signed.case)).status_code in (302, 403)
    assert client.get(reverse("billing:lines")).status_code in (302, 403)


def test_the_case_panel_counts_the_lines_for_billing_and_the_keepers(
    client, signed, block_rule, biller, supervisor, histotechnologist
):
    charges.make_lines(actor=biller, case_id=signed.case.pk)
    detail = reverse("cases:detail", args=[signed.case.pk])
    client.force_login(biller)
    totals = panel(client.get(detail)).charges
    assert (totals.lines, totals.to_review, totals.ready) == (1, 1, 0)
    client.force_login(supervisor)
    assert panel(client.get(detail)).charges.lines == 1
    client.force_login(histotechnologist)
    response = client.get(detail)
    assert panel(response).charges is None
    assert lines_url(signed.case) not in response.content.decode()


# --- The list, the exports and the file ---------------------------------------------------------


def test_the_list_filters_by_state_and_keeps_its_query_budget(
    client, signed, block_rule, signed_rule, biller
):
    case = signed.case
    made = charges.make_lines(actor=biller, case_id=case.pk)
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[made[0].pk])
    client.force_login(biller)
    listed = client.get(reverse("billing:lines"), {"state": "ready"})
    assert [row["line"].pk for row in listed.context["page_obj"]] == [made[0].pk]
    listed = client.get(reverse("billing:lines"), {"state": "to_review"})
    assert [row["line"].pk for row in listed.context["page_obj"]] == [made[1].pk]
    with CaptureQueriesContext(connection) as small:
        client.get(reverse("billing:lines"))
    for index in range(30):
        charges.add_line(
            actor=biller,
            case_id=case.pk,
            code=f"ZZ-{index}",
            description="Extra",
            units=1,
            component="",
            service_date=datetime.date(2026, 12, 1),
            reason="Testing the list",
        )
    with CaptureQueriesContext(connection) as large:
        response = client.get(reverse("billing:lines"))
    assert response.context["page_obj"].paginator.count == 32
    assert len(large) <= len(small)


def test_an_export_file_holds_patient_and_coverage_details_and_is_a_reveal(
    client, signed, block_rule, signed_rule, biller, viewer_biller
):
    case = signed.case
    services.record_details(
        actor=viewer_biller,
        case_id=case.pk,
        expected_revision=0,
        bill_to="payer",
        payer="Synthetic Health Plan",
        member_number="ZZMBR-41",
    )
    made = charges.make_lines(actor=biller, case_id=case.pk)
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[line.pk for line in made])
    day = made[0].service_date

    client.force_login(biller)
    response = client.get(reverse("billing:exports"))
    assert response.status_code == 200 and not response.context["can_export"]
    assert response.context["ready"] == 2
    assert client.get(reverse("billing:export-create")).status_code == 403

    client.force_login(viewer_biller)
    form = {"period_from": day.isoformat(), "period_to": day.isoformat()}
    response = client.post(reverse("billing:export-create"), form)
    assert response.status_code == 302
    export = ChargeExport.objects.get()
    assert export.line_count == 2
    response = client.post(reverse("billing:export-create"), form)
    assert charges.NOTHING_READY in text(response)

    file_url = reverse("billing:export-file", args=[export.pk])
    response = client.get(file_url)
    assert response.status_code == 200 and response["Content-Type"].startswith("text/csv")
    assert "no-store" in response["Cache-Control"]
    rows = list(csv.reader(io.StringIO(response.content.decode())))
    heading, *body = rows
    assert len(body) == 2 and heading[:3] == ["Export", "Line", "Case number"]
    record = dict(zip(heading, body[0], strict=True))
    assert record["Case number"] == case.number
    assert record["Patient number"] == case.patient.number
    assert record["Family name"] == case.patient.family_name
    assert record["Member number"] == "ZZMBR-41" and record["Bill to"] == "Payer"
    assert AccessRecord.objects.filter(
        account=viewer_biller,
        kind=AccessKind.REVEALED,
        object_type="cases.case",
        object_id=str(case.pk),
        patient_at_read_id=case.patient_id,
    ).exists()
    assert AccessRecord.objects.filter(
        kind=AccessKind.FILE, object_type="billing.chargeexport", object_id=str(export.pk)
    ).exists()
    # The audit event holds the line ids and the period, never a patient's details.
    [event] = AuditEvent.objects.filter(action="chargeexport.created")
    assert case.patient.family_name not in str(event.after)

    client.force_login(biller)
    assert client.get(file_url).status_code == 403


def test_an_export_reads_only_the_patient_columns_it_writes(
    signed, block_rule, biller, viewer_biller
):
    case, patient = signed.case, signed.case.patient
    Patient.objects.filter(pk=patient.pk).update(
        other_names="Zzothername",
        birth_date_estimated=True,
        address_line1="1 Example Street",
        address_line2="Unit 2",
        city="Exampleton",
        region="Example Region",
        postal_code="EX-100",
        country="Exampleland",
    )
    patient.refresh_from_db()
    made = charges.make_lines(actor=biller, case_id=case.pk)
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[line.pk for line in made])
    day = made[0].service_date
    export = charges.export_lines(actor=viewer_biller, period_from=day, period_to=day)

    with CaptureQueriesContext(connection) as queries:
        (heading, *body), cases = selectors.export_rows(export)
    record = dict(zip(heading, body[0], strict=True))
    assert cases == {case.pk: patient.pk}
    assert (
        record.items()
        >= {
            "Patient number": patient.number,
            "Family name": patient.family_name,
            "Given names": patient.given_names,
            "Date of birth": patient.birth_date.isoformat(),
            "Date of birth estimated": "yes",
            "Street address": "1 Example Street",
            "Apartment, building or PO box": "Unit 2",
            "City or town": "Exampleton",
            "State, province or region": "Example Region",
            "Postal code": "EX-100",
            "Country": "Exampleland",
        }.items()
    )
    table = Patient._meta.db_table
    read = set(re.findall(rf'"{table}"\."(\w+)"', " ".join(q["sql"] for q in queries)))
    assert read - {"id"} == {
        "number",
        "family_name",
        "given_names",
        "birth_date",
        "birth_date_estimated",
        "address_line1",
        "address_line2",
        "city",
        "region",
        "postal_code",
        "country",
    }


def test_a_cell_a_spreadsheet_would_read_as_a_formula_is_kept_as_text(
    client, signed, viewer_biller, biller
):
    line = charges.add_line(
        actor=biller,
        case_id=signed.case.pk,
        code="ZZ-1",
        description="=HYPERLINK(1)",
        units=1,
        component="",
        service_date=datetime.date(2026, 12, 1),
        reason="Testing",
    )
    charges.review_lines(actor=biller, case_id=signed.case.pk, line_ids=[line.pk])
    export = charges.export_lines(
        actor=viewer_biller,
        period_from=datetime.date(2026, 12, 1),
        period_to=datetime.date(2026, 12, 1),
    )
    client.force_login(viewer_biller)
    body = client.get(reverse("billing:export-file", args=[export.pk])).content.decode()
    assert '"=HYPERLINK(1)"' not in body and "HYPERLINK(1)" in body


# --- The case list filter and the figures -------------------------------------------------------


def test_the_cutoff_is_the_start_of_the_working_day_before_today():
    # Monday 2026-12-07; Friday and Monday the working days around a weekend.
    monday = datetime.datetime(2026, 12, 7, 15, tzinfo=datetime.UTC)
    week = Turnaround(weekdays=frozenset(range(5)), holidays=frozenset(), targets={})
    assert signed_cutoff(monday, week) == day_start(datetime.date(2026, 12, 4))
    unset = Turnaround(weekdays=frozenset(), holidays=frozenset(), targets={})
    assert signed_cutoff(monday, unset) == day_start(datetime.date(2026, 12, 6))
    holiday = Turnaround(
        weekdays=frozenset(range(5)), holidays=frozenset({datetime.date(2026, 12, 4)}), targets={}
    )
    assert signed_cutoff(monday, holiday) == day_start(datetime.date(2026, 12, 3))


def test_the_figures_count_the_lists_they_open(client, signed, block_rule, signed_rule, biller):
    client.force_login(biller)
    dashboard = client.get(reverse("dashboard"))
    figures = {item["key"]: item for item in dashboard.context["figures"]}
    assert figures["charge_lines_to_review"]["count"] == 0
    assert figures["signed_cases_without_charge"]["count"] == 0  # signed today: not yet late

    later = timezone.now() + datetime.timedelta(minutes=1)
    with patch("billing.selectors.signed_cutoff", return_value=later):
        figures = {
            item["key"]: item for item in client.get(reverse("dashboard")).context["figures"]
        }
        late = figures["signed_cases_without_charge"]
        assert late["count"] == 1 and late["oldest_word"] == "signed out"
        listed = client.get(late["url"])
        assert listed.context["page_obj"].paginator.count == 1

    made = charges.make_lines(actor=biller, case_id=signed.case.pk)
    charges.review_lines(actor=biller, case_id=signed.case.pk, line_ids=[made[0].pk])
    with patch("billing.selectors.signed_cutoff", return_value=later):
        figures = {
            item["key"]: item for item in client.get(reverse("dashboard")).context["figures"]
        }
        assert figures["signed_cases_without_charge"]["count"] == 0
    to_review, ready = figures["charge_lines_to_review"], figures["ready_lines_not_exported"]
    assert (to_review["count"], ready["count"]) == (1, 1)
    assert to_review["oldest_at"] == day_start(made[1].service_date)
    for item in (to_review, ready):
        assert client.get(item["url"]).context["page_obj"].paginator.count == item["count"]


def test_portal_accounts_open_none_of_the_charge_pages(
    client, signed, block_rule, biller, viewer_biller, portal_user
):
    case = signed.case
    [line] = charges.make_lines(actor=biller, case_id=case.pk)
    charges.review_lines(actor=biller, case_id=case.pk, line_ids=[line.pk])
    export = charges.export_lines(
        actor=viewer_biller, period_from=line.service_date, period_to=line.service_date
    )
    client.force_login(portal_user)
    for url in (
        lines_url(case),
        reverse("billing:line-add", args=[case.pk]),
        reverse("billing:line-void", args=[case.pk, line.pk]),
        reverse("billing:lines"),
        reverse("billing:rules"),
        reverse("billing:rule-create"),
        reverse("billing:rule-edit", args=[block_rule.pk]),
        reverse("billing:exports"),
        reverse("billing:export-create"),
        reverse("billing:export-file", args=[export.pk]),
    ):
        assert client.get(url).status_code == 403, url
    for url in (
        reverse("billing:lines-make", args=[case.pk]),
        reverse("billing:lines-review", args=[case.pk]),
    ):
        assert client.post(url, {"lines": [line.pk]}).status_code == 403, url
    assert not AccessRecord.objects.filter(account=portal_user).exists()


@pytest.mark.confirmation
def test_with_the_rule_on_an_export_file_asks_first_and_reveals_nothing(
    client, make_user, signed, biller, block_rule
):
    from cases.tests.conftest import PASSWORD
    from core.models import RevealConfirmationRule

    holder = make_user("exporter-confirming", "billing", grant=True)
    [line] = charges.make_lines(actor=biller, case_id=signed.case.pk)
    charges.review_lines(actor=biller, case_id=signed.case.pk, line_ids=[line.pk])
    export = charges.export_lines(
        actor=holder, period_from=line.service_date, period_to=line.service_date
    )
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    response = client.post(
        reverse("account_login"), {"login": holder.username, "password": PASSWORD}
    )
    assert response.status_code == 302
    response = client.get(reverse("billing:export-file", args=[export.pk]))
    assert response.status_code == 302
    assert response["Location"].startswith("/account/confirm-reveal/")
    assert not response.get("Content-Disposition")
    assert not AccessRecord.objects.filter(account=holder).exclude(kind=AccessKind.RECORD).exists()
