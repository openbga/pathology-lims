"""The histology bench's figures on the dashboards (histology.dashboard): what each role's page
counts, that every figure opens a list with the same count (and its "ahead" count is that list
with Priority order ahead of the default), the oldest times, the fixative figure that is absent
until the laboratory sets its limit, and a page that runs as many queries for 1 case as for 40.
Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from catalog.models import Priority
from catalog.services import create_stain
from core.models import Lab
from histology.checking import record_checked, record_stained, reject_slide
from histology.checking import send_back as send_case_back
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from histology.services import gross_part
from histology.tests.helpers import accession_case
from stain_runs.models import Result
from stain_runs.tests.helpers import close, scan, start


def placed_in_fixative(actor, parts, when):
    """Set each part's time placed in fixative as a laboratory does once a case is accessioned: by
    the part's correction (the database lets a part's detail change only with one, cases migration
    0003)."""
    from cases.models import Case
    from cases.tests import issued

    for part in list(parts):
        part.refresh_from_db()
        case = Case.objects.get(pk=part.case_id)
        issued.correct_part(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=part.revision,
            expected_case_revision=case.revision,
            expected_patient=case.patient_id,
            reason="The time placed in fixative, set for the test.",
            fixed_at=when,
        )


pytestmark = pytest.mark.django_db

GROSSING = ["cases_to_gross", "fixative_too_long"]
FURTHER_QUEUE = "further_work_to_cut_and_stain"
FURTHER_WAITING = "my_waiting_for_further_work"
BENCH = [
    "blocks_to_cut",
    "slides_to_stain",
    "slides_to_check",
    "slides_to_cut_again",
    "slides_to_stain_again",
    "sent_back",
    FURTHER_QUEUE,
    "retrieval_requests",  # archive.dashboard
    "overdue_loans",
]
CLIENTS = ["organizations_without_contact"]
EXPECTED = {
    "admin": [
        "certificates_to_renew",
        "accounts_without_second_factor",
        "jobs_needing_attention",
        "notices_needing_attention",
        "outbound_messages_failed",
        "emergency_uses_awaiting_review",
        "my_workload_missing_days",
    ],
    "supervisor": [
        "work_by_stage",
        "unassigned_ready_for_review",
        "reportable_cases_waiting",
        "sent_back",
        "requisition_holds",
        "slides_rejected",
        "significant_findings_without_call",
    ],
    "pathologist": [
        "my_ready_for_review",
        "my_in_histology",
        "second_reviews_asked_of_me",
        "my_second_reviews_to_close",
        FURTHER_WAITING,
        "unassigned_ready_for_review",
        "my_significant_findings_without_call",
        *GROSSING,
    ],
    "pathologists_assistant": ["unassigned_ready_for_review", *GROSSING],
    "histotechnologist": BENCH,
    "cytotechnologist": ["nongyn_to_screen", "gynecology_to_screen", "my_workload_missing_days"],
    "client_services": [
        "organizations_without_contact",
        "clinicians_without_urgent_contact",
        "cases_without_files",
        "cases_without_clinician",
        "open_deficiencies",
        "report_versions_not_delivered",
        "amended_reports_without_notice",
    ],
    "billing": [
        "cases_without_bill_to",
        "charge_lines_to_review",
        "ready_lines_not_exported",
        "signed_cases_without_charge",
    ],
}
PANELS = ("second_reviews_asked_of_me", "my_second_reviews_to_close")
PATIENT_NAMES = ("Zzcasefamily", "Qqcasegiven")


@pytest.fixture(autouse=True)
def lab(db):
    return Lab.objects.create(pk=1, name="Example Laboratory")


@pytest.fixture
def limit(lab):
    """Longest time in fixative before grossing: 24 hours."""
    Lab.objects.filter(pk=1).update(fixative_limit_hours=24)
    return 24


@pytest.fixture
def urgent(db):
    """A priority the laboratory ranks before Routine (the default): a lower position."""
    return Priority.objects.create(code="URGENT", name="Urgent", position=1)


@pytest.fixture
def histo(make_user):
    return make_user("histo-dash", "histotechnologist")


def gross(assistant, case, part, notes=("Block",)):
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=list(notes),
    )
    return list(Block.objects.filter(part=part).order_by("number"))


def cut(actor, case, block, stain, count=1):
    return cut_slides(
        actor=actor, case_id=case.pk, cuts=[Cut(block.pk, 1, count)], kind="initial", stain=stain
    )


def reject(actor, case, slide, to_cut_again=True):
    slide.refresh_from_db()
    reject_slide(
        actor=actor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=to_cut_again,
    )


def new_case(accessioner, accession_args, punch, formalin, *, hours=1, parts=1, **changes):
    now = timezone.now()
    received = now - timedelta(hours=hours)
    return accession_case(
        actor=accessioner,
        **accession_args(
            received_at=received,
            collected_on=(received - timedelta(days=1)).date(),
            parts=[
                {"site_text": f"Skin {n}", "procedure": punch, "fixative": formalin}
                for n in range(parts)
            ],
            **changes,
        ),
    )


@pytest.fixture
def bench(
    accessioner, accession_args, assistant, histo, pathologist, he, urgent, punch, formalin, limit
):
    """Cases at every step the figures count, some urgent, some placed in fixative long ago:

    - to_gross: two parts, none grossed, urgent; part A placed in fixative 30 hours ago.
    - fresh: one part not grossed, placed 2 hours ago; and `untimed`: no time placed in fixative.
    - cutting: grossed, block A1 without a slide, urgent.
    - staining: A1-1 and A1-2 cut; A1-2 stained (to check); A1-1 to stain.
    - again: A1-1 rejected to be cut again, urgent.
    - back: ready for review, then sent back to histology.
    """
    now = timezone.now()

    def make(hours, **changes):
        return new_case(accessioner, accession_args, punch, formalin, hours=hours, **changes)

    to_gross = make(20, parts=2, priority=urgent)
    part = to_gross.parts.order_by("sequence").first()
    placed_in_fixative(accessioner, [part], now - timedelta(hours=30))
    fresh = make(3)
    placed_in_fixative(accessioner, fresh.parts.all(), now - timedelta(hours=2))
    untimed = make(40)

    cutting = make(10, priority=urgent)
    gross(assistant, cutting, cutting.parts.get())

    staining = make(9)
    block = gross(assistant, staining, staining.parts.get())[0]
    first, second = cut(histo, staining, block, he.pk, count=2)
    record_stained(actor=histo, case_id=staining.pk, slides=[second.pk])

    again = make(8, priority=urgent)
    block = gross(assistant, again, again.parts.get())[0]
    (slide,) = cut(histo, again, block, he.pk)
    record_stained(actor=histo, case_id=again.pk, slides=[slide.pk])
    reject(histo, again, slide)

    back = make(7)
    block = gross(assistant, back, back.parts.get())[0]
    (slide,) = cut(histo, back, block, he.pk)
    record_stained(actor=histo, case_id=back.pk, slides=[slide.pk])
    record_checked(actor=histo, case_id=back.pk, slides=[slide.pk])
    send_case_back(
        actor=pathologist, case_id=back.pk, reason="Review the section.", seen_handoffs=0
    )
    return {
        "to_gross": to_gross,
        "fresh": fresh,
        "untimed": untimed,
        "cutting": cutting,
        "staining": staining,
        "again": again,
        "back": back,
    }


def dashboard(client, user, **params):
    client.force_login(user)
    response = client.get(reverse("dashboard"), params)
    assert response.status_code == 200
    return response


def figures(response):
    return {figure["key"]: figure for figure in response.context["figures"]}


def listed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"].paginator.count


@pytest.mark.parametrize("role", ROLES)
def test_each_role_page_shows_the_figures_of_that_role(client, make_user, role, limit):
    response = dashboard(client, make_user(f"dash-{role}", role))
    assert response.context["role"] == role
    assert sorted(figures(response)) == sorted(EXPECTED[role])
    if not EXPECTED[role]:
        assert b"This page counts no work for the" in response.content


@pytest.mark.parametrize(
    "role, key, scope",
    [
        ("supervisor", "significant_findings_without_call", "all"),
        ("pathologist", "my_significant_findings_without_call", "mine"),
    ],
)
def test_empty_outstanding_findings_figures_open_their_scoped_lists(
    client, make_user, routine, role, key, scope
):
    response = dashboard(client, make_user(f"findings-{role}", role))
    figure = figures(response)[key]
    url = reverse("reports:outstanding_findings", query={"scope": scope})
    ahead_url = reverse("reports:outstanding_findings", query={"scope": scope, "ahead": "yes"})
    assert (figure["url"], figure["ahead_url"]) == (url, ahead_url)
    assert (figure["count"], figure["ahead"]) == (0, 0)
    body = response.content.decode()
    for link in (url, ahead_url):
        assert f'href="{link.replace("&", "&amp;")}"' in body
        assert listed(client, link) == 0


@pytest.mark.parametrize("role", ["pathologists_assistant", "pathologist", "histotechnologist"])
def test_every_figure_opens_a_list_with_the_same_count(client, make_user, bench, role):
    response = dashboard(client, make_user(f"count-{role}", role))
    shown = figures(response)
    assert sorted(shown) == sorted(EXPECTED[role])
    for key, figure in shown.items():
        if figure["kind"] == "grouped":
            assert listed(client, figure["url"]) == figure["count"], key
        figures_with_links = figure["rows"] if figure["kind"] == "grouped" else [figure]
        for row in figures_with_links:
            assert f'href="{row["url"].replace("&", "&amp;")}"' in response.content.decode()
            if key in PANELS:  # rows of a panel, not of the list: test_second_review_queues.py
                assert (row["count"], row["ahead_url"]) == (0, ""), key
                continue
            assert listed(client, row["url"]) == row["count"], key
            # The ahead count adds Priority order to the same filters.
            joiner = "&" if "?" in row["url"] else "?"
            assert listed(client, f"{row['url']}{joiner}ahead=yes") == row["ahead"], key
            assert listed(client, row["ahead_url"]) == row["ahead"], key


def test_the_bench_counts_and_oldest_times(client, histo, make_user, bench):
    pa = figures(dashboard(client, make_user("count-pa", "pathologists_assistant")))
    # to_gross, fresh and untimed wait at grossing; to_gross alone is urgent.
    assert (pa["cases_to_gross"]["count"], pa["cases_to_gross"]["ahead"]) == (3, 1)
    assert pa["cases_to_gross"]["oldest_at"] == bench["untimed"].received_at
    # Only to_gross's part A was placed in fixative longer ago than 24 hours: the fresh part is
    # within the limit, the untimed part is not counted at all.
    assert (pa["fixative_too_long"]["count"], pa["fixative_too_long"]["ahead"]) == (1, 1)
    part = bench["to_gross"].parts.order_by("sequence").first()
    part.refresh_from_db()
    assert pa["fixative_too_long"]["oldest_at"] == part.fixed_at

    bench_figures = figures(dashboard(client, histo))
    counts = {key: (value["count"], value["ahead"]) for key, value in bench_figures.items()}
    assert counts == {
        "blocks_to_cut": (1, 1),  # cutting's A1; the rejected slide's block is not counted
        "slides_to_stain": (1, 0),  # staining's A1-1
        "slides_to_check": (1, 0),  # staining's A1-2
        "slides_to_cut_again": (1, 1),  # again
        "slides_to_stain_again": (0, 0),
        "sent_back": (1, 0),  # back
        FURTHER_QUEUE: (0, None),
        "retrieval_requests": (0, 0),
        "overdue_loans": (0, 0),
    }
    cutting_block = Block.objects.get(part__case=bench["cutting"])
    assert bench_figures["blocks_to_cut"]["oldest_at"] == cutting_block.created_at
    to_stain = Slide.objects.get(part__case=bench["staining"], stained_at__isnull=True)
    assert bench_figures["slides_to_stain"]["oldest_at"] == to_stain.cut_at
    to_check = Slide.objects.get(part__case=bench["staining"], stained_at__isnull=False)
    assert bench_figures["slides_to_check"]["oldest_at"] == to_check.stained_at
    rejected = Slide.objects.get(part__case=bench["again"])
    assert bench_figures["slides_to_cut_again"]["oldest_at"] == rejected.rejected_at
    sent = bench["back"].send_backs.get()
    assert bench_figures["sent_back"]["oldest_at"] == sent.sent_at


def test_demonstration_records_are_counted_and_marked(
    client, make_user, accessioner, accession_args, punch, formalin, demonstration_patient
):
    new_case(
        accessioner,
        accession_args,
        punch,
        formalin,
        patient=demonstration_patient,
        demonstration=True,
    )
    new_case(accessioner, accession_args, punch, formalin)
    response = dashboard(client, make_user("demo-pa", "pathologists_assistant"))
    figure = figures(response)["cases_to_gross"]
    assert (figure["count"], figure["demonstration"]) == (2, 1)
    assert "1 demonstration record<" in response.content.decode()


def test_the_fixative_figure_is_absent_until_the_limit_is_set(
    client, make_user, accessioner, accession_args, punch, formalin
):
    made = new_case(accessioner, accession_args, punch, formalin, hours=50)
    placed_in_fixative(accessioner, made.parts.all(), timezone.now() - timedelta(hours=60))
    assistant = make_user("absent-pa", "pathologists_assistant")
    response = dashboard(client, assistant)
    assert list(figures(response)) == ["unassigned_ready_for_review", "cases_to_gross"]
    assert [section["key"] for section in response.context["sections"]] == ["work"]
    assert [row["key"] for row in response.context["absent"]] == ["fixative_too_long"]
    body = response.content.decode()
    assert "Shown once an administrator sets Longest time in fixative before grossing" in body
    # Asked for without a limit, the grossing filter is invalid: no rows, never every case.
    queue = client.get(reverse("histology:queue"), {"fixative": "over"})
    assert queue.context["page_obj"].paginator.count == 0
    assert "has not set a longest time in fixative" in queue.content.decode()
    # The choice is offered only once the limit is set.
    assert 'name="fixative"' not in client.get(reverse("histology:queue")).content.decode()

    Lab.objects.filter(pk=1).update(fixative_limit_hours=72)
    response = dashboard(client, assistant)
    figure = figures(response)["fixative_too_long"]
    assert figure["count"] == 0 and response.context["absent"] == []
    assert listed(client, figure["url"]) == 0
    assert 'name="fixative"' in client.get(reverse("histology:queue")).content.decode()
    Lab.objects.filter(pk=1).update(fixative_limit_hours=59)
    assert figures(dashboard(client, assistant))["fixative_too_long"]["count"] == 1


def test_fixative_limit_boundary(client, make_user, accessioner, accession_args, punch, formalin):
    """A part placed in fixative exactly as long ago as the limit is not yet over it."""
    now = timezone.now()
    made = new_case(accessioner, accession_args, punch, formalin, hours=30)
    Lab.objects.filter(pk=1).update(fixative_limit_hours=24)
    placed_in_fixative(
        accessioner, made.parts.all(), now - timedelta(hours=24) + timedelta(minutes=5)
    )
    assistant = make_user("edge-pa", "pathologists_assistant")
    assert figures(dashboard(client, assistant))["fixative_too_long"]["count"] == 0
    placed_in_fixative(accessioner, made.parts.all(), now - timedelta(hours=24, minutes=5))
    assert figures(dashboard(client, assistant))["fixative_too_long"]["count"] == 1


def test_without_a_default_priority_nothing_is_ahead(client, make_user, bench):
    Priority.objects.update(is_default=False)
    response = dashboard(client, make_user("nodefault-pa", "pathologists_assistant"))
    figure = figures(response)["cases_to_gross"]
    assert figure["count"] == 3 and figure["ahead"] == 0
    assert listed(client, reverse("histology:queue") + "?ahead=yes") == 0
    assert response.context["default_priority"] == ""


@pytest.mark.parametrize("role", ["pathologists_assistant", "histotechnologist", "pathologist"])
def test_the_page_never_names_the_patient(client, make_user, bench, role):
    body = dashboard(client, make_user(f"names-{role}", role)).content.decode()
    for name in PATIENT_NAMES:
        assert name not in body
    assert bench["to_gross"].patient.number not in body


def _many(accessioner, accession_args, assistant, histo, he, punch, formalin, count):
    """`count` cases spread over the bench's steps, so every figure has rows to count."""
    for index in range(count):
        made = new_case(accessioner, accession_args, punch, formalin, hours=index + 1, parts=2)
        placed_in_fixative(
            accessioner, made.parts.all(), timezone.now() - timedelta(hours=30 + index)
        )
        if index % 4 == 0:
            continue  # nothing grossed
        block = gross(assistant, made, made.parts.order_by("sequence").first())[0]
        if index % 4 == 1:
            continue  # a block to cut
        (slide,) = cut(histo, made, block, he.pk)
        if index % 4 == 2:
            record_stained(actor=histo, case_id=made.pk, slides=[slide.pk])
            reject(histo, made, slide)


@pytest.mark.parametrize("role", ["pathologists_assistant", "histotechnologist", "supervisor"])
def test_a_page_runs_as_many_queries_for_one_case_as_for_forty(
    client,
    make_user,
    accessioner,
    accession_args,
    assistant,
    histo,
    he,
    punch,
    formalin,
    limit,
    role,
):
    reader = make_user(f"queries-{role}", role)
    client.force_login(reader)

    def queries():
        client.get(reverse("dashboard"))  # warm caches (content types, permissions)
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        return len(captured.captured_queries), figures(response)

    _many(accessioner, accession_args, assistant, histo, he, punch, formalin, 1)
    one, few = queries()
    _many(accessioner, accession_args, assistant, histo, he, punch, formalin, 39)
    forty, many = queries()
    assert one == forty
    if role != "supervisor":
        assert sum(f["count"] for f in many.values()) > sum(f["count"] for f in few.values())


def test_repeat_figure_and_priority_list_match_with_one_and_forty_rows(
    client,
    accessioner,
    accession_args,
    assistant,
    histo,
    punch,
    formalin,
    urgent,
    supervisor,
    demonstration_patient,
):
    stain = create_stain(
        actor=supervisor,
        code="CTRL",
        name="Example control stain",
        kind="special",
        needs_control=True,
    )
    priority_case = new_case(
        accessioner,
        accession_args,
        punch,
        formalin,
        priority=urgent,
        patient=demonstration_patient,
        demonstration=True,
    )
    block = gross(assistant, priority_case, priority_case.parts.get())[0]
    (first,) = cut(histo, priority_case, block, stain.pk)
    old = start(histo, first)
    scan(histo, old, first)
    close(histo, old, "unacceptable")
    ended = Result.objects.get(run_id=old).ended_at
    client.force_login(histo)

    def read():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as queries:
            response = client.get(reverse("dashboard"))
        figure = figures(response)["slides_to_stain_again"]
        section = next(
            section for section in response.context["sections"] if section["key"] == "at_risk"
        )
        assert figure in section["figures"]
        assert figure["oldest_at"] == ended
        assert figure["demonstration"] == figure["ahead"] == 1
        assert listed(client, figure["url"]) == figure["count"]
        assert listed(client, figure["ahead_url"]) == 1
        assert listed(client, figure["url"] + "?ahead=invalid") == 0
        return len(queries), figure["count"]

    small, count = read()
    assert count == 1
    routine_case = new_case(accessioner, accession_args, punch, formalin)
    block = gross(assistant, routine_case, routine_case.parts.get())[0]
    later = cut(histo, routine_case, block, stain.pk, count=39)
    run_id = start(histo, *later)
    for slide in later:
        scan(histo, run_id, slide)
    close(histo, run_id, "missing")
    large, count = read()
    assert large == small and count == 40

    planned = start(histo, first)
    assert listed(client, reverse("stain_runs:repeat")) == 40
    scan(histo, planned, first)
    figure = figures(client.get(reverse("dashboard")))["slides_to_stain_again"]
    assert figure["count"] == 39 and figure["demonstration"] == figure["ahead"] == 0
    assert figure["oldest_at"] == Result.objects.get(run_id=run_id).ended_at
