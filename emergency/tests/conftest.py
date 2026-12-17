"""Fixtures for the emergency access tests: the case fixtures (accounts by role, reference rows, a
client organization and a patient), the emergency capability, the laboratory's settings and a case
to open. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group, Permission

from accounts.roles import EMERGENCY_CAPABILITY
from cases.services import accession_case
from cases.tests.conftest import *  # noqa: F403 - the case fixtures
from emergency.models import EmergencySettings

REASONS = ["Reporting a critical or urgent finding", "Another emergency"]


def emergency_permission():
    return Permission.objects.get(codename=EMERGENCY_CAPABILITY, content_type__app_label="accounts")


@pytest.fixture
def grant_emergency():
    """Give an account Can use emergency access directly, or through `group`."""

    def give(user=None, group=None):
        if group is not None:
            Group.objects.get_or_create(name=group)[0].permissions.add(emergency_permission())
        else:
            user.user_permissions.add(emergency_permission())
        return user

    return give


@pytest.fixture
def lab_settings(db):
    """The laboratory's emergency access settings: 30 minutes, the admin role told, two reasons."""
    return EmergencySettings.objects.create(
        pk=1, minutes=30, notify_roles=["admin"], reasons=REASONS, revision=1
    )


@pytest.fixture
def user_with_emergency(make_user, grant_emergency):
    """A histotechnologist holding Can use emergency access, not Can view patient information."""
    return grant_emergency(make_user("night-histo", "histotechnologist"))


@pytest.fixture
def reviewer(make_user):
    return make_user("lab-admin", "admin")


@pytest.fixture
def a_case(accessioner, accession_args):
    args = accession_args()
    args["parts"][0]["container_label"] = "Invented Label Identity"
    return accession_case(actor=accessioner, **args)


@pytest.fixture
def make_use(db):
    """Record a use directly, so that its time can be in the past (the transaction's clock is
    fixed for a whole test). By default one in force: started five minutes ago, thirty minutes
    long. `over=True` makes one past its time limit. Returns the use."""
    from datetime import timedelta

    from django.utils import timezone

    from emergency.models import EmergencyUse

    def make(user, case, *, over=False, minutes=30, started_ago=None, reason=None, **fields):
        if started_ago is None:
            started_ago = timedelta(hours=2) if over else timedelta(minutes=5)
        started = timezone.now() - started_ago
        values = {
            "user": user,
            "user_name": user.get_username(),
            "user_username": user.get_username(),
            "user_roles": "Histotechnologist",
            "case_id": case.pk,
            "reason": REASONS[0] if reason is None else reason,
            "explanation": "The ward called about an urgent finding.",
            "minutes": minutes,
            "started_at": started,
            "ends_at": started + timedelta(minutes=minutes),
        }
        values.update(fields)
        return EmergencyUse.objects.create(**values)

    return make


@pytest.fixture
def other_case(accessioner, accession_args):
    """A second case, of the same invented patient."""
    return accession_case(actor=accessioner, **accession_args())


def name_reveal(case):
    """The address of the patient name's Reveal on a case's page: the patient's own reveal,
    decided for that case (patients.views.patient_reveal with ?case=)."""
    from django.urls import reverse

    from cases.models import Case

    patient_id = Case.objects.values_list("patient_id", flat=True).get(pk=case.pk)
    return reverse("patients:reveal", args=[patient_id, "name"]) + f"?case={case.pk}"


def shown(use, reviewer):
    """The evidence the use's page issues `reviewer` now (emergency.services.review_evidence), as
    the review form carries it to emergency.services.record_review."""
    from emergency.models import EmergencyUse
    from emergency.services import review_evidence

    return review_evidence(EmergencyUse.objects.get(pk=getattr(use, "pk", use)), reviewer)
