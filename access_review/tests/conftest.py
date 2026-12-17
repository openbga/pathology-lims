"""Synthetic laboratory accounts and examples."""

import pytest
from django.contrib.auth.models import Permission

from accounts.roles import REVIEW_ACCESS_CAPABILITY
from emergency.tests.conftest import *  # noqa: F403 - the case and emergency access fixtures


@pytest.fixture
def review_grant(db):
    return Permission.objects.get(
        codename=REVIEW_ACCESS_CAPABILITY, content_type__app_label="accounts"
    )


@pytest.fixture
def reader(make_user, review_grant):
    reader = make_user("activity-reviewer", "billing")
    reader.user_permissions.add(review_grant)
    return reader


@pytest.fixture
def viewer(supervisor, review_grant):
    supervisor.user_permissions.add(review_grant)
    return supervisor
