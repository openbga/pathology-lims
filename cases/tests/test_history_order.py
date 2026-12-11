"""One clock per change, the history ordered by its sequence (review CC-06): a correction or a
cancellation is dated by one reading of the clock after the case's lock, never before the case's
last event (its accession included) or correction, and numbered next in the case's history; the
database refuses any other order. The independent review's reproductions are adopted. Synthetic
data only."""

from concurrent.futures import ThreadPoolExecutor
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import (
    IntegrityError,
    InternalError,
    ProgrammingError,
    connection,
    connections,
    transaction,
)
from django.urls import reverse

from accounts.models import User
from cases import corrections
from cases.models import Case, CaseCorrection, Part

from .test_correction_pages import case  # noqa: F401 - the page tests' fixture

# The page tests' fixture `case` is imported by name.
# ruff: noqa: F811

REASON = "The synthetic requisition was reviewed."


def separate_connection(task):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '15s'")
        return task()
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_history_places_completed_part_change_before_the_cancellation_that_followed_it(
    client, case, supervisor, accessioner
):
    part = Part.objects.get(case_id=case.pk)

    def correct_part():
        return corrections.correct_part(
            actor=supervisor,
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=part.revision,
            expected_case_revision=case.revision,
            expected_patient=case.patient_id,
            reason="Correct the synthetic part's site before closing the case.",
            site_text="Synthetic site B",
        )

    with ThreadPoolExecutor(max_workers=1) as worker, transaction.atomic():
        # The cancellation's transaction begins first; the part correction completes before the
        # cancellation takes the case's lock.
        with connection.cursor() as cursor:
            cursor.execute("SELECT transaction_timestamp()")
            request_began = cursor.fetchone()[0]
        corrected = worker.submit(separate_connection, correct_part).result(timeout=20)
        assert request_began < corrected.recorded_at
        cancelled = corrections.cancel_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=case.revision,
            expected_patient=case.patient_id,
            reason="The clinic withdrew the synthetic requisition.",
        )
    assert (corrected.sequence, cancelled.sequence) == (1, 2)
    assert corrected.recorded_at <= cancelled.recorded_at
    client.force_login(accessioner)
    page = client.get(reverse("cases:detail", args=[case.pk]))
    changes = [
        row["title"]
        for row in page.context["history"]
        if row["reason"] in (corrected.reason, cancelled.reason)
    ]
    assert changes == [f"Part corrected: part {part.designator}", "Case cancelled"]


@pytest.mark.django_db(transaction=True)
def test_demo_history_puts_accession_before_its_later_correction(client, settings, monkeypatch):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-demo-password-731!")
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", "synthetic-demo-password-731!-admin")
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", "synthetic-demo-password-731!-admin")
    call_command("seed_demo", verbosity=0, stdout=StringIO(), stderr=StringIO())
    client.force_login(User.objects.get(username="demo_supervisor"))
    corrected = Case.objects.filter(is_demonstration=True, corrections__isnull=False).distinct()
    assert corrected.count() >= 2
    for record in corrected:
        response = client.get(reverse("cases:detail", args=[record.pk]))
        titles = [item["title"] for item in response.context["history"]]
        accessioned = titles.index("Case accessioned")
        later = [t for t in titles if t in ("Case details corrected", "Case cancelled")]
        assert later and all(titles.index(t) > accessioned for t in later), titles


@pytest.mark.django_db
@pytest.mark.parametrize(
    "sql",
    [
        # Out of turn: not the next number of the case's history.
        "UPDATE cases_casecorrection SET sequence = 5",
        "INSERT INTO cases_casecorrection (case_id, kind, fields, before, after, reason, "
        "recorded_by_id, recorded_at, sequence, request_ref) SELECT case_id, 'details', "
        "'[]', '{{}}', '{{}}', 'x', recorded_by_id, recorded_at, 5, '' "
        "FROM cases_casecorrection",
        # Dated before the correction before it.
        "INSERT INTO cases_casecorrection (case_id, kind, fields, before, after, reason, "
        "recorded_by_id, recorded_at, sequence, request_ref) SELECT case_id, 'details', "
        "'[]', '{{}}', '{{}}', 'x', recorded_by_id, recorded_at - interval '1 day', 2, '' "
        "FROM cases_casecorrection",
        # Naming another transaction.
        "INSERT INTO cases_casecorrection (case_id, kind, fields, before, after, reason, "
        "recorded_by_id, recorded_at, sequence, transaction_id, request_ref) SELECT case_id, "
        "'details', '[]', '{{}}', '{{}}', 'x', recorded_by_id, recorded_at, 2, 1, '' "
        "FROM cases_casecorrection",
    ],
)
def test_the_database_keeps_the_history_in_order(case, accessioner, stat, sql):
    from cases.tests.test_correction_services import correct

    correct(accessioner, case, details={"priority": stat.pk})
    assert CaseCorrection.objects.get().sequence == 1
    with pytest.raises((IntegrityError, InternalError, ProgrammingError)):
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql.replace("{{}}", "{}"))
