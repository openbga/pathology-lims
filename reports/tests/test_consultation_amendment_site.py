"""Only a report with the frozen outside consultation can clear a printed part site."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse

from catalog.models import CaseKind
from catalog.tests.kinds import CASE_TYPE
from consultations.tests.arrivals import item
from core.models import SignOff
from core.signoffs import intact
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from histology.tests.helpers import accession_case
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests import test_cytology_release
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign
from reports.tests.consultations import *  # noqa: F403 - consultation fixtures
from reports.tests.consultations import diagnose
from reports.tests.gynecology_helpers import before_remote_sites
from reports.tests.test_amendment_document import poppler
from reports.tests.test_amendment_release import review
from reports.tests.test_database import run
from reports.tests.test_gynecology_amendments import direct as direct
from reports.tests.test_gynecology_amendments import examined as examined
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release

pytestmark = pytest.mark.django_db
cytology_ready = test_cytology_release.ready
CLEAR = [("site:A", "")]
PRIOR = ("reports", "0023_consultation_release")
CURRENT = ("reports", "0024_consultation_amendment_site")


@pytest.fixture
def grouped(accessioner, consultation_args, supervisor, signer, lab):
    args = consultation_args(
        parts=[{"site_text": "Earlier example"}, {"site_text": "Second example"}],
        items=[item(), item("b", group=2)],
    )
    case = accession_case(actor=accessioner, **args)
    diagnose(case, signer, supervisor)
    return case


def test_a_clear_follows_the_grouped_diagnosis_through_later_issues(
    grouped, signer, viewer_signer, client, renderer
):
    original = sign(signer, grouped)
    before = version_content(viewer_signer, original.number)
    original_pdf = version_pdf(viewer_signer, original.number)[1]
    cleared = amendment(viewer_signer, grouped, original, values=CLEAR)
    added = addendum(signer, grouped, cleared)
    restored = amendment(signer, grouped, added, values=[("site:A", "Revised example")])
    again = amendment(signer, grouped, restored, values=CLEAR)
    client.force_login(viewer_signer)
    for version, site in (
        (original, "Earlier example"),
        (cleared, ""),
        (added, ""),
        (restored, "Revised example"),
        (again, ""),
    ):
        body = version_content(viewer_signer, version.number)
        assert body["consultation"] == before["consultation"]
        assert body["client"] == before["client"]
        assert body["diagnoses"] == before["diagnoses"]
        assert [part["site"] for part in body["parts"]] == [site, "Second example"]
        assert intact(
            SignOff.objects.get(record_type="reports.reportversion", record_id=version.pk)
        )
        if "amendment" in body:
            assert body["amendment"]["changes"] == ["Site (A)"]
        heading = ("Part A · " + site if site else "Part A") + "; Part B · Second example"
        page = client.get(reverse("reports:version", args=[version.number]))
        pdf = version_pdf(viewer_signer, version.number)[1]
        assert f'<h3 class="vr-verbatim">{heading}</h3>' in page.content.decode()
        assert heading in " ".join(poppler(pdf, "-layout").decode().split())
    assert version_content(viewer_signer, original.number) == before
    assert version_pdf(viewer_signer, original.number)[1] == original_pdf
    assert grouped.parts.get(designator="A").site_text == "Earlier example"


def refuse_clear(case, original, signer, client):
    with pytest.raises(ValidationError) as refusal:
        saved(signer, case, original, values=CLEAR)
    assert "site:A" in refusal.value.message_dict
    client.force_login(signer)
    page = client.get(reverse("reports:amend", args=[original.number]))
    assert "clear_site:A" not in page.context["form"].fields
    database_refuses_clear(original)


def database_refuses_clear(original):
    with pytest.raises(IntegrityError, match="valid text"), transaction.atomic():
        run(
            """SELECT reports_corrected_fields(content::jsonb, '{"site:A":""}', '["Site (A)"]')
               FROM reports_reportversion WHERE id = %s""",
            [original.pk],
        )


@pytest.mark.parametrize("earlier_consultation", [False, True])
def test_ordinary_and_earlier_consultation_reports_keep_required_sites(
    drafted, surgical, supervisor, signer, synthetic_pdf, client, earlier_consultation
):
    if earlier_consultation:
        CASE_TYPE.change(supervisor, surgical, kind=CaseKind.CONSULTATION)
    refuse_clear(drafted, sign(signer, drafted), signer, client)


def test_cytology_keeps_required_sites(cytology_ready, signer, synthetic_pdf, client):
    refuse_clear(cytology_ready, sign(signer, cytology_ready), signer, client)


def test_gynecology_keeps_required_sites(synthetic_pdf, examined, direct, signer, client):
    refuse_clear(examined, direct, signer, client)


def corrected_fields_sql():
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT pg_get_functiondef(
               'reports_corrected_fields(jsonb,jsonb,jsonb,text,timestamptz)'::regprocedure)"""
        )
        return cursor.fetchone()[0]


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_other_checks_and_refuses_rollback_after_a_clear(
    ready, signer, synthetic_pdf
):
    first = sign(signer, ready)
    second = amendment(signer, ready, first)
    records = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff)
    with restore_release():
        migrate(PRIOR)
        with before_remote_sites():
            previous = corrected_fields_sql()
            assert CURRENT not in applied()
            database_refuses_clear(second)
            migrate(CURRENT)
            updated = corrected_fields_sql()
            for fragment in ("reports_local_time(", "reports_gynecology_fields(", "'adequacy:'"):
                assert fragment in updated
            assert updated != previous
            migrate(PRIOR)
            assert corrected_fields_sql() == previous
            migrate(CURRENT)
            assert archive(*records) == records
            saved(signer, ready, second, values=CLEAR)
            with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0024"):
                migrate(PRIOR)
            third = amendment(signer, ready, second, seen=review(signer, ready, second).seen)
            amendment(signer, ready, third)
            with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0024"):
                migrate(PRIOR)
            assert CURRENT in applied() and corrected_fields_sql() == updated
