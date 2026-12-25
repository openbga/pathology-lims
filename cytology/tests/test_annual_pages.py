"""Annual counts as seen in the browser and in a fresh CSV download."""

import csv
import html
import io
import re
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import day_start, laboratory_date
from catalog.gynecology import create_choice
from catalog.models import GynecologyKind
from clients.services import set_portal_access
from core import demo
from core.audit import record_event
from core.models import AccessRecord
from core.spreadsheets import spreadsheet_text
from cytology import statistics_views
from histology.tests.conftest import he as he
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import issue, supervise

from .correlation_helpers import correlation_cases as correlation_cases
from .primary_helpers import revise, screen

pytestmark = pytest.mark.django_db
ROUTES = ("cytology:statistics", "cytology:statistics-csv")


def main(response):
    """Scope visible figures away from the embedded help and navigation."""
    return response.content.decode().split("<main ", 1)[1].split("</main>", 1)[0]


def visible_rows(response):
    return [
        tuple(
            "" if index == 4 and text == "—" else text
            for index, text in enumerate(
                html.unescape(re.sub(r"<[^>]*>", "", value))
                for value in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row)
            )
        )
        for body in re.findall(r"<tbody>(.*?)</tbody>", main(response), re.S)
        for row in re.findall(r"<tr>(.*?)</tr>", body, re.S)
    ]


def exported_rows(response):
    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv; charset=utf-8"
    assert "no-store" in response["Cache-Control"]
    return list(csv.DictReader(io.StringIO(response.content.decode(), newline="")))


def check_parity(page, download, *, prefix=()):
    reading = page.context["reading"]
    rendered = visible_rows(page)
    assert rendered == [
        (
            row.measure,
            row.code,
            row.label,
            row.screener,
            "" if row.screener_count is None else str(row.screener_count),
            str(row.laboratory_count),
        )
        for row in reading.rows
    ]
    exported = exported_rows(download)
    assert download["Content-Disposition"] == (
        f'attachment; filename="cytology-statistics-{reading.year:04d}.csv"'
    )
    assert list(exported[0]) == [
        "year",
        "zone",
        "start",
        "end_exclusive",
        "calculated_at",
        "partial",
        "demonstration",
        "measure",
        "code",
        "label",
        "screener",
        "screener_count",
        "laboratory_count",
    ]
    expected = [
        tuple(f"Text {text}" if text in prefix else text for text in row) for row in rendered
    ]
    assert [tuple(list(row.values())[7:]) for row in exported] == expected
    assert {tuple(list(row.values())[:7]) for row in exported} == {
        (
            f"{reading.year:04d}",
            reading.zone,
            reading.start.isoformat(),
            reading.end_exclusive.isoformat(),
            reading.calculated_at.isoformat(),
            str(reading.partial).lower(),
            str(reading.demonstration).lower(),
        )
    }
    assert download.content.startswith(b'"year","zone","start","end_exclusive",')
    assert download.content.endswith(b"\r\n")
    assert b"\n" not in download.content.replace(b"\r\n", b"")
    for response in (page, download):
        assert "no-store" in response["Cache-Control"]
        assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
    return reading


def test_current_complete_empty_and_mixed_counts_match_every_export_row(
    client, correlation_cases, signer, supervisor, screener, patient, lab, monkeypatch
):
    # Spacing and Unicode variants can look identical even with different stored names.
    original = correlation_cases.negative()
    reviewer = User.objects.get(username="independent-reviewer")
    raw_names = ('\u200b＝Zoë "Example"', '\u200b＝Zoe\u0308  "Example"')
    names = []
    for person, name in zip((screener, reviewer), raw_names, strict=True):
        User.objects.filter(pk=person.pk).update(first_name=name)
        names.append(f"{name} ({person.username})")
    case = correlation_cases.examined()
    wording = 'Échantillon "X", classification — Example wording'
    choice = create_choice(
        actor=supervisor,
        code="ANNUAL",
        kind=GynecologyKind.INTERPRETATION,
        wording=wording,
        is_unsatisfactory=True,
    )
    screen(screener, case, choice.revisions.get(), correlation_cases.adequacy)
    correlation_cases.assign(case)
    issued = issue(signer, case)
    demonstration = correlation_cases.flagged(demonstration=True)

    now = timezone.now() + timedelta(seconds=1)
    clock = SimpleNamespace(now=lambda: now)
    monkeypatch.setattr(statistics_views, "timezone", clock)
    year = laboratory_date(now).year
    client.force_login(signer)
    page_url, csv_url = map(reverse, ROUTES)
    first_page = client.get(page_url)
    assert "Year to date" in main(first_page)
    assert "Demonstration" not in main(first_page)
    assert first_page.context["form"]["year"].value() == str(year)
    selection = {"year": str(year)}
    assert first_page.context["download_url"] == reverse(ROUTES[1], query=selection)
    current = client.get(page_url, selection)
    download = client.get(csv_url)
    reading = check_parity(current, download, prefix=names)
    assert reading == first_page.context["reading"]
    assert check_parity(first_page, client.get(csv_url, selection), prefix=names) == reading
    assert set(names) <= {row.screener for row in reading.work}
    assert any(row.key == "specimens" and row.screener_count == 0 for row in reading.work)
    totals = {row.key: row.laboratory_count for row in reading.reported}
    assert totals["unsatisfactory"] == totals["unknown"] == 1
    assert totals["reported"] == 2
    assert wording in main(current).replace("&quot;", '"')
    assert 'Échantillon ""X"", classification — Example wording'.encode() in download.content
    for private in (
        patient.number,
        patient.family_name,
        patient.given_names,
        case.number,
        issued.number,
        original.number,
        demonstration.number,
        "Source 1",
    ):
        assert private.encode() not in current.content
        assert private.encode() not in download.content

    earlier = {"year": str(year - 1)}
    empty = client.get(page_url, earlier)
    assert "No recorded activity for this year" in main(empty)
    assert "Year to date" not in main(empty)
    empty_reading = check_parity(empty, client.get(csv_url, earlier))
    assert all(
        row.laboratory_count == 0 and row.screener_count is None for row in empty_reading.rows
    )

    clock.now = lambda: day_start(date(year + 1, 1, 2))
    completed = client.get(page_url, selection)
    assert "Year to date" not in main(completed)
    prior = check_parity(completed, client.get(csv_url, selection), prefix=names)
    assert prior.end_exclusive == day_start(date(year + 1, 1, 1))
    assert prior.rows == reading.rows

    record_event(
        actor=signer, action=demo.SEAL_ACTION, obj=lab, after={"seal": demo.seal_for(lab, signer)}
    )
    sealed = client.get(page_url, selection)
    assert "Demonstration" in main(sealed)
    sealed_reading = check_parity(sealed, client.get(csv_url, selection), prefix=names)
    sealed_total = next(
        row.laboratory_count for row in sealed_reading.reported if row.key == "reported"
    )
    assert sealed_total == 3


def test_csv_distinguishes_escaped_text_from_literal_prefixes_in_names_and_history(
    client, correlation_cases, signer, supervisor, make_user, monkeypatch
):
    names = ("@Example", "Text @Example", "Text Text @Example")
    wording = ("@Category", "Text @Category", "Text Text @Category")
    choice = create_choice(
        actor=supervisor,
        code="ANNUAL",
        kind=GynecologyKind.INTERPRETATION,
        wording=wording[0],
    ).revisions.get()
    for index, (name, label) in enumerate(zip(names, wording, strict=True)):
        if index:
            choice = revise(supervisor, choice, wording=label)
        reader = make_user(f"annual-{index}", "cytotechnologist", first_name=name)
        case = correlation_cases.examined()
        screen(reader, case, choice, correlation_cases.adequacy)
        correlation_cases.assign(case)
        issue(signer, case)

    now = timezone.now() + timedelta(seconds=1)
    monkeypatch.setattr(statistics_views, "timezone", SimpleNamespace(now=lambda: now))
    client.force_login(signer)
    page, download = [client.get(reverse(route)) for route in ROUTES]
    check_parity(page, download, prefix=names + wording)
    assert [
        (code, label, name, laboratory)
        for measure, code, label, name, count, laboratory in visible_rows(page)
        if measure == "Reported cases by category" and count == "1"
    ] == [("ANNUAL", label, name, "1") for name, label in zip(names, wording, strict=True)]
    assert [
        (row["code"], row["label"], row["screener"], row["laboratory_count"])
        for row in exported_rows(download)
        if row["measure"] == "Reported cases by category" and row["screener_count"] == "1"
    ] == [
        ("ANNUAL", f"Text {label}", f"Text {name}", "1")
        for name, label in zip(names, wording, strict=True)
    ]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ({"year": ""}, "Enter a year with four digits"),
        ({"year": "２０２０"}, "Enter a year with four digits"),
        ({"year": " 2020"}, "Enter a year with four digits"),
        ({"year": "0000"}, "Enter the current laboratory year or an earlier year."),
        ({"year": "9999"}, "Enter the current laboratory year or an earlier year."),
        ({"year": ["2020", "2020"]}, "Enter just one year."),
        ({"year": "2020", "case": "Synthetic input"}, "This page accepts only a year."),
    ],
)
def test_invalid_selection_keeps_year_and_yields_no_counts(
    client, signer, query, message, monkeypatch
):
    def fail(*args):
        pytest.fail("Invalid parameters reached the selector")

    monkeypatch.setattr(statistics_views, "statistics_for", fail)
    supervise(signer)
    client.force_login(signer)
    year = query["year"]
    value = year[-1] if isinstance(year, list) else year
    page_url, csv_url = map(reverse, ROUTES)
    page = client.get(page_url, query)
    assert page.status_code == 400
    assert page.context["form"]["year"].value() == value
    assert message in main(page)
    assert "<table" not in main(page) and "Download CSV" not in main(page)
    download = client.get(csv_url, query)
    assert download.status_code == 400
    assert message in download.content.decode()
    assert "Content-Disposition" not in download
    assert b"Synthetic input" not in page.content + download.content


@pytest.mark.parametrize(
    ("now", "query"),
    [
        (datetime(1, 1, 2, tzinfo=UTC), {}),
        (datetime(2020, 1, 2, tzinfo=UTC), {"year": "0001"}),
    ],
    ids=["default", "explicit"],
)
def test_unrepresentable_year_is_an_inline_error_and_csv_has_no_attachment(
    client, signer, settings, monkeypatch, now, query
):
    settings.TIME_ZONE = "Asia/Tokyo"
    monkeypatch.setattr(statistics_views, "timezone", SimpleNamespace(now=lambda: now))
    supervise(signer)
    client.force_login(signer)
    page, download = [client.get(reverse(route), query) for route in ROUTES]
    assert page.status_code == download.status_code == 400
    message = "This year is unavailable in the laboratory time zone."
    assert message in main(page) and download.content.decode() == message
    assert page.context["form"]["year"].value() == "0001"
    assert not page.context["download_url"]
    assert "Content-Disposition" not in download


@pytest.mark.parametrize("zone", ["UTC", "America/New_York"])
def test_year_one_is_available_when_its_bounds_are_representable(
    client, signer, settings, monkeypatch, zone
):
    settings.TIME_ZONE = zone
    now = datetime(2020, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(statistics_views, "timezone", SimpleNamespace(now=lambda: now))
    supervise(signer)
    client.force_login(signer)
    query = {"year": "0001"}
    page, download = [client.get(reverse(route), query) for route in ROUTES]
    assert page.status_code == 200
    assert page.context["form"]["year"].value() == "0001"
    assert page.context["download_url"] == reverse(ROUTES[1], query=query)
    assert "No recorded activity for this year" in main(page)
    reading = check_parity(page, download)
    assert reading.start == day_start(date(1, 1, 1))
    assert reading.end_exclusive == day_start(date(2, 1, 1))


@pytest.mark.parametrize("query", [{}, {"year": "2020"}], ids=["default", "explicit"])
def test_unrelated_value_error_reaches_normal_error_handling(client, signer, monkeypatch, query):
    def fail(*args):
        raise ValueError("Synthetic aggregate failure.")

    monkeypatch.setattr(statistics_views, "statistics_for", fail)
    supervise(signer)
    client.force_login(signer)
    for route in ROUTES:
        with pytest.raises(ValueError, match="Synthetic aggregate failure"):
            client.get(reverse(route), query)


def test_direct_reads_recheck_grant_under_normal_head_and_partial_requests(
    client, signer, supervisor, make_user, accessioner, clinic, clinic_site
):
    urls = list(map(reverse, ROUTES))
    for url in urls:
        assert client.get(url).status_code == 302
    portal = supervise(make_user("annual-client", client=clinic))
    set_portal_access(
        actor=accessioner, user_id=portal.pk, expected_client_id=clinic.pk, sites=[clinic_site]
    )
    accounts = (
        portal,
        supervise(make_user("annual-owner", is_staff=True, is_superuser=True)),
        make_user("annual-admin", "admin"),
        supervisor,
    )
    for account in accounts:
        client.force_login(account)
        for url in urls:
            assert client.get(url, {"year": "invalid"}).status_code == 403
            assert client.head(url).status_code == 403

    supervise(signer)
    client.force_login(signer)
    for url in urls:
        assert client.get(url).status_code == 200
        head = client.head(url)
        assert head.status_code == 200 and head.content == b""
        assert "no-store" in head["Cache-Control"]
        assert client.post(url).status_code == 405

    grant = signer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=signer, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    for url in urls:
        for headers in ({}, {"HX-Request": "true"}, {"X-VR-Form": "1"}):
            response = client.get(url, headers=headers)
            assert response.status_code == 403 and "Content-Disposition" not in response
            assert "no-store" in response["Cache-Control"]
            assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()

    CapabilityEnd.objects.all().delete()
    assert client.get(urls[1]).status_code == 200
    signer.user_permissions.remove(grant)
    assert client.get(urls[1]).status_code == 403
    supervise(signer)
    User.objects.filter(pk=signer.pk).update(is_active=False)
    views = (statistics_views.statistics_page, statistics_views.statistics_csv)
    for view, url in zip(views, urls, strict=True):
        assert client.get(url).status_code == 302
        # The auth middleware normally refuses the session. A previously loaded active account
        # still fails once the endpoint reads current account state in its own snapshot.
        request = RequestFactory().get(url)
        request.user = signer
        with pytest.raises(PermissionDenied):
            view(request)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Étiquette + texte", "Étiquette + texte"),
        ('Notes, "example"', 'Notes, "example"'),
        ("", ""),
        ("Text ", "Text Text "),
        ("Text Text Example", "Text Text Text Example"),
        ("\u200b＝Example", "Text \u200b＝Example"),
        ("\x01\u00a0＋Example", "Text \x01\u00a0＋Example"),
        ("\u2060＠Example", "Text \u2060＠Example"),
        (" －Example", "Text  －Example"),
        ("\tExample", "Text \tExample"),
        ("\rExample", "Text \rExample"),
        ("\nExample", "Text \nExample"),
    ],
)
def test_formula_sensitive_text_is_prefixed_without_normalizing_stored_text(value, expected):
    assert spreadsheet_text(value) == expected
