"""The Rejected slides list (histology.rejected_views) and the supervisor's Slides rejected figure
(histology.rejections, histology.dashboard): who may open the list, its rows, its filters at the
laboratory's midnight, the figure's four numbers over both periods and their boundary days, its
links opening the list with the numerator's count, and its query budget. Synthetic data only."""

import datetime
import re
from unittest import mock

import pytest
from django.db import connection, transaction
from django.db.models import Max
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from catalog.models import Stain
from core import demo
from core.audit import record_event
from core.dashboards import Reading, laboratory_time
from core.lists import filtered_rows
from core.models import Lab
from histology.checking import record_checked, record_stained, reject_slide
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Block, Slide
from histology.rejections import (
    REJECTED_FILTERS,
    day_start,
    periods,
    rejected_slides,
    slides_rejected,
)
from histology.services import gross_part
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

READERS = {"admin", "supervisor", "histotechnologist"}
PATIENT_NAMES = ("Zzcasefamily", "Qqcasegiven")
ZONE = "America/New_York"


def upcoming(hour, minute=30):
    """The first HH:MM UTC at least an hour after the test run's clock (timezone.now:
    the real clock, or the one the 01:30 and 23:30 UTC runs pin): a pin never earlier than the
    times fixtures record from the clock, whatever day and hour the tests run."""
    base = timezone.now() + datetime.timedelta(hours=1)
    moment = base.astimezone(datetime.UTC).replace(
        hour=hour, minute=minute, second=0, microsecond=0
    )
    return moment if moment >= base else moment + datetime.timedelta(days=1)


# The clock pinned in the evening of the laboratory's day, after midnight UTC (01:30) and before
# it (23:30). Tests take the hour and work the instant out when they start (upcoming), never at
# import: a test that starts long after collection still gets a pin later than every receipt time
# a fixture takes from the clock (sibling rule 15).
PIN_HOURS = [1, 23]
LIST = reverse("histology:rejected")


@pytest.fixture(autouse=True)
def laboratory_zone(settings):
    settings.TIME_ZONE = ZONE


@pytest.fixture
def lab(db):
    return Lab.objects.create(pk=1, name="Example Laboratory")


@pytest.fixture
def histo(make_user):
    return make_user("histo-r", "histotechnologist")


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


# --- Small helpers, as histology/tests/test_staining_pages.py has them -------------------------


def gross(assistant, case, part, notes):
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=notes,
    )
    return list(Block.objects.filter(part=part).order_by("number"))


def cut(actor, case, block, count=1, kind="initial"):
    first = (Slide.objects.filter(block=block).aggregate(top=Max("number"))["top"] or 0) + 1
    stain = None if kind == "unstained" else Stain.objects.get(code="HE").pk
    return cut_slides(
        actor=actor, case_id=case.pk, cuts=[Cut(block.pk, first, count)], kind=kind, stain=stain
    )


def at(moment):
    """The clock read as `moment` by what runs inside."""
    return mock.patch.object(timezone, "now", return_value=moment)


def stain(actor, case, slide, moment):
    with at(moment):
        record_stained(actor=actor, case_id=case.pk, slides=[slide.pk])


def check(actor, case, slide, moment):
    stain(actor, case, slide, moment)
    with at(moment):
        record_checked(actor=actor, case_id=case.pk, slides=[slide.pk])


def reject(actor, case, slide, moment=None, to_cut_again=False, reason="Folded section."):
    slide.refresh_from_db()
    with at(moment or timezone.now()):
        return reject_slide(
            actor=actor,
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=slide.revision,
            reason=reason,
            to_cut_again=to_cut_again,
        )


def listed(client, address, **params):
    response = client.get(address, params)
    assert response.status_code == 200
    return response


def codes(response):
    return [row["code"] for row in response.context["page_obj"]]


def count(response):
    return response.context["page_obj"].paginator.count


def demonstration_case(accessioner, accession_args, assistant, demonstration_patient):
    made = accession_case(
        actor=accessioner,
        **accession_args(patient=demonstration_patient, demonstration=True),
    )
    return made, gross(assistant, made, made.parts.get(), ["Demonstration"])[0]


def seal(lab, actor):
    """Seal the laboratory as seed_demo does (core.demo)."""
    with transaction.atomic():
        record_event(
            actor=actor,
            action=demo.SEAL_ACTION,
            obj=lab,
            after={"seal": demo.seal_for(lab, actor)},
            reason="Demonstration laboratory for a test.",
        )
    assert demo.is_sealed(lab)


# --- Who may open the list ----------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_supervisors_and_histotechnologists_read_the_list_and_no_other_role(
    client, make_user, case, blocks, he, histo, role
):
    reject(histo, case, cut(histo, case, blocks[0])[0])
    client.force_login(make_user(f"reader-{role}", role))
    response = client.get(LIST)
    if role in READERS:
        assert response.status_code == 200 and case.number in response.content.decode()
    else:
        assert response.status_code == 403
        assert case.number not in response.content.decode()


def test_a_portal_account_is_refused(client, make_user, clinic, case, blocks, he, histo):
    reject(histo, case, cut(histo, case, blocks[0])[0])
    client.force_login(make_user("portal-r", client=clinic))
    response = client.get(LIST)
    assert response.status_code == 403 and case.number not in response.content.decode()


def test_a_roleless_account_is_refused(client, make_user):
    client.force_login(make_user("no-roles-r"))
    assert client.get(LIST).status_code == 403


def test_an_anonymous_visitor_is_sent_to_sign_in(client):
    response = client.get(LIST)
    assert response.status_code == 302 and "login" in response["Location"]


# --- Rows and columns ---------------------------------------------------------------------------


def test_rows_show_case_slide_stain_who_when_why_and_cutting_again(client, case, blocks, he, histo):
    first, second, third = cut(histo, case, blocks[0], count=3)
    now = timezone.now()
    reject(histo, case, first, now - datetime.timedelta(hours=3), reason="Chatter in section.")
    reject(histo, case, second, now - datetime.timedelta(hours=2), to_cut_again=True)
    reject(histo, case, third, now - datetime.timedelta(hours=1), to_cut_again=True)
    cut_again(
        actor=histo,
        case_id=case.pk,
        slide_id=third.pk,
        first=4,
        stain=Stain.objects.get(code="HE").pk,
    )
    client.force_login(histo)
    response = listed(client, LIST)
    # Newest rejection first.
    assert codes(response) == ["A1-3", "A1-2", "A1-1"]
    rows = {row["code"]: row for row in response.context["page_obj"]}
    assert rows["A1-3"]["cut_again"] == "Cut again as A1-4"
    assert rows["A1-2"]["cut_again"] == "Not cut again yet"
    assert rows["A1-1"]["cut_again"] == "Not to be cut again"
    body = response.content.decode()
    assert f'href="{reverse("histology:staining-case", args=[case.pk])}"' in body
    assert "Hematoxylin and eosin (HE)" in body and "histo-r" in body
    assert "Chatter in section." in body and "Folded section." in body
    assert f">{laboratory_time(Slide.objects.get(pk=first.pk).rejected_at)}</time>" in body
    # A slide not rejected is not listed.
    assert "A1-4" not in codes(response)


def test_the_list_never_names_the_patient(client, case, blocks, he, histo, patient):
    reject(histo, case, cut(histo, case, blocks[0])[0])
    client.force_login(histo)
    body = listed(client, LIST).content.decode()
    assert case.number in body
    assert not any(name in body for name in PATIENT_NAMES) and patient.number not in body


def test_the_queue_and_the_list_share_the_tabs_for_their_readers(client, make_user, histo):
    client.force_login(histo)
    for address, current in ((reverse("histology:staining"), "Queue"), (LIST, "Rejected slides")):
        body = listed(client, address).content.decode()
        assert re.findall(r'aria-current="page">(.*?)</a>', body.split("vr-section-tabs")[1])[
            :1
        ] == [current]
        assert f'href="{LIST}"' in body
    client.force_login(make_user("tabs-path", "pathologist"))
    assert "vr-section-tabs" not in listed(client, reverse("histology:staining")).content.decode()


# --- Filters ------------------------------------------------------------------------------------


@pytest.mark.parametrize("hour", PIN_HOURS)
def test_date_filters_turn_at_the_laboratorys_midnight(
    client, monkeypatch, case, blocks, he, histo, hour
):
    moment = upcoming(hour)
    monkeypatch.setattr(timezone, "now", lambda: moment)
    today = periods(moment)[0][1]
    yesterday = today - datetime.timedelta(days=1)
    midnight = day_start(today)
    made = cut(histo, case, blocks[0], count=3)
    reject(histo, case, made[0], midnight)  # the first instant of today
    reject(histo, case, made[1], midnight - datetime.timedelta(microseconds=1))  # yesterday
    reject(histo, case, made[2], moment - datetime.timedelta(minutes=1))  # this evening
    client.force_login(histo)
    days = {"today": today.isoformat(), "yesterday": yesterday.isoformat()}
    assert codes(listed(client, LIST, rejected_from=days["today"])) == ["A1-3", "A1-1"]
    assert codes(listed(client, LIST, rejected_to=days["yesterday"])) == ["A1-2"]
    both = listed(client, LIST, rejected_from=days["yesterday"], rejected_to=days["today"])
    assert codes(both) == ["A1-3", "A1-1", "A1-2"]
    one_day = listed(client, LIST, rejected_from=days["yesterday"], rejected_to=days["yesterday"])
    assert codes(one_day) == ["A1-2"]
    # The same days whatever zone is active: the laboratory's midnight, not the thread's.
    for zone in ("UTC", "Pacific/Kiritimati", "Pacific/Pago_Pago"):
        with timezone.override(zone):
            rows = filtered_rows(
                rejected_slides(histo), {"rejected_from": days["today"]}, **REJECTED_FILTERS
            )
            assert {slide.number for slide in rows} == {1, 3}, zone


def test_an_end_before_the_start_is_an_invalid_filter_showing_no_rows(
    client, case, blocks, he, histo
):
    reject(histo, case, cut(histo, case, blocks[0])[0])
    client.force_login(histo)
    response = listed(client, LIST, rejected_from="2026-12-10", rejected_to="2026-12-01")
    assert count(response) == 0 and "End date must be on or after the start date." in (
        response.content.decode()
    )


def test_kind_and_demonstration_filters(
    client,
    accessioner,
    accession_args,
    assistant,
    demonstration_patient,
    case,
    blocks,
    he,
    histo,
):
    reject(histo, case, cut(histo, case, blocks[0])[0])  # A1-1, stained
    reject(histo, case, cut(histo, case, blocks[1], kind="unstained")[0])  # A2-1, unstained
    shown, block = demonstration_case(accessioner, accession_args, assistant, demonstration_patient)
    reject(histo, shown, cut(histo, shown, block)[0])
    client.force_login(histo)
    every = listed(client, LIST)
    assert count(every) == 3 and f"{shown.number}</a> (demonstration)" in every.content.decode()
    assert sorted(codes(listed(client, LIST, kind="stained"))) == ["A1-1", "A1-1"]
    assert codes(listed(client, LIST, kind="unstained")) == ["A2-1"]
    left_out = listed(client, LIST, demonstration="leave_out")
    assert count(left_out) == 2 and shown.number not in left_out.content.decode()
    assert count(listed(client, LIST, kind="stained", demonstration="leave_out")) == 1
    assert count(listed(client, LIST, q=shown.number)) == 1
    assert count(listed(client, LIST, kind="anything")) == 0  # an invalid filter: no rows


def test_the_list_runs_as_many_queries_for_more_rows_than_a_page(client, case, blocks, he, histo):
    client.force_login(histo)

    def queries():
        client.get(LIST)  # warm caches (content types, permissions)
        with CaptureQueriesContext(connection) as captured:
            response = client.get(LIST)
        assert response.status_code == 200
        return len(captured.captured_queries), response

    made = cut(histo, case, blocks[0], count=31)
    reject(histo, case, made[0])
    one, _ = queries()
    for slide in made[1:]:
        reject(histo, case, slide)
    many, response = queries()
    assert count(response) == 31 and len(response.context["page_obj"]) == 25
    assert one == many


# --- The supervisor's figure --------------------------------------------------------------------


def figure(client, user):
    client.force_login(user)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    shown = {row["key"]: row for row in response.context["figures"]}
    return shown.get("slides_rejected"), response


@pytest.fixture
def spread(
    monkeypatch,
    accessioner,
    accession_args,
    assistant,
    demonstration_patient,
    case,
    blocks,
    he,
    histo,
    lab,
    request,
):
    """Slides checked and rejected across both periods and their boundary days, with the clock
    pinned at the next `request.param` o'clock (an hour, UTC; upcoming), worked out as the test
    starts, plus an unstained slide and a demonstration case's slides."""
    moment = upcoming(request.param)
    monkeypatch.setattr(timezone, "now", lambda: moment)
    (first, _last), (previous_first, _previous_last) = periods(moment)
    start, previous_start = day_start(first), day_start(previous_first)
    second = datetime.timedelta(seconds=1)
    made = cut(histo, case, blocks[0], count=8)
    r1, r2, c1, c2, p1, p2, out1, out2 = made
    stain(histo, case, r1, start - second)
    reject(histo, case, r1, start)  # the first instant of the period
    check(histo, case, r2, moment - datetime.timedelta(hours=1))
    reject(histo, case, r2, moment - datetime.timedelta(minutes=30))  # checked and rejected: once
    check(histo, case, c1, moment - datetime.timedelta(hours=2))
    check(histo, case, c2, start - second)  # the last instant of the previous period
    reject(histo, case, c2, moment - datetime.timedelta(minutes=10))
    reject(histo, case, p1, previous_start)  # the first instant of the previous period
    check(histo, case, p2, previous_start + datetime.timedelta(hours=1))
    reject(histo, case, out1, previous_start - second)  # before both periods
    check(histo, case, out2, previous_start - second)
    reject(histo, case, cut(histo, case, blocks[1], kind="unstained")[0], moment)  # left out
    shown, block = demonstration_case(accessioner, accession_args, assistant, demonstration_patient)
    rejected, checked = cut(histo, shown, block, count=2)
    reject(histo, shown, rejected, moment - datetime.timedelta(minutes=5))
    check(histo, shown, checked, moment - datetime.timedelta(minutes=5))
    return moment


@pytest.mark.parametrize("spread", PIN_HOURS, indirect=True)
def test_the_figure_counts_both_periods_and_their_boundary_days(client, supervisor, spread):
    shown, _ = figure(client, supervisor)
    rate = shown["rate"]
    (_first, last), (_previous_first, previous_last) = periods(spread)
    assert (rate["count"], rate["denominator"]) == (3, 4)
    assert (rate["previous"], rate["previous_denominator"]) == (1, 3)
    assert rate["share"] == "75.0%" and rate["previous_share"] == "33.3%"
    assert rate["period"] == f"28 days to {last.isoformat()}"
    assert rate["previous_period"] == f"28 days to {previous_last.isoformat()}"
    assert (rate["numerator_label"], rate["denominator_label"]) == (
        "Rejected",
        "Checked or rejected",
    )


@pytest.mark.parametrize("spread", PIN_HOURS, indirect=True)
def test_the_figure_opens_the_list_with_the_numerators_count(client, supervisor, spread):
    shown, response = figure(client, supervisor)
    (first, last), (previous_first, previous_last) = periods(spread)
    assert "kind=stained" in shown["url"] and "demonstration=leave_out" in shown["url"]
    assert f"rejected_from={first.isoformat()}" in shown["url"]
    assert f"rejected_to={last.isoformat()}" in shown["url"]
    assert f"rejected_from={previous_first.isoformat()}" in shown["rate"]["previous_url"]
    assert f"rejected_to={previous_last.isoformat()}" in shown["rate"]["previous_url"]
    body = response.content.decode()
    for address in (shown["url"], shown["rate"]["previous_url"]):
        assert f'href="{address.replace("&", "&amp;")}"' in body
    assert count(listed(client, shown["url"])) == shown["rate"]["count"] == 3
    assert count(listed(client, shown["rate"]["previous_url"])) == shown["rate"]["previous"] == 1


@pytest.mark.parametrize("spread", PIN_HOURS[:1], indirect=True)
def test_a_sealed_demonstration_keeps_its_demonstration_records(client, supervisor, lab, spread):
    seal(lab, supervisor)
    shown, _ = figure(client, supervisor)
    rate = shown["rate"]
    assert (rate["count"], rate["denominator"]) == (4, 6)  # the demonstration case's two slides
    assert (rate["previous"], rate["previous_denominator"]) == (1, 3)
    assert "demonstration=" not in shown["url"] and "kind=stained" in shown["url"]
    assert count(listed(client, shown["url"])) == 4
    assert count(listed(client, shown["rate"]["previous_url"])) == 1


@pytest.mark.parametrize("role", ROLES)
def test_the_figure_is_on_the_supervisors_page_only(client, make_user, lab, role):
    shown, response = figure(client, make_user(f"page-{role}", role))
    assert response.context["role"] == role
    assert (shown is not None) is (role == "supervisor")


def test_the_definition_names_its_clock_calendar_periods_and_exclusions(client, supervisor, lab):
    shown, _ = figure(client, supervisor)
    text = shown["definition"]
    for words in (
        "last 28 laboratory days",
        "checked or rejected",
        "by when each slide was rejected",
        "laboratory's time zone",
        "the 28 days before",
        "Unstained slides are left out",
        "sealed demonstration",
        "cancelled cases will be left out once cases can be cancelled",
        "The laboratory interprets this figure; it makes no compliance claim.",
    ):
        assert words in text, words


def test_the_figure_reads_in_two_queries_after_the_role_check(supervisor, lab):
    reading = Reading(
        reader=supervisor, roles=frozenset({"supervisor"}), now=timezone.now(), lab=lab
    )
    with CaptureQueriesContext(connection) as captured:
        slides_rejected(reading)
    # readable_cases checks the reader's roles, as for every figure; then the seal and the counts.
    assert len(captured.captured_queries) == 3


def test_a_supervisor_page_runs_as_many_queries_for_one_rejected_slide_as_for_forty(
    client, supervisor, lab, case, blocks, he, histo
):
    client.force_login(supervisor)

    def queries():
        client.get(reverse("dashboard"))  # warm caches (content types, permissions)
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse("dashboard"))
        assert response.status_code == 200
        shown = {row["key"]: row for row in response.context["figures"]}
        return len(captured.captured_queries), shown["slides_rejected"]["count"]

    made = cut(histo, case, blocks[0], count=40)
    reject(histo, case, made[0])
    one, counted = queries()
    assert counted == 1
    for slide in made[1:]:
        reject(histo, case, slide)
    forty, counted = queries()
    assert counted == 40 and one == forty
