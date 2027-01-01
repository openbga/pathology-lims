"""An order linked to a signed-out case, and unlinked from it, of a deactivated organization."""

import pytest

from cases.models import Case
from portal_orders import linking
from portal_orders.accession import linked_case
from reports.models import ReportVersion
from reports.tests.conftest import *  # noqa: F403 - a synthetic case ready to sign
from reports.tests.conftest import sign

pytestmark = pytest.mark.django_db


def test_a_signed_out_case_is_linked_and_unlinked(drafted, submit, signer, clinic, make_user):
    order = submit()
    sign(signer, drafted)
    linker = make_user("linker", "client_services", grant=True)
    type(clinic).objects.filter(pk=clinic.pk).update(is_active=False)
    before = Case.objects.filter(pk=drafted.pk).values().get()
    signed = list(ReportVersion.objects.values())

    found = linking.find_case(linker, order, drafted.number)
    link = linking.link_case(
        actor=linker,
        order_id=order.pk,
        case_number=drafted.number,
        shown=linking.evidence(linker, order, found),
        reason="The order differs from the case in the date of birth.",
    )
    assert linked_case(order.pk, order.number).pk == drafted.pk
    linking.unlink_case(
        actor=linker, order_id=order.pk, seen=link.pk, reason="It belongs to another case."
    )
    assert linked_case(order.pk, order.number) is None
    assert Case.objects.filter(pk=drafted.pk).values().get() == before
    assert list(ReportVersion.objects.values()) == signed
