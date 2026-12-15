"""Synthetic gynecologic signatures through the ordinary request and factor checks."""

from django.contrib.auth.models import Permission
from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from core.signoffs import name_of
from cytology.models import GynecologyScreen
from cytology.primary import primary_state
from reports import content, gynecology, services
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


def issue_before_rescreen(user, case):
    """Exercise the actual earlier release schema and its signing guards in upgrade tests."""
    prior = ("cytology", "0007_workload")
    migrate(prior)
    apps = MigrationLoader(connection).project_state(nodes=[prior]).apps
    link = apps.get_model("reports", "GynecologyRelease")
    with transaction.atomic():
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
