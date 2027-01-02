"""Whether a second reviewer agreed with the draft stays with the staff who read drafts: it is
not in the signed report, its data file, the message sent to another system, the client portal or
an assistant's answers. Synthetic data only."""

import json
import subprocess

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse

from accounts.roles import PATIENT_CAPABILITY
from assistants.tests.helpers import register
from assistants.tests.test_case_work import admin as admin
from assistants.tests.test_case_work import allowed as allowed
from assistants.tests.test_case_work import case_connection
from assistants.tests.test_case_work import enabled as enabled
from assistants.tests.test_lookups import call
from assistants.tests.test_transport import bearer
from clients.models import PortalAccess
from jobs.runner import run
from outbound import services as outbound
from reports.models import ReportVersion
from reports.selectors import version_data
from reports.tests.conftest import *  # noqa: F403 - the case, histology and sign-out fixtures
from reports.tests.conftest import poppler_program, sign
from signout import second_review

pytestmark = pytest.mark.django_db
REPLY = "Zzreply: the synthetic margin is involved."
# The answer as a page shows it, as the record stores it, and the names of what holds it.
TRACES = (
    "major discrepancy",
    '"major"',
    "second_review",
    "agreement with the draft",
    '"agreement"',
    "zzreply",
)


@pytest.fixture
def reviewed(slide_case, signer, make_user):  # noqa: F405
    """A case of the signer's whose second reviewer found a major discrepancy."""
    case, _slide = slide_case
    colleague = make_user("second-look", "pathologist")
    mark = second_review.draft_mark(case.pk)
    asked = second_review.ask_review(
        actor=signer,
        case_id=case.pk,
        reviewer=colleague.pk,
        parts=list(case.parts.values_list("pk", flat=True)),
        question="Zzquestion?",
        seen=mark,
    )
    second_review.reply_review(
        actor=colleague,
        case_id=case.pk,
        review_id=asked.pk,
        agreement="major",
        text=REPLY,
        seen=mark,
    )
    second_review.close_review(
        actor=signer,
        case_id=case.pk,
        review_id=asked.pk,
        outcome="resolved",
        note="Zznote.",
        seen=f"replied.{mark}",
    )
    return case


def absent(text):
    lowered = text.lower()
    return [trace for trace in TRACES if trace in lowered] == []


def test_the_answer_reaches_no_report_message_portal_page_or_assistant(
    client,
    settings,
    tmp_path,
    renderer,
    reviewed,
    signer,
    clinic,
    make_user,
    admin,
    allowed,
):
    signer.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    settings.OUTBOUND_ROOT = str(tmp_path)
    (tmp_path / "engine").mkdir()
    outbound.create_target(actor=admin, name="Interface engine", folder="engine")
    terms = {"clinical_text": True, "patient_identity": True}
    token = bearer(case_connection(signer, register(admin, allowed, **terms), **terms))

    def answers(**tools):
        for name, arguments in tools.items():
            result = call(token, name, arguments)
            assert result["isError"] is False, name
            assert absent(json.dumps(result)), name

    number = {"case_number": reviewed.number}
    answers(find_cases={}, open_case=number, read_case_text=number)
    version = sign(signer, reviewed)
    answers(open_case=number, read_case_text=number)
    answers(read_report_version={"version_number": version.number})

    stored = ReportVersion.objects.with_content().get()
    assert absent(json.dumps(stored.content, default=str))
    _facts, data = version_data(signer, version.number)
    assert absent(data.decode())
    run(only=["send_outbound"])
    (sent,) = (tmp_path / "engine").iterdir()
    assert absent(sent.read_text())

    reader = make_user("practice-reader", client=clinic)
    PortalAccess.objects.create(user=reader, client=clinic, whole_organization=True)
    client.force_login(reader)
    page = client.get(reverse("portal:case", args=[reviewed.pk]))
    assert page.status_code == 200 and version.number in page.content.decode()
    assert absent(page.content.decode())
    pdf = client.get(reverse("portal:download", args=[version.number])).getvalue()
    text = subprocess.check_output([poppler_program("pdftotext"), "-layout", "-", "-"], input=pdf)
    assert reviewed.number in text.decode() and absent(text.decode())

    # Staff who read drafts do see it, so the traces above are the right ones to look for.
    client.force_login(signer)
    shown = client.get(reverse("signout:case", args=[reviewed.pk])).content.decode()
    assert "Major discrepancy" in shown and REPLY in shown
