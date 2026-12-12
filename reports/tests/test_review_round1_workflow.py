"""Release through work queues, histology and the demonstration (review round 1, the reviewer's
module adopted; SO04: a released case takes no histology work; SO05: a closed case's page does not
say its diagnosis is being drafted). Synthetic records only."""

from io import StringIO

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES, SIGN_OUT_CAPABILITY, has_capability
from cases.models import Case
from cases.status import status_of
from cases.tests.conftest import PASSWORD
from core import demo
from core.models import AccessRecord, AuditEvent, Lab, SignOff
from histology.checking import record_checked, record_stained, reject_slide
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.services import add_blocks
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.conftest import sign
from signout.diagnosis import save_diagnosis
from signout.models import Assignment, Diagnosis, DiagnosisRevision

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


def listed(client, route, **params):
    response = client.get(reverse(route), params)
    assert response.status_code == 200, route
    return response.context["page_obj"].paginator.count


def figures(client, user):
    client.force_login(user)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    return {figure["key"]: figure for figure in response.context["figures"]}


def test_signed_filter_and_assignment_lists_after_release_across_staff_roles(
    client, signer, drafted, another_case, make_user
):
    client.force_login(signer)
    assert listed(client, "signout:worklist", q=drafted.number, group="ready") == 1
    version = sign(signer, drafted)
    for role in ROLES:
        reader = signer if role == "pathologist" else make_user(f"release-{role}", role)
        client.force_login(reader)
        assert listed(client, "cases:list", status="open", q=drafted.number) == 0, role
        assert listed(client, "cases:list", status="ready_for_review", q=drafted.number) == 0, role
        assert listed(client, "cases:list", status="signed_out", q=drafted.number) == 1, role
        assert listed(client, "cases:list", status="open", q=another_case.number) == 1, role
        for route in ("cases:detail", "signout:case"):
            page = client.get(reverse(route, args=[drafted.pk]))
            assert page.status_code == 200, (route, role)
            assert reverse("reports:version", args=[version.number]).encode() in page.content
            assert b"Zzcasefamily" not in page.content
        if role in ("pathologist", "supervisor", "pathologists_assistant", "admin"):
            selection = {} if reader == signer else {"pathologist": signer.pk}
            assert listed(client, "signout:worklist", q=drafted.number, **selection) == 0, role
            assert listed(client, "signout:unassigned", q=another_case.number) == 1, role
        else:
            assert client.get(reverse("signout:worklist")).status_code == 403
            assert client.get(reverse("signout:unassigned")).status_code == 403

    # An inactive holder would send an open case to Unassigned. Closure takes precedence.
    signer.is_active = False
    signer.save(update_fields=["is_active"])
    client.force_login(make_user("roster-reviewer", "supervisor"))
    assert listed(client, "signout:unassigned") == 1
    assert listed(client, "signout:unassigned", q=drafted.number) == 0
    assert Assignment.objects.get(case=drafted).pathologist_id == signer.pk


def test_dashboard_figures_follow_their_drilldowns_while_a_control_case_stays_open(
    client, slide_case, signer, supervisor, accessioner, another_case
):
    case, _slide = slide_case
    for signed in (False, True):
        if signed:
            sign(signer, case)
        expected = 1 if signed else 2
        supervisor_figures = figures(client, supervisor)
        work = supervisor_figures["work_by_stage"]
        assert work["count"] == expected
        assert client.get(work["url"]).context["page_obj"].paginator.count == expected
        rows = {row["code"]: row for row in work["rows"]}
        assert "signed_out" not in rows
        for stage, count in (("accessioned", 1), ("ready_for_review", int(not signed))):
            row = rows[stage]
            assert row["count"] == count
            assert client.get(row["url"]).context["page_obj"].paginator.count == count
        # Performance counts checked slides at the time of the act, including released cases.
        rate = supervisor_figures["slides_rejected"]["rate"]
        assert (rate["count"], rate["denominator"]) == (0, 1)
        accession_figures = figures(client, accessioner)
        for name in ("cases_without_files", "cases_without_clinician"):
            figure = accession_figures[name]
            assert figure["count"] == expected
            assert client.get(figure["url"]).context["page_obj"].paginator.count == expected


def bench_work(client, technician, case):
    counts = figures(client, technician)
    return {
        "grossing queue": listed(client, "histology:queue", q=case.number),
        "microtomy queue": listed(client, "histology:microtomy", q=case.number),
        "staining queue": listed(client, "histology:staining", q=case.number),
        **{
            key: counts[key]["count"]
            for key in (
                "blocks_to_cut",
                "slides_to_stain",
                "slides_to_check",
                "slides_to_cut_again",
            )
        },
    }


def test_a_rejection_form_open_before_release_cannot_put_the_case_back_on_the_bench(
    client, signer, slide_case, histotechnologist
):
    case, slide = slide_case
    client.force_login(histotechnologist)
    url = reverse("histology:reject", args=[case.pk, slide.pk])
    form = client.get(url).context["form"]
    number = sign(signer, case).number
    before = bench_work(client, histotechnologist, case)
    assert all(count == 0 for count in before.values())

    client.post(
        url,
        {
            "expected_revision": form["expected_revision"].value(),
            "seen_controls": form["seen_controls"].value(),
            "reason": "A fold was found during the example check.",
            "to_cut_again": "yes",
        },
    )
    slide.refresh_from_db()
    assert status_of(histotechnologist, case) == "signed_out"
    assert ReportVersion.objects.get(report__case=case).number == number
    observed = {**bench_work(client, histotechnologist, case), "needs recut": slide.to_cut_again}
    assert observed == {**before, "needs recut": False}


@pytest.mark.parametrize("operation", ["add block", "cut level", "prepare touch"])
def test_released_case_cannot_accumulate_new_open_work_outside_an_addendum(
    client, signer, slide_case, assistant, histotechnologist, he, operation
):
    case, slide = slide_case
    sign(signer, case)
    before = bench_work(client, histotechnologist, case)
    assert all(count == 0 for count in before.values())
    try:
        if operation == "add block":
            add_blocks(
                actor=assistant,
                case_id=case.pk,
                part_id=slide.part_id,
                first_number=2,
                blocks=["Synthetic additional block"],
            )
        elif operation == "cut level":
            cut_slides(
                actor=histotechnologist,
                case_id=case.pk,
                cuts=[Cut(slide.block_id, 2, 1)],
                kind="level",
                stain=he.pk,
            )
        else:
            prepare_from_part(
                actor=histotechnologist,
                case_id=case.pk,
                part_id=slide.part_id,
                first=1,
                count=1,
                kind="touch",
                stain=he.pk,
            )
    except ValidationError:
        pass
    assert status_of(histotechnologist, case) == "signed_out"
    assert bench_work(client, histotechnologist, case) == before


def test_closed_case_does_not_tell_staff_its_diagnosis_is_being_drafted(
    client, signer, drafted, make_user
):
    version = sign(signer, drafted)
    stale = []
    for role in ["billing", "client_services", "histotechnologist", "cytotechnologist"]:
        client.force_login(make_user("synthetic-closing-" + role, role))
        response = client.get(reverse("signout:case", args=[drafted.pk]))
        assert response.status_code == 200 and version.number.encode() in response.content
        assert b"Compound melanocytic nevus" not in response.content
        if b"A diagnosis is being drafted." in response.content:
            stale.append(role)
    assert not stale, stale


def test_an_issued_original_cannot_start_a_second_histology_cycle(
    slide_case, signer, histotechnologist, he
):
    case, slide = slide_case
    version = sign(signer, case)
    file_before = bytes(ReportFile.objects.get(pk=version.pk).pdf)
    completed = []
    try:
        reject_slide(
            actor=histotechnologist,
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=slide.revision,
            reason="Synthetic quality check.",
            to_cut_again=True,
        )
        completed.append("rejected")
        replacement = cut_again(
            actor=histotechnologist, case_id=case.pk, slide_id=slide.pk, first=2, stain=he.pk
        )
        completed.append("recut")
        record_stained(actor=histotechnologist, case_id=case.pk, slides=[replacement.pk])
        completed.append("stained")
        record_checked(actor=histotechnologist, case_id=case.pk, slides=[replacement.pk])
        completed.append("checked")
    except ValidationError:
        pass
    assert ReportVersion.objects.count() == 1
    assert bytes(ReportFile.objects.get(pk=version.pk).pdf) == file_before
    assert completed == [], completed


def run_command(name, **kwargs):
    output = StringIO()
    call_command(name, stdout=output, stderr=output, verbosity=0, **kwargs)
    return output.getvalue()


DEMO_SHARED = PASSWORD
DEMO_PRIVATE = PASSWORD + "-private"


@pytest.fixture
def demo_settings(settings, monkeypatch):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", DEMO_PRIVATE)
    monkeypatch.setenv("DEMO_PASSWORD", DEMO_SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", DEMO_PRIVATE)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")


@pytest.mark.django_db(transaction=True)
def test_repeated_real_lab_setup_grants_no_signatures_or_signing_capabilities(demo_settings):
    options = {
        "lab_name": "Example River Laboratory",
        "admin_username": "river-keeper",
        "admin_email": "river@example.invalid",
    }
    run_command("setup_lab", **options)
    assert "Nothing to change" in run_command("setup_lab", **options)
    permission = Permission.objects.get(
        content_type__app_label="accounts", codename=SIGN_OUT_CAPABILITY
    )
    assert Group.objects.filter(name__in=ROLES).count() == len(ROLES)
    assert not permission.group_set.exists()
    assert not permission.user_set.exists()
    assert not Report.objects.exists()
    with pytest.raises(CommandError):
        run_command("reset_demo", interactive=False)
    assert Lab.objects.get().name == options["lab_name"]
    assert User.objects.get(username=options["admin_username"]).is_active


def release_snapshot():
    models = (
        Assignment,
        Diagnosis,
        DiagnosisRevision,
        Report,
        ReportVersion,
        ReportFile,
        SignOff,
        AuditEvent,
        AccessRecord,
    )
    return {model: list(model.objects.order_by("pk").values()) for model in models}


def sample_ready():
    case = Case.objects.get(submitter_reference="DEMO-REQ-003", is_demonstration=True)
    reviewer = User.objects.get(username="demo_pathologist")
    assert has_capability(reviewer, SIGN_OUT_CAPABILITY)
    assert status_of(reviewer, case) == "ready_for_review"
    assert case.assignments.get().pathologist_id == reviewer.pk
    assert not ReportVersion.objects.exists()
    assert not ReportFile.objects.exists()
    assert not SignOff.objects.filter(meaning="signed_out").exists()
    holders = User.objects.filter(user_permissions__codename=SIGN_OUT_CAPABILITY)
    assert list(holders.values_list("username", flat=True)) == ["demo_pathologist"]
    return case, reviewer


@pytest.mark.django_db(transaction=True)
def test_reseed_preserves_a_visitors_signed_report_and_other_draft_then_reset_restores_sample(
    client, demo_settings
):
    run_command("seed_demo", announce_accounts=True)
    assert demo.is_sealed(Lab.objects.get())
    case, reviewer = sample_ready()
    baseline = release_snapshot()
    run_command("seed_demo", announce_accounts=True)
    assert release_snapshot() == baseline

    other = Case.objects.get(submitter_reference="DEMO-REQ-013")
    draft = save_diagnosis(
        actor=reviewer,
        case_id=other.pk,
        parts=[other.parts.order_by("sequence").first().pk],
        text="Synthetic visitor draft recorded before reset.",
    )
    released = sign(reviewer, case, password=DEMO_SHARED)
    client.force_login(reviewer)
    download = client.get(reverse("reports:download", args=[released.number]))
    assert download.status_code == 200 and download["Content-Type"] == "application/pdf"
    before = release_snapshot()
    run_command("seed_demo", announce_accounts=True)
    assert release_snapshot() == before
    assert status_of(reviewer, case) == "signed_out"

    run_command("reset_demo", interactive=False, announce_accounts=True)
    restored, pathologist = sample_ready()
    assert demo.is_sealed(Lab.objects.get())
    assert restored.submitter_reference == case.submitter_reference
    assert not Diagnosis.objects.filter(text=draft.text).exists()
    assert not AccessRecord.objects.filter(object_type="reports.reportversion").exists()
    assert not AuditEvent.objects.filter(action="report.signed_out").exists()
    assert sign(pathologist, restored, password=DEMO_SHARED).number == f"{restored.number}-R1"
