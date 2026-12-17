"""Ordinary civil times at the release writer, the PostgreSQL rule, and the report reader (review
round 3, the reviewer's module adopted; SO15: one grammar for a stored instant)."""

import re
from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.urls import reverse

from core import signoffs
from reports import content
from reports.models import ReportVersion
from reports.render import render_pdf
from reports.tests.conftest import *  # noqa: F403 - synthetic laboratory fixtures
from reports.tests.conftest import sign
from reports.tests.test_database import at_commit, insert_file, insert_version

pytestmark = pytest.mark.django_db
RECEIVED = datetime(2024, 12, 31, 23, 0, 0, 123456, tzinfo=UTC)
MONROVIA_RECEIPT = datetime(1971, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def received(request):
    """Supply a known receipt to the ordinary accession service."""
    return getattr(request, "param", RECEIVED)


@pytest.mark.parametrize(
    ("zone", "instant", "shown"),
    [
        (
            "Australia/Lord_Howe",
            datetime(2025, 4, 5, 14, 45, tzinfo=UTC),
            "2025-04-06 01:45 (UTC+11:00)",
        ),
        (
            "Australia/Lord_Howe",
            datetime(2025, 4, 5, 15, 15, tzinfo=UTC),
            "2025-04-06 01:45 (UTC+10:30)",
        ),
        (
            "Pacific/Chatham",
            datetime(2025, 12, 31, 10, 15, tzinfo=UTC),
            "2026-01-01 00:00 (UTC+13:45)",
        ),
        (
            "America/St_Johns",
            datetime(2025, 3, 1, 1, 15, tzinfo=UTC),
            "2025-02-28 21:45 (UTC-03:30)",
        ),
    ],
    ids=["first-half-hour-fold", "second-half-hour-fold", "local-new-year", "previous-local-day"],
)
def test_issued_civil_times_round_trip_on_both_reader_paths(
    settings, zone, instant, shown, another_case, lab, signer, supervisor, renderer, client
):
    settings.TIME_ZONE = zone
    document = content.signed(
        content.build(another_case.pk),
        signer_id=signer.pk,
        signer_name=signoffs.name_of(signer),
        signed_at=instant,
    )
    pdf = render_pdf(document)
    digest = sha256(pdf).hexdigest()
    version_id, _ = insert_version(
        another_case, signer, at=instant, document=document, facts={"pdf_sha256": digest}
    )
    insert_file(version_id, pdf=pdf, sha=digest)
    at_commit()
    version = ReportVersion.objects.get(pk=version_id)
    assert version.signed_at == instant
    receipt = RECEIVED.astimezone(ZoneInfo(zone))
    offset = receipt.strftime("%z")
    shown_receipt = f"{receipt:%Y-%m-%d %H:%M} (UTC{offset[:3]}:{offset[3:]})"

    settings.TIME_ZONE = "UTC"
    for reader in (signer, supervisor):
        client.force_login(reader)
        page = client.get(reverse("reports:version", args=[version.number]))
        assert page.status_code == 200
        assert shown in page.content.decode()
        if reader == supervisor:
            assert shown_receipt in page.content.decode()


@pytest.mark.parametrize("received", [MONROVIA_RECEIPT], indirect=True)
def test_an_ordinary_dated_receipt_can_be_signed_in_its_laboratory_zone(
    settings, drafted, signer, renderer, received
):
    settings.TIME_ZONE = "Africa/Monrovia"
    assert drafted.received_at == received
    recorded = content.build(drafted.pk)["case"]["received_at"]
    assert recorded == "1971-12-01T11:15:30.000000-00:44:30"
    assert datetime.fromisoformat(recorded) == received
    issued = sign(signer, drafted)
    assert ReportVersion.objects.get(pk=issued.pk).number == f"{drafted.number}-R1"


def test_historical_receipt_offset_is_printed_with_its_seconds(settings):
    settings.TIME_ZONE = "Africa/Monrovia"
    recorded = content.local_instant(MONROVIA_RECEIPT)
    assert content.laboratory_display(recorded) == "1971-12-01 11:15 (UTC-00:44:30)"


def stored_instant_matches(text, instant):
    """Read 0004's installed pattern and evaluate its two timestamp predicates, without writes."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_functiondef('reports_reportversion_ties_its_release()'::regprocedure)"
        )
        definition = cursor.fetchone()[0]
        pattern = re.search(r"instant_form constant text\s*:=\s*'([^']+)'", definition)
        assert pattern, "Expected the timestamp predicate installed by the reviewed migration"
        cursor.execute(
            "SELECT %s ~ %s AND pg_input_is_valid(%s, 'timestamptz')",
            [text, pattern[1], text],
        )
        if not cursor.fetchone()[0]:
            return False
        cursor.execute("SELECT %s::timestamptz = %s", [text, instant])
        return cursor.fetchone()[0]


@pytest.mark.parametrize("clock", ["2025-12-31T24:00:00.000000", "2026-01-01T00:00:00.000000"])
def test_storage_and_display_agree_at_a_civil_day_boundary(clock):
    text = clock + "+05:45"
    instant = datetime(2025, 12, 31, 18, 15, tzinfo=UTC)
    if stored_instant_matches(text, instant):
        assert content.laboratory_display(text) == "2026-01-01 00:00 (UTC+05:45)"


@pytest.mark.parametrize(
    "text",
    ["2016-12-31T23:59:60.000000+00:00", "2017-01-01T00:00:00.000000+00:00"],
    ids=["utc-leap-second", "next-midnight"],
)
def test_storage_and_display_agree_at_utc_year_end(text):
    # Both civil spellings occur at the boundary of 2016 on a UTC clock with a leap second.
    # PostgreSQL's temporal type and this application describe instants on their own time scale.
    instant = datetime(2017, 1, 1, tzinfo=UTC)
    if stored_instant_matches(text, instant):
        assert content.laboratory_display(text) == "2017-01-01 00:00 (UTC+00:00)"


def test_civil_midnight_is_accepted_only_in_the_form_the_writer_emits(settings):
    settings.TIME_ZONE = "Asia/Kathmandu"
    instant = datetime(2025, 12, 31, 18, 15, tzinfo=UTC)
    writer = content.local_instant(instant)
    assert writer == "2026-01-01T00:00:00.000000+05:45"
    assert stored_instant_matches(writer, instant)
    end_of_day = "2025-12-31T24:00:00.000000+05:45"
    assert content.laboratory_display(end_of_day) == content.laboratory_display(writer)
    assert not stored_instant_matches(end_of_day, instant)
