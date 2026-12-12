"""Direct revision writes and issue must agree with the frozen report and the saved clock."""

from datetime import UTC, datetime, timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from reports import content
from reports.models import AmendmentRevision, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_amendment_release import review
from reports.tests.test_database import at_commit, insert_file, insert_version

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


@pytest.fixture
def received(request, settings):
    zone, instant = getattr(request, "param", ("Asia/Kathmandu", "2025-02-01T10:05:00+05:45"))
    settings.TIME_ZONE = zone
    return datetime.fromisoformat(instant)


@pytest.fixture
def row(drafted, signer, identified):
    first = sign(signer, drafted)
    revision = saved(signer, drafted, first)
    fields = AmendmentRevision.objects.values().get(pk=revision.pk)
    del fields["id"]
    return fields | {"revision": 3, "reason": "Correct the printed details."}


def refused(fields):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        AmendmentRevision.objects.create(**fields)
    assert error.value.__cause__.diag.constraint_name == "reports_corrected_fields"


def issue(fields, signer):
    revision = AmendmentRevision.objects.create(**fields)
    key = raw_issue(revision, signer)
    insert_file(key)
    at_commit()
    assert ReportVersion.objects.get(pk=key).amendment_revision_id == revision.pk


@pytest.mark.parametrize("valid", ["--字", "–١", "－９", "⅓", "৴", "-\u0345"])
def test_a_printed_identifier_needs_a_unicode_letter_or_number(row, signer, valid):
    row.update(has_identity=True, changes=["Identifier"])
    for value in ("------", "。・！", "⌘_…", "-\u05b0"):
        refused(row | {"amendment_values": {"identifier_value": value}})
    issue(row | {"amendment_values": {"identifier_value": valid}}, signer)


def test_only_identity_edits_revalidate_a_legacy_identifier(drafted, signer):
    original = content.build(drafted.pk)
    original["patient"]["identifier"] = {"scheme": "Example", "issuer": "", "value": "---"}
    key, _ = insert_version(drafted, signer, document=original, at=timezone.now())
    insert_file(key)
    assert amendment(signer, drafted, ReportVersion.objects.get(pk=key)).sequence == 2


def test_collection_on_the_receipt_day_must_round_trip_and_be_no_later(row, signer, received):
    refused(row | {"collection_zone": "Asia/Kathmandu", "collection_instant": received})
    row.update(changes=["Collection time"], amendment_values={"collected_time": "10:05"})
    refused(row)
    refused(row | {"collection_instant": received})
    row.update(collection_zone="Asia/Kathmandu")
    refused(row)
    refused(row | {"collection_instant": received - timedelta(minutes=1)})
    for clock in ("10:06", "23:59"):
        refused(
            row
            | {
                "amendment_values": {"collected_time": clock},
                "collection_instant": datetime.fromisoformat(f"2025-02-01T{clock}:00+05:45"),
            }
        )
    issue(row | {"collection_instant": received}, signer)


@pytest.mark.parametrize(
    "received, utc_hour, wrong_hour",
    [
        (("CET", "2025-07-01T12:00:00+02:00"), 8, 9),
        (("CET", "2025-01-01T12:00:00+01:00"), 9, 8),
        (("EET", "2025-07-01T12:00:00+03:00"), 7, 8),
        (("EET", "2025-01-01T12:00:00+02:00"), 8, 7),
        (("MET", "2025-07-01T12:00:00+02:00"), 8, 9),
        (("MET", "2025-01-01T12:00:00+01:00"), 9, 8),
        (("WET", "2025-07-01T12:00:00+01:00"), 9, 10),
        (("WET", "2025-01-01T12:00:00+00:00"), 10, 9),
    ],
    indirect=["received"],
)
def test_named_zones_that_also_name_fixed_abbreviations(
    row, drafted, signer, settings, received, utc_hour, wrong_hour
):
    # Both candidates precede receipt. Only the zone's offset on this date is valid.
    day = received.astimezone(UTC)
    refused(
        row
        | {
            "changes": ["Collection time"],
            "amendment_values": {"collected_time": "10:00"},
            "collection_zone": settings.TIME_ZONE,
            "collection_instant": day.replace(hour=wrong_hour),
        }
    )
    first = ReportVersion.objects.get(pk=row["source_id"])
    head = saved(signer, drafted, first, values=[("collected_time", "10:00")])
    assert head.collection_zone == settings.TIME_ZONE
    assert head.collection_instant == day.replace(hour=utc_hour)
    preview = review(signer, drafted, first, head.revision)
    assert amendment(signer, drafted, first, seen=preview.seen).sequence == 2
    head.refresh_from_db()
    assert head.collection_zone == settings.TIME_ZONE
    assert head.collection_instant == day.replace(hour=utc_hour)


def test_a_legacy_zone_name_uses_the_offset_on_each_side_of_a_midnight_change():
    # Nepal moved from +05:30 to +05:45 at the start of 1986. Minimal PostgreSQL
    # installations have Asia/Kathmandu but can omit the old spelling Asia/Katmandu.
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT reports_local_time('1985-12-31 18:29Z', 'Asia/Katmandu'),
                      reports_local_time('1985-12-31 18:30Z', 'Asia/Katmandu')"""
        )
        assert cursor.fetchone() == (datetime(1985, 12, 31, 23, 59), datetime(1986, 1, 1, 0, 15))


def test_a_missing_zone_cannot_fall_back_to_utc_or_a_fixed_abbreviation(row):
    row.update(changes=["Collection time"], amendment_values={"collected_time": "04:00"})
    # CETDST is a PostgreSQL abbreviation for +02, with no corresponding named zone.
    for zone, hour in (("Missing/Zone", 4), ("UTC+00", 4), ("CETDST", 2), ("", 4)):
        refused(
            row
            | {
                "collection_zone": zone,
                "collection_instant": datetime(2025, 2, 1, hour, tzinfo=UTC),
            }
        )


def test_a_date_change_alone_rechecks_the_time_inherited_from_the_last_amendment(
    signer, drafted, received
):
    first = sign(signer, drafted)
    previous = (received.date() - timedelta(days=1)).isoformat()
    second = amendment(
        signer, drafted, first, values=[("collected_on", previous), ("collected_time", "23:59")]
    )
    revision = saved(signer, drafted, second)
    row = AmendmentRevision.objects.values().get(pk=revision.pk)
    del row["id"]
    row.update(
        revision=3,
        changes=["Collection date"],
        amendment_values={"collected_on": received.date().isoformat()},
        collection_zone="Asia/Kathmandu",
        collection_instant=received.replace(hour=23, minute=59),
    )
    refused(row)
    row.update(
        changes=["Collection date", "Collection time"],
        amendment_values={"collected_on": received.date().isoformat(), "collected_time": ""},
        collection_zone=None,
        collection_instant=None,
    )
    issue(row, signer)


@pytest.mark.parametrize(
    "received, clock, first",
    [
        (("America/New_York", "2025-11-02T01:10:00-05:00"), "01:40", "2025-11-02T01:40:00-04:00"),
        (("US/Eastern", "2025-11-02T01:10:00-05:00"), "01:40", "2025-11-02T01:40:00-04:00"),
        (
            ("Australia/Lord_Howe", "2025-04-06T01:35:00+10:30"),
            "01:50",
            "2025-04-06T01:50:00+11:00",
        ),
    ],
    indirect=["received"],
)
def test_the_first_occurrence_can_precede_an_earlier_looking_receipt(
    row, signer, received, clock, first, settings
):
    row.update(
        changes=["Collection time"],
        amendment_values={"collected_time": clock},
        collection_zone=settings.TIME_ZONE,
    )
    refused(row | {"collection_instant": received.replace(minute=int(clock[-2:]))})
    issue(row | {"collection_instant": datetime.fromisoformat(first)}, signer)


@pytest.mark.parametrize(
    "received", [("America/New_York", "2025-03-09T10:00:00-04:00")], indirect=True
)
def test_a_skipped_clock_reading_has_no_matching_instant(row, settings):
    row.update(
        changes=["Collection time"],
        amendment_values={"collected_time": "02:30"},
        collection_zone=settings.TIME_ZONE,
    )
    for hour in (6, 7):
        refused(row | {"collection_instant": datetime(2025, 3, 9, hour, 30, tzinfo=UTC)})


def test_the_deployment_zone_on_save_survives_another_change_before_issue(
    drafted, signer, lab, settings, received
):
    first = sign(signer, drafted)
    lab.timezone = "Pacific/Honolulu"
    lab.save(update_fields=["timezone"])
    settings.TIME_ZONE = "Asia/Tokyo"
    revision = saved(signer, drafted, first, values=[("collected_time", "13:20")])
    revision.refresh_from_db()
    assert revision.collection_zone == "Asia/Tokyo"
    assert revision.collection_instant == received
    preview = review(signer, drafted, first)
    settings.TIME_ZONE = "UTC"
    assert amendment(signer, drafted, first, seen=preview.seen).sequence == 2
