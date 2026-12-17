"""Check both worklist links for an administrator with historical assignments."""

import pytest
from django.contrib.auth.models import Group

from signout.tests.test_dashboard import (  # noqa: F401 - fixtures
    figures,
    listed,
    page,
    review,
    urgent,
)

pytestmark = pytest.mark.django_db


def test_my_counts_equal_linked_lists_after_role_removal(client, pathologist, review):  # noqa: F811
    pathologist.groups.add(Group.objects.get_or_create(name="admin")[0])
    pathologist.groups.remove(Group.objects.get(name="pathologist"))
    shown = figures(page(client, pathologist, role="pathologist"))
    counts = {}
    lists = {}
    for key in ("my_ready_for_review", "my_in_histology", "unassigned_ready_for_review"):
        item = shown[key]
        counts[key] = (item["count"], item["ahead"])
        lists[key] = (listed(client, item["url"]), listed(client, item["ahead_url"]))
    assert counts == lists
