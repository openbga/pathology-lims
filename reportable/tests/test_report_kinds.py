"""Every kind of report can be matched by its diagnosis, inside the signing transaction. A kind
whose content could not be read here would refuse the signature. Synthetic data."""

import json

import pytest

from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from reportable import services as reportable
from reportable.models import QueuedReport, RuleKind
from reports import services
from reports.models import ReportVersion
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import PASSWORD, sign, signed_in
from reports.tests.consultations import *  # noqa: F403 - consultation fixtures
from reports.tests.test_consultation_amendment_site import cytology_ready as cytology_ready
from reports.tests.test_consultation_amendment_site import grouped as grouped
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_remote_sites import consulted as consulted

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


@pytest.fixture
def match(supervisor):
    """A list that matches the first word of the version's own printed diagnosis, and one that
    matches none."""

    def run(text):
        for registry, value in (("Matching registry", text), ("Other registry", "zzz absent")):
            found = reportable.create_list(actor=supervisor, registry=registry, source="Invented")
            reportable.add_rules(
                actor=supervisor,
                list_id=found.pk,
                kind=RuleKind.TEXT,
                system_id=None,
                values=value,
            )

    return run


def check_queued(version):
    printed = json.loads(ReportVersion.objects.get(pk=version.pk).content)["diagnoses"]
    assert printed and all(row["diagnosis"] for row in printed)
    entry = QueuedReport.objects.get()
    assert (entry.version_id, entry.list.registry) == (version.pk, "Matching registry")


@pytest.mark.parametrize("material", ["cytology_ready", "grouped", "consulted"])
def test_each_kind_of_material_is_matched(request, match, signer, lab, material):
    from signout.models import Diagnosis

    case = request.getfixturevalue(material)
    match(Diagnosis.objects.filter(case=case).order_by("pk").first().text[:12])
    check_queued(sign(signer, case))


def test_a_gynecologic_report_is_matched(match, ready, direct, screener):
    with signed_in(screener):
        preview = preview_gynecology(screener, ready.pk)
        match(preview.content["diagnoses"][0]["diagnosis"][:12])
        version = services.sign_gynecology(
            actor=screener,
            case_id=ready.pk,
            seen=preview.seen,
            password=PASSWORD,
            otp=None,
        )
    check_queued(version)
