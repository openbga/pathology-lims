"""Only a visible signed issue can say which part of an addition remains current."""

import re

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from attachments.models import Attachment
from cases.tests import conftest as case_fixtures
from clients import portal_cases
from clients.models import PortalAccess
from clients.tests.test_portal_amendments import signed_table
from clients.tests.test_portal_cases import detail, pdf
from clients.tests.test_portal_cases import reader as reader
from referrals import sources
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - build and sign an actual case
from reports.tests.test_referral_release import REVISED, SUMMARY, correct, issue
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

WITHDRAWAL = "Synthetic withdrawal wording only printed on the signed report."
ACTIVE_LABEL = "Added findings still apply"
WITHDRAWAL_LABEL = "Withdrawal explanation"
base_accession_args = case_fixtures.accession_args


@pytest.fixture
def accession_args(base_accession_args, clinic_site):
    def at_site(**details):
        return base_accession_args(**({"site": clinic_site} | details))

    return at_site


def rows_for(client, case):
    response = client.get(detail(case))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    for private in (
        NUMBER.strip(),
        NAME,
        SUMMARY,
        REVISED,
        WITHDRAWAL,
        "/originals/",
        *Attachment.objects.values_list("sha256", flat=True),
    ):
        assert private not in response.content.decode()
    return dict(
        re.findall(r'<tr id="report-([^"]+)"[^>]*>(.*?)</tr>', signed_table(response), flags=re.S)
    )


def test_portal_withdrawal_labels_follow_only_the_visible_signed_replacements(
    client,
    linked,
    sent,
    supervisor,
    signer,
    viewer_signer,
    reader,
    make_user,
    clinic,
    clinic_site,
    monkeypatch,
):
    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    ordinary = addendum(signer, case, first)
    sources.withdraw(**action(supervisor, sent))
    withdrawn = correct(viewer_signer, case, addition, summary=WITHDRAWAL)

    client.force_login(reader)
    rows = rows_for(client, case)
    assert "Replaced" in rows[addition.number]
    assert WITHDRAWAL_LABEL in rows[withdrawn.number] and ACTIVE_LABEL not in rows[withdrawn.number]
    assert ACTIVE_LABEL in rows[ordinary.number]
    assert pdf(withdrawn) in rows[withdrawn.number]

    carried = amendment(signer, case, withdrawn, values=[("site:A", "Printed site correction")])
    shared = amendment(signer, case, first, values=[("site:A", "Shared correction")])
    restricted = make_user("site-only-summary-reader", client=clinic)
    limited = PortalAccess.objects.create(user=restricted, client=clinic)
    client.force_login(restricted)
    assert client.get(detail(case)).status_code == 404
    assert client.get(pdf(carried)).status_code == 404
    limited.sites.add(clinic_site)
    with CaptureQueriesContext(connection) as queried:
        rows = rows_for(client, case)
    assert "Replaced" in rows[withdrawn.number] and WITHDRAWAL_LABEL not in rows[withdrawn.number]
    assert WITHDRAWAL_LABEL in rows[carried.number] and ACTIVE_LABEL not in rows[carried.number]
    assert "Earlier shared context" in rows[carried.number]
    assert "Current shared findings" in rows[shared.number]
    assert ACTIVE_LABEL in rows[ordinary.number]
    assert not any(
        protected in statement["sql"]
        for statement in queried
        for protected in ('"report_number"', '"attachments_attachmentblob"', '"amendment_values"')
    )

    sources.upload(**intake(supervisor, sent, SECOND, report_number="Restored example"))
    assert WITHDRAWAL_LABEL in rows_for(client, case)[carried.number]
    restored = correct(viewer_signer, case, carried, summary=REVISED)
    rows = rows_for(client, case)
    assert "Replaced" in rows[carried.number] and WITHDRAWAL_LABEL not in rows[carried.number]
    assert ACTIVE_LABEL in rows[restored.number] and WITHDRAWAL_LABEL not in rows[restored.number]

    # A partial report grant must never fill in the hidden amendment or infer its contents.
    scoped = portal_cases.portal_versions
    monkeypatch.setattr(
        portal_cases,
        "portal_versions",
        lambda user: scoped(user).exclude(pk__in=[withdrawn.pk, restored.pk]),
    )
    hidden = rows_for(client, case)
    assert withdrawn.number not in hidden and restored.number not in hidden
    assert withdrawn.number not in "".join(hidden.values())
    assert restored.number not in "".join(hidden.values())
    assert (
        ACTIVE_LABEL not in hidden[carried.number]
        and WITHDRAWAL_LABEL not in hidden[carried.number]
    )
    assert client.get(pdf(withdrawn)).status_code == 404
    assert client.get(pdf(restored)).status_code == 404
