"""Every kind of signed report is queued for an active target and written to its folder. The copy is
built inside the signing transaction, so a kind that could not be built would refuse the signature
in a laboratory with a target. Synthetic data."""

import pytest

from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from outbound import outbox
from outbound.models import Status
from reports import services
from reports.models import ReportVersion
from reports.selectors import preview_gynecology, version_data
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import PASSWORD, sign, signed_in
from reports.tests.consultations import *  # noqa: F403 - consultation fixtures
from reports.tests.test_consultation_amendment_site import cytology_ready as cytology_ready
from reports.tests.test_consultation_amendment_site import grouped as grouped
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_remote_sites import add, amend
from reports.tests.test_remote_sites import consulted as consulted

from .conftest import FOLDER

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


@pytest.fixture
def reader(make_user):
    return make_user("copy-reader", "supervisor", grant=True)


def check_delivery(root, target, reader, versions):
    """One waiting message for each version, then one file each, equal to the download."""
    waiting = target.messages.filter(status=Status.WAITING)
    assert sorted(waiting.values_list("version__number", flat=True)) == sorted(
        version.number for version in versions
    )
    assert ReportVersion.objects.count() == len(versions)
    assert outbox.deliver_due() == {"messages_sent": len(versions)}
    assert {path.name for path in (root / FOLDER).iterdir()} == {
        f"{version.number}.json" for version in versions
    }
    for version in versions:
        _facts, expected = version_data(reader, version.number)
        assert (root / FOLDER / f"{version.number}.json").read_bytes() == expected


def test_an_addendum_and_an_amendment_are_sent_like_the_original(
    root, target, reader, signer, drafted
):
    first = sign(signer, drafted)
    second = add(signer, drafted, first)
    third = amend(signer, drafted, second)
    assert list(ReportVersion.objects.order_by("pk").values_list("kind", flat=True)) == [
        "original",
        "addendum",
        "amendment",
    ]
    check_delivery(root, target, reader, [first, second, third])


@pytest.mark.parametrize("material", ["cytology_ready", "grouped", "consulted"])
def test_each_kind_of_material_is_sent(request, root, target, reader, signer, lab, material):
    version = sign(signer, request.getfixturevalue(material))
    check_delivery(root, target, reader, [version])


def test_a_gynecologic_report_is_sent(root, target, reader, ready, direct, screener):
    with signed_in(screener):
        version = services.sign_gynecology(
            actor=screener,
            case_id=ready.pk,
            seen=preview_gynecology(screener, ready.pk).seen,
            password=PASSWORD,
            otp=None,
        )
    check_delivery(root, target, reader, [version])
