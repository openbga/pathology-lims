"""One clock per sign-out, and a refusal of the database said as an ordinary refusal
(reports.services): the version, its PDF's content, the sign-off and the audit event carry one
time, read once after the case lock from the database's clock, or tied to the case's latest change
where that clock reads earlier; a rule of the database that refuses the writes, as a row is written
or as at commit, is a message with nothing signed (never a server error), logged by its rule's name
only; the rules decide only at READ COMMITTED. The database's clock is pinned through
reports.services._database_clock. Synthetic data only."""

import hashlib
import json
import logging
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from cases.tests.conftest import PASSWORD
from core.models import AuditEvent, SignOff
from reports import services
from reports.content import iso_instant, local_instant
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import IDENTIFIER_VALUE, nothing_signed, part_ids, seen_by, sign
from signout import diagnosis
from signout.diagnosis import save_diagnosis
from signout.models import DiagnosisRevision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


@pytest.fixture
def pin(monkeypatch):
    """pin(moment): the database's clock, as the sign-out reads it, reads `moment`."""

    def pin(moment):
        monkeypatch.setattr(services, "_database_clock", lambda: moment)
        return moment

    return pin


def drafted_at(monkeypatch, signer, case, moment):
    """Draft every part of `case` with signout.diagnosis's clock pinned at `moment`."""
    with monkeypatch.context() as pinned:
        pinned.setattr(diagnosis, "_database_clock", lambda: moment)
        save_diagnosis(actor=signer, case_id=case.pk, parts=part_ids(case), text="Benign.")
    return moment


def one_time():
    """The time the version states, checked against its content, its sign-off and its audit
    event."""
    version = ReportVersion.objects.with_content().get()
    at = version.signed_at
    # The content records it in the laboratory's zone, the sign-off and the audit event in UTC.
    assert json.loads(version.content)["signature"]["signed_at"] == local_instant(at)
    sign_off = SignOff.objects.get()
    assert sign_off.signed_at == at
    assert json.loads(sign_off.content)["signed_at"] == iso_instant(at)
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    assert event.after["signed_at"] == iso_instant(at)
    return at


# --- One clock ----------------------------------------------------------------------------------


def test_the_time_is_read_once_after_the_case_lock_and_carried_by_every_record(
    signer, drafted, monkeypatch
):
    order, rendered = [], []
    lock, clock, render = services.lock_case_parts, services._database_clock, services.render_pdf

    def locked(**kwargs):
        order.append("case lock")
        return lock(**kwargs)

    def read():
        order.append("clock")
        return clock()

    def rendering(content):
        rendered.append((content, render(content)))
        return rendered[-1][1]

    monkeypatch.setattr(services, "lock_case_parts", locked)
    monkeypatch.setattr(services, "_database_clock", read)
    monkeypatch.setattr(services, "render_pdf", rendering)
    sign(signer, drafted)
    assert order == ["case lock", "clock"]
    at = one_time()
    # The PDF is the one rendered from the content that states that time.
    ((content, pdf),) = rendered
    assert content["signature"]["signed_at"] == local_instant(at)
    assert hashlib.sha256(pdf).hexdigest() == ReportFile.objects.get().pdf_sha256
    latest = max(DiagnosisRevision.objects.values_list("saved_at", flat=True))
    assert at >= latest


def test_a_clock_reading_later_than_the_cases_latest_change_is_the_time(signer, drafted, pin):
    latest = max(DiagnosisRevision.objects.values_list("saved_at", flat=True))
    later = pin(latest + timedelta(microseconds=7))
    sign(signer, drafted)
    assert one_time() == later


def test_a_clock_reading_earlier_than_the_cases_latest_change_takes_that_time(
    signer, assigned, pin, monkeypatch
):
    """Another server's clock, or one set back: the latest draft change is dated ahead of the
    sign-out's reading. The version ties it, never a moment later made up."""
    ahead = drafted_at(monkeypatch, signer, assigned, timezone.now() + timedelta(minutes=10))
    pin(timezone.now() - timedelta(minutes=5))
    sign(signer, assigned)
    assert one_time() == ahead


def test_a_sign_out_at_the_instant_of_the_latest_change_ties_it(signer, assigned, pin, monkeypatch):
    instant = drafted_at(monkeypatch, signer, assigned, timezone.now() - timedelta(minutes=1))
    pin(instant)
    sign(signer, assigned)
    assert one_time() == instant


# --- A refusal of the database ------------------------------------------------------------------


def _too_early(monkeypatch):
    """Make the sign-out state a time before the case's latest change (the service's own floor
    bypassed), as a writer that missed the rule would."""

    def moment(case_id):
        latest = max(DiagnosisRevision.objects.values_list("saved_at", flat=True))
        return latest - timedelta(seconds=1)

    monkeypatch.setattr(services, "_moment", moment)


def refused_by_database(caplog, call):
    with caplog.at_level(logging.WARNING, logger="reports.services"):
        with pytest.raises(ValidationError) as caught:
            call()
    assert caught.value.messages == [services.REFUSED]
    assert caught.value.error_list[0].code == "refused"
    (record,) = [r for r in caplog.records if r.name == "reports.services"]
    return record.getMessage()


def test_a_rule_refusing_a_row_is_an_ordinary_refusal_logged_by_its_name(
    signer, drafted, identified, monkeypatch, caplog
):
    _too_early(monkeypatch)
    logged = refused_by_database(caplog, lambda: sign(signer, drafted))
    assert logged == (
        "report.refused_by_database sqlstate=23514 rule=reports_reportversion_follows_history"
    )
    assert IDENTIFIER_VALUE not in logged and "Zzcasefamily" not in logged
    assert nothing_signed()


def test_a_rule_checked_as_at_commit_is_an_ordinary_refusal(signer, drafted, monkeypatch, caplog):
    """A version written without its PDF: refused by the deferred rule the service checks before
    it returns, not by the commit."""
    monkeypatch.setattr(ReportFile.objects, "create", lambda **values: None)
    logged = refused_by_database(caplog, lambda: sign(signer, drafted))
    assert logged.endswith("rule=reports_reportversion_has_its_file")
    assert nothing_signed()


def test_the_sign_page_says_a_database_refusal_as_an_ordinary_refusal(
    client, signer, drafted, monkeypatch
):
    _too_early(monkeypatch)
    client.force_login(signer)
    page = client.get(reverse("reports:sign", args=[drafted.pk])).content.decode()
    seen = page.split('name="seen" value="', 1)[1].split('"', 1)[0]
    response = client.post(
        reverse("reports:sign", args=[drafted.pk]), {"seen": seen, "confirm_password": PASSWORD}
    )
    assert response.status_code == 200
    text = response.content.decode().replace("&#x27;", "'")
    assert services.REFUSED in text and services.CHANGED not in text
    assert nothing_signed()


# --- READ COMMITTED -----------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_rules_decide_only_at_read_committed(signer, drafted, level):
    from reports.tests.test_database import insert_version

    first = drafted.diagnoses.order_by("pk").first()
    writes = {
        "a version": lambda: insert_version(drafted, signer),
        "a draft change": lambda: (
            type(first)
            .objects.filter(pk=first.pk)
            .update(text="Changed.", revision=first.revision + 1, updated_at=timezone.now())
        ),
    }
    for what, write in writes.items():
        with pytest.raises(DatabaseError, match="only at READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
            write()
        assert not ReportVersion.objects.exists(), what
    # The service refuses first, with its own message.
    seen = seen_by(signer, drafted)
    with pytest.raises(ValidationError) as caught:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
            services._sign(signer, drafted.pk, services._seen(seen), None, None)
    assert caught.value.messages == [services.ISOLATION]
