"""Fixtures of the outbound tests: a folder on the server, a target for it, and a case ready to sign
through the real sign-out. Synthetic data."""

import pytest

from histology.tests.helpers import accession_case
from outbound import services
from reports.tests.conftest import *  # noqa: F403 - use the real sign-out workflow
from reports.tests.conftest import sign

FOLDER = "interface-engine"


@pytest.fixture
def administrator(make_user):  # noqa: F405
    return make_user("keeper", "admin")


@pytest.fixture
def root(settings, tmp_path):
    settings.OUTBOUND_ROOT = str(tmp_path)
    (tmp_path / FOLDER).mkdir()
    return tmp_path


@pytest.fixture
def target(administrator, root):
    return services.create_target(actor=administrator, name="Interface engine", folder=FOLDER)


@pytest.fixture
def change(administrator, target):
    """Edit the target as it now stands."""

    def run(**changes):
        target.refresh_from_db()
        values = {
            "actor": administrator,
            "target_id": target.pk,
            "expected_revision": target.revision,
            "name": target.name,
            "folder": target.folder,
            "is_active": target.is_active,
            "reason": "Moved",
            **changes,
        }
        return services.update_target(**values)

    return run


@pytest.fixture
def case(request, accessioner, accession_args, punch, formalin):  # noqa: F405
    """The case that is signed, with two parts; a demonstration case when a test asks for one."""
    return accession_case(
        actor=accessioner,
        **accession_args(
            demonstration=getattr(request, "param", False),
            parts=[
                {"site_text": site, "procedure": punch, "fixative": formalin}
                for site in ("Skin, left forearm", "Skin, right shoulder")
            ],
        ),
    )


@pytest.fixture
def signed(renderer, target, drafted, signer):  # noqa: F405
    """The message queued by signing the case out while the target is active."""
    sign(signer, drafted)
    return target.messages.get()
