"""One grammar for a stored instant (review round 3, SO15): what reports.content.local_instant
writes, what reports migration 0004 accepts and what laboratory_display reads back, driven by one
table of cases. Synthetic data only."""

import re
from datetime import UTC, datetime, timedelta
from importlib import import_module
from zoneinfo import ZoneInfo

import pytest
from django.db import IntegrityError, transaction

from reports import content
from reports.tests.conftest import *  # noqa: F403 - the sign-out fixtures
from reports.tests.test_database import (  # noqa: F401 - rolled_back: an autouse fixture
    at_commit,
    document_of,
    insert_file,
    insert_version,
    rolled_back,
)

RULE = "reports_reportversion_ties_its_release"

# (zone, instant): instants the writer writes in that zone, the rule accepts and the reader reads.
ACCEPTED = {
    "monrovia-1971": ("Africa/Monrovia", datetime(1971, 12, 1, 12, 0, tzinfo=UTC)),
    "amsterdam-1930": ("Europe/Amsterdam", datetime(1930, 6, 1, 12, 0, tzinfo=UTC)),
    "kolkata-local-mean-time": ("Asia/Kolkata", datetime(1860, 3, 1, 6, 0, tzinfo=UTC)),
    "quarter-hour": ("Asia/Kathmandu", datetime(2026, 3, 8, 14, 5, 7, 123456, tzinfo=UTC)),
    "three-quarter-hour": ("Australia/Eucla", datetime(2025, 6, 1, 0, 0, tzinfo=UTC)),
    "repeated-hour-first": ("America/New_York", datetime(2025, 11, 2, 5, 30, tzinfo=UTC)),
    "repeated-hour-second": ("America/New_York", datetime(2025, 11, 2, 6, 30, tzinfo=UTC)),
    # In the past: a version is never signed after the database's clock (migration 0003).
    "year-end-before": ("Europe/Berlin", datetime(2025, 12, 31, 22, 59, 59, 999999, tzinfo=UTC)),
    "year-end-after": ("Europe/Berlin", datetime(2025, 12, 31, 23, 0, tzinfo=UTC)),
    "negative-west": ("America/St_Johns", datetime(2025, 3, 1, 1, 15, tzinfo=UTC)),
}

# A form the writer never writes, from the canonical text of an instant at +05:45.
CANONICAL = "2026-01-01T00:00:00.000000+05:45"
REFUSED = {
    "space": CANONICAL.replace("T", " "),
    "lower-case t": CANONICAL.replace("T", "t"),
    "Z": "2025-12-31T18:15:00.000000Z",
    "no offset": "2025-12-31T18:15:00.000000",
    "offset without a colon": CANONICAL.replace("+05:45", "+0545"),
    "milliseconds": "2026-01-01T00:00:00.000+05:45",
    "no fraction": "2026-01-01T00:00:00+05:45",
    "24:00": "2025-12-31T24:00:00.000000+05:45",
    "second 60": "2025-12-31T23:59:60.000000+05:45",
    "month 13": "2026-13-01T00:00:00.000000+05:45",
    "day 32": "2026-01-32T00:00:00.000000+05:45",
    "offset hour 24": "2026-01-01T00:00:00.000000+24:00",
    "offset minute 60": "2026-01-01T00:00:00.000000+05:60",
}
INSTANT = datetime(2025, 12, 31, 18, 15, tzinfo=UTC)  # CANONICAL's instant


def written(case, signer, at, signed_at):
    document = document_of(case, signer, number=f"{case.number}-R1", at=at)
    document["signature"]["signed_at"] = signed_at
    return document


@pytest.mark.parametrize("case", list(ACCEPTED), ids=list(ACCEPTED))
def test_the_writer_the_rule_and_the_reader_agree_on_every_accepted_instant(
    case, settings, another_case, signer
):
    zone, instant = ACCEPTED[case]
    settings.TIME_ZONE = zone
    text = content.local_instant(instant)
    local = instant.astimezone(ZoneInfo(zone))
    assert text == local.isoformat(timespec="microseconds")  # the writer's own form
    assert re.fullmatch(content.INSTANT_FORM, text)  # the grammar
    # The rule: a version whose signature records it is accepted, and so is its file at commit.
    version_id, _ = insert_version(
        another_case, signer, at=instant, document=written(another_case, signer, instant, text)
    )
    insert_file(version_id)
    at_commit()
    # The reader: the same instant, shown in its recorded offset, seconds included.
    assert datetime.fromisoformat(text) == instant
    offset = local.utcoffset()
    seconds = int(offset.total_seconds())
    sign = "-" if seconds < 0 else "+"
    hours, rest = divmod(abs(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    shown = f"{sign}{hours:02d}:{minutes:02d}" + (f":{secs:02d}" if secs else "")
    assert content.laboratory_display(text) == f"{local:%Y-%m-%d %H:%M} (UTC{shown})"


def test_a_historical_offset_keeps_its_seconds_everywhere(settings):
    settings.TIME_ZONE = "Africa/Monrovia"
    text = content.local_instant(ACCEPTED["monrovia-1971"][1])
    assert text == "1971-12-01T11:15:30.000000-00:44:30"
    assert content.laboratory_display(text) == "1971-12-01 11:15 (UTC-00:44:30)"


@pytest.mark.parametrize("case", list(REFUSED), ids=list(REFUSED))
def test_every_other_form_is_refused_by_the_grammar_and_the_rule(case, another_case, signer):
    text = REFUSED[case]
    assert not re.fullmatch(content.INSTANT_FORM, text)
    with pytest.raises(IntegrityError) as refused, transaction.atomic():
        insert_version(
            another_case, signer, at=INSTANT, document=written(another_case, signer, INSTANT, text)
        )
    assert refused.value.__cause__.diag.constraint_name == RULE


@pytest.mark.parametrize("case", ["space", "Z", "second 60", "offset minute 60"])
def test_the_receipt_is_held_to_the_same_grammar(case, another_case, signer):
    canonical = another_case.received_at.isoformat(timespec="microseconds")
    variants = {
        "space": canonical.replace("T", " "),
        "Z": canonical[:-6] + "Z",
        "second 60": canonical[:17] + "60" + canonical[19:],
        "offset minute 60": canonical[:-2] + "60",
    }
    at = datetime.now(UTC) - timedelta(seconds=5)
    document = document_of(another_case, signer, number=f"{another_case.number}-R1", at=at)
    document["case"]["received_at"] = variants[case]
    with pytest.raises(IntegrityError) as refused, transaction.atomic():
        insert_version(another_case, signer, at=at, document=document)
    assert refused.value.__cause__.diag.constraint_name == RULE


def test_the_writer_refuses_an_offset_its_form_does_not_have(monkeypatch):
    """A zone whose offset had microseconds (none in the time zone database) is refused, not
    written in another form."""
    from datetime import timezone

    odd = timezone(timedelta(hours=1, microseconds=5))
    monkeypatch.setattr(content, "laboratory_zone", lambda: odd)
    with pytest.raises(ValueError):
        content.local_instant(datetime(2026, 1, 1, tzinfo=UTC))


def test_the_rule_carries_the_writers_grammar_word_for_word():
    migration = import_module("reports.migrations.0004_release_agreement")
    found = re.search(r"instant_form constant text := '([^']+)';", migration.CREATE)
    assert found and found[1] == content.INSTANT_FORM
