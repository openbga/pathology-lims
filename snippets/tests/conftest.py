import pytest

from catalog.tests.conftest import make_user, plain_static_storage, portal_user  # noqa: F401


@pytest.fixture
def pathologist(make_user):  # noqa: F811
    return make_user("snippet-personal", "pathologist")


@pytest.fixture
def supervisor(make_user):  # noqa: F811
    return make_user("snippet-shared", "supervisor")
