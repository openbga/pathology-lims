"""Synthetic gynecologic signatures through the ordinary request and factor checks."""

from contextlib import contextmanager
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.models import Value

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.models import Case
from clinical.models import ClinicalResult
from clinical.tests.upgrades import before_clinical_results
from core.signoffs import name_of
from cytology.models import GynecologyScreen
from cytology.primary import primary_state
from intraoperative import reporting
from intraoperative.models import Entry
from reports import content, gynecology, services
from reports.call_models import CallEntry
from reports.models import ReportVersion
from reports.selectors import preview_gynecology
from reports.services import sign_gynecology
from reports.tests.conftest import PASSWORD, signed_in
from reports.tests.test_review_round1_storage import migrate


def supervise(user):
    user.user_permissions.add(
        Permission.objects.get(
            codename=SUPERVISE_CYTOLOGY_CAPABILITY, content_type__app_label="accounts"
        )
    )
    return user


def issue(user, case, *, seen=None, password=PASSWORD, otp=None, request_user=None):
    if seen is None:
        seen = preview_gynecology(user, case.pk).seen
    with signed_in(request_user or user):
        return sign_gynecology(actor=user, case_id=case.pk, seen=seen, password=password, otp=otp)


@contextmanager
def before_intraoperative(case):
    """Use the current draft and report readers on a case predating consultation entries."""
    assert Entry._meta.db_table not in connection.introspection.table_names()
    assert Case.objects.filter(pk=case.pk, number=case.number).exists()
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regprocedure('intraoperative_ready(bigint,bigint)')")
        assert cursor.fetchone() == (None,)

    # With no entries, the signer's preview has no consultation review outstanding.
    with (
        before_clinical_results(),
        patch.object(Entry, "objects", Entry.objects.none()),
        patch.object(reporting, "ready_for", return_value=Value(True)),
    ):
        yield


@contextmanager
def _empty_column(model, column):
    """A later column current code reads, empty and dropped again before the upgrade adds it."""
    table = model._meta.db_table
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, table)
        assert column not in {found.name for found in columns}
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} bigint")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


@contextmanager
def before_result_flags():
    """Current code names the clinical result a call log flag is on (reports.0030) and joins its
    table, which a schema from before clinical results lacks too."""
    table = ClinicalResult._meta.db_table
    missing = table not in connection.introspection.table_names()
    with connection.cursor() as cursor:
        if missing:
            cursor.execute(f"CREATE TABLE {table} (id bigint, order_id bigint, sequence integer)")
    try:
        with _empty_column(CallEntry, "clinical_result_id"):
            yield
    finally:
        if missing:
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE {table}")


@contextmanager
def before_remote_sites():
    """Current code names a version's remote site (reports.0026), which this schema has not. Export
    targets (outbound.0001) and reportable tumors (reportable.0001) are later still, so the
    signature queues nothing for them, and so is the follow-up of a version (reports.0031)."""
    with (
        _empty_column(ReportVersion, "remote_site_id"),
        before_clinical_results(),
        patch("outbound.outbox.record_messages"),
        patch("reportable.queue.record_version"),
        patch("reports.opening.record"),
    ):
        yield


def issue_before_rescreen(user, case):
    """Exercise the actual earlier release schema and its signing guards in upgrade tests."""
    prior = ("cytology", "0007_workload")
    migrate(prior)
    apps = MigrationLoader(connection).project_state(nodes=[prior]).apps
    link = apps.get_model("reports", "GynecologyRelease")
    with before_remote_sites(), transaction.atomic(), before_intraoperative(case):
        state = primary_state(case.pk)
        assert state.route == "direct" and state.recorded_by_id == user.pk
        section = gynecology.project(
            case.pk,
            screen_id=state.head_id,
            route=state.route,
            interpretation_id=GynecologyScreen.objects.get(pk=state.head_id).interpretation_id,
        )
        version = services._write(
            user,
            case.pk,
            content.build(case.pk, gynecology=section),
            name_of(user),
            (),
            call_recorded_at=None,
            gynecology_link=link(
                case_id=case.pk,
                screen_id=state.head_id,
                route=state.route,
                effective_interpretation_id=state.effective_interpretation_id,
                authority_id=state.authority_id,
            ),
        )
    return version, link
