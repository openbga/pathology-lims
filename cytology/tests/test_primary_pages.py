"""Gynecologic screening pages keep case access, worklist counts and current evidence aligned."""

from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from accounts.roles import SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import laboratory_date
from catalog.models import Priority
from clients.services import set_portal_access
from core.models import AccessRecord
from cytology.models import GynecologyScreen
from cytology.workload_selectors import rolling_summary
from histology.tests.conftest import demonstration_patient as demonstration_patient
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.models import Assignment
from signout.services import assign_case

from .primary_helpers import choices, grant, ready_case, revise, screen
from .rescreen_helpers import complete_review, configure
from .test_gynecology_history import gynecology_case as gynecology_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def ready(accessioner, accession_args, screener, histotechnologist, he, clinic_site):
    def site_accession(**changes):
        return accession_args(site=clinic_site, **changes)

    return ready_case(accessioner, site_accession, screener, histotechnologist, he)


@pytest.fixture
def eligible(pathologist):
    grant_capabilities(pathologist, SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY)
    return pathologist


def grant_capabilities(user, *names):
    user.user_permissions.add(
        *Permission.objects.filter(codename__in=names, content_type__app_label="accounts")
    )


def detail(case):
    return reverse("cytology:gynecology", args=[case.pk])


def action(case, name):
    return reverse("cytology:gynecology-action", args=[case.pk, name])


def queue(name=None):
    url = reverse("cytology:screening")
    return f"{url}?queue={name}" if name else url


def access_for(response):
    return AccessRecord.objects.filter(request_ref=response["X-Request-ID"])


def input_from(response):
    return {field.html_name: field.value() or "" for field in response.context["form"]}


def select(case, interpretation, adequacy):
    return {
        "interpretation": interpretation.pk,
        **{f"adequacy_{part.pk}": adequacy.pk for part in case.parts.all()},
    }


def test_case_and_bench_links_respect_roles_and_read_scope(
    client,
    ready,
    gynecology_case,
    cyto_case,
    screener,
    supervisor,
    accessioner,
    histotechnologist,
    make_user,
    clinic,
    clinic_site,
    other_clinic,
    patient,
):
    for case in (ready, gynecology_case):
        for route in (
            "cases:detail",
            "signout:case",
            "histology:slides",
            "histology:staining-case",
        ):
            url = reverse(route, args=[case.pk])
            client.force_login(screener)
            page = client.get(url)
            assert page.status_code == 200 and detail(case).encode() in page.content
            assert access_for(page).get().patient_at_read_id == case.patient_id
            client.force_login(histotechnologist)
            page = client.get(url)
            assert page.status_code == 200 and detail(case).encode() not in page.content
    client.force_login(screener)
    assert client.get(detail(cyto_case)).status_code == 404
    response = client.get(detail(gynecology_case))
    assert response.context["primary_action"][0] == "Slides"
    assert b"Screening blocked" in response.content
    assert b"Screening setup required" in client.get(detail(ready)).content

    client.force_login(supervisor)
    response = client.get(detail(ready))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert access_for(response).get().patient_at_read_id == patient.pk
    assert patient.number.encode() not in response.content
    assert action(ready, "screen").encode() not in response.content
    assert client.get(action(ready, "screen")).status_code == 403

    site_portal = make_user("site-portal", client=clinic)
    set_portal_access(
        actor=accessioner, user_id=site_portal.pk, expected_client_id=clinic.pk, sites=[clinic_site]
    )
    other_portal = make_user("other-client-portal", client=other_clinic)
    set_portal_access(
        actor=accessioner,
        user_id=other_portal.pk,
        expected_client_id=other_clinic.pk,
        whole_organization=True,
    )
    for denied in (
        accessioner,
        histotechnologist,
        site_portal,
        other_portal,
        make_user("privileged-without-role", is_superuser=True, is_staff=True),
    ):
        client.force_login(denied)
        for url in (
            detail(ready),
            detail(gynecology_case),
            action(ready, "screen"),
            queue("gynecology"),
        ):
            response = client.get(url)
            assert response.status_code == 403
            assert not access_for(response).exists()


def test_forms_recover_then_record_correct_and_void(client, ready, screener, supervisor, make_user):
    client.force_login(screener)
    interpretation, adequacy = choices(supervisor)
    other_interpretation, other_adequacy = choices(supervisor, suffix="2")
    create = action(ready, "screen")
    opened = client.get(create, HTTP_X_VR_FORM="1")
    assert opened.status_code == 200 and "no-store" in opened["Cache-Control"]
    assert opened.context["form"]["interpretation"].value() is None
    assert input_from(opened) == {
        "evidence": input_from(opened)["evidence"],
        "higher_risk": "",
        **{key: "" for key in select(ready, interpretation, adequacy)},
    }
    assert b"data-vr-kept-fields" not in opened.content
    assert b"Recorded as screener." in opened.content
    assert access_for(opened).get().patient_at_read_id == ready.patient_id

    entered = input_from(opened) | select(ready, interpretation, adequacy)
    key = next(name for name in entered if name.startswith("adequacy_"))
    incomplete = client.post(
        create, {name: value for name, value in entered.items() if name != key}
    )
    assert incomplete.status_code == 409 and b"submission was incomplete" in incomplete.content
    error = client.post(create, entered | {key: ""})
    assert error.status_code == 200 and error.context["form"].has_error(key, "required")
    assert error.context["form"]["interpretation"].value() == str(interpretation.pk)
    assert access_for(error).get().patient_at_read_id == ready.patient_id
    started = client.post(create, entered)
    assert started.status_code == 302 and started.url == detail(ready)
    assert not access_for(started).exists()
    first = GynecologyScreen.objects.get(case=ready)
    assert first.interpretation == interpretation and first.reason == ""

    same_choice = revise(supervisor, interpretation, position=12, allow_release=False)
    correction_url = action(ready, "correct")
    correction = input_from(client.get(correction_url))
    assert correction["interpretation"] == same_choice.pk
    no_change = client.post(correction_url, correction | {"reason": "Synthetic reason."})
    assert no_change.status_code == 200
    assert b"Change a selection before saving a correction." in no_change.content
    assert GynecologyScreen.objects.count() == 1

    corrected = correction | {key: other_adequacy.pk, "reason": "Reviewed example selection."}
    assert client.post(correction_url, corrected).url == detail(ready)
    head = GynecologyScreen.objects.latest("number")
    assert head.action == "correct" and head.previous == first
    assert head.interpretation == interpretation
    page = client.get(detail(ready))
    assert b"Earlier entry 1" in page.content and b"Reviewed example selection." in page.content
    assert b" Revision" in page.content and " ·  · " not in page.content.decode()

    withdrawal_url = action(ready, "void")
    form = input_from(client.get(withdrawal_url))
    assert set(form) == {"evidence", "reason"}
    assert client.post(withdrawal_url, form | {"reason": "Withdrawing the example."}).url == detail(
        ready
    )
    voided = GynecologyScreen.objects.latest("number")
    assert voided.action == "void" and voided.previous == head
    assert b"The last screening was voided." in client.get(detail(ready)).content

    another = make_user("another-screener", "cytotechnologist")
    client.force_login(another)
    form = input_from(client.get(create))
    assert not form["interpretation"] and "reason" in form
    assert client.post(
        create,
        form | select(ready, other_interpretation, adequacy) | {"reason": "New example work."},
    ).url == detail(ready)
    latest = GynecologyScreen.objects.latest("number")
    assert latest.action == "screen" and latest.previous == voided and latest.recorded_by == another


def test_changed_facts_retire_open_form_without_echoing_reason(
    client, ready, screener, supervisor, accessioner, reason
):
    current = choices(supervisor)
    _, alternate = choices(supervisor, suffix="2")
    screen(screener, ready, *current)
    client.force_login(screener)
    correction = action(ready, "correct")
    original = input_from(client.get(correction))
    key = next(name for name in original if name.startswith("adequacy_"))
    form = original | {key: alternate.pk, "reason": "Unsaved synthetic work."}
    new = revise(supervisor, alternate, position=15)
    response = client.post(correction, form, HTTP_X_VR_FORM="1")
    assert response.status_code == 409 and b"Unsaved synthetic work." not in response.content
    assert access_for(response).get().patient_at_read_id == ready.patient_id

    form.update(input_from(client.get(correction)))
    form.update({key: new.pk, "reason": "Unsaved synthetic work."})
    hold = raised(accessioner, ready, reason, holding=True)
    response = client.post(correction, form)
    assert response.status_code == 409 and b"Resolve the requisition hold" in response.content
    assert b"Unsaved synthetic work." not in response.content
    assert len(access_for(response)) == 1
    assert GynecologyScreen.objects.count() == 1
    decided(supervisor, hold)
    page = client.get(detail(ready))
    assert b"no longer covers this case" in page.content and b"Record new screening" in page.content
    assert b"Awaiting confirmation" not in page.content and b"Awaiting release" not in page.content
    assert action(ready, "correct").encode() not in page.content
    assert action(ready, "void").encode() not in page.content


@pytest.mark.parametrize(
    ("change", "same_author"),
    [
        ({"is_unsatisfactory": True}, True),
        ({"wording": "Revised example wording"}, False),
        ({"is_active": False}, True),
    ],
)
def test_choice_change_that_ends_coverage_requires_new_screening_and_workload(
    client, ready, screener, supervisor, make_user, change, same_author
):
    interpretation, adequacy = choices(supervisor, is_negative=False, allow_release=False)
    replacement, _ = choices(supervisor, suffix="NEW", is_negative=False, allow_release=False)
    first = screen(screener, ready, interpretation, adequacy)
    revised = revise(supervisor, interpretation, **change)
    selected = revised if revised.is_active else replacement
    colleague = make_user("new-example-screener", "cytotechnologist")
    new_screen = action(ready, "screen")
    correct = action(ready, "correct")
    for actor in (screener, colleague):
        client.force_login(actor)
        page = client.get(detail(ready))
        assert b"Record new screening" in page.content and new_screen.encode() in page.content
        assert correct.encode() not in page.content
        assert client.get(correct).context["form"] is None

    actor = screener if same_author else colleague
    client.force_login(actor)
    opened = client.get(new_screen)
    before = opened.context["workload_state"].slide_count
    data = input_from(opened) | select(ready, selected, adequacy)
    invalid = client.post(new_screen, data)
    assert invalid.context["form"].has_error("reason", "required")
    assert client.post(new_screen, data | {"reason": "Reviewed current choices."}).url == detail(
        ready
    )
    latest = GynecologyScreen.objects.latest("number")
    assert latest.action == "screen" and latest.previous == first and latest.recorded_by == actor
    assert latest.interpretation == selected
    assert rolling_summary(actor, timezone.now())[0].slide_count == before + ready.parts.count()


def test_confirmation_and_direct_release_links_require_live_eligibility(
    client,
    ready,
    screener,
    supervisor,
    eligible,
    make_user,
):
    offered = choices(supervisor)
    screen(screener, ready, *offered)
    complete_review(make_user, ready)
    sign_url = reverse("reports:gynecology-sign", args=[ready.pk]).encode()
    take = reverse("signout:take", args=[ready.pk]).encode()
    confirmation_status = b"Awaiting confirmation by a pathologist other than the screener"
    direct_status = b"Awaiting release by the screener"
    client.force_login(screener)
    response = client.get(detail(ready))
    assert confirmation_status in response.content and direct_status not in response.content
    assert sign_url not in response.content and take not in response.content
    client.force_login(eligible)
    response = client.get(detail(ready))
    assert take in response.content and b"Take this case" in response.content
    assert sign_url not in response.content
    direct_take = client.post(take.decode(), {"seen": "0"})
    assert direct_take.url == reverse("signout:case", args=[ready.pk])
    assert sign_url in client.get(detail(ready)).content
    current = Assignment.objects.get(case_id=ready.pk)
    other = make_user("other-pathologist", "pathologist")
    assigned = assign_case(
        actor=supervisor,
        case_id=ready.pk,
        pathologist=other,
        seen=current.pk,
        reason="Reassign synthetic work.",
    )
    response = client.get(detail(ready))
    assert take in response.content and b"Take over" in response.content
    takeover = client.post(
        take.decode(), {"seen": str(assigned.pk), "reason": "Covering example work."}
    )
    assert takeover.url == direct_take.url
    response = client.get(detail(ready))
    assert sign_url in response.content and take not in response.content
    grant(supervisor, screener)
    response = client.get(detail(ready))
    assert direct_status in response.content and confirmation_status not in response.content
    assert sign_url not in response.content and take not in response.content

    client.force_login(screener)
    assert sign_url in client.get(detail(ready)).content
    grant(supervisor, screener, granted=False)
    assert sign_url not in client.get(detail(ready)).content


def assert_figure(client, key, cases, *, oldest=None, ahead=(), demo=0):
    dashboard = client.get(reverse("dashboard"))
    figure = next(item for item in dashboard.context["figures"] if item["key"] == key)
    assert (figure["count"], figure["oldest_at"], figure["ahead"], figure["demonstration"]) == (
        len(cases),
        oldest,
        len(ahead),
        demo,
    )
    for url, expected in ((figure["url"], cases), (figure["ahead_url"], ahead)):
        assert f'href="{escape(url)}"'.encode() in dashboard.content
        page = client.get(url)
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert not access_for(page).exists()
        rows = page.context["page_obj"]
        assert rows.paginator.count == len(expected)
        assert {row["pk"] for row in rows} == {case.pk for case in expected}
        for case in expected:
            assert detail(case).encode() in page.content
    return figure


def test_queue_filters_and_figures_share_scope_count_age_and_links(
    client,
    ready,
    gynecology_case,
    screener,
    supervisor,
    eligible,
    accessioner,
    accession_args,
    demonstration_patient,
    make_user,
    patient,
):
    urgent = Priority.objects.create(code="FIRST", name="First", position=1)
    earlier = ready.received_at - timedelta(days=2)
    demo = accession_case(
        actor=accessioner,
        **accession_args(
            case_type=ready.case_type,
            priority=urgent,
            patient=demonstration_patient,
            received_at=earlier,
            collected_on=laboratory_date(earlier),
            demonstration=True,
        ),
    )
    client.force_login(screener)
    assert client.get(queue()).context["page_obj"].paginator.count == 0
    figure = assert_figure(
        client,
        "gynecology_to_screen",
        [ready, gynecology_case, demo],
        oldest=earlier,
        ahead=[demo],
        demo=1,
    )
    assert parse_qs(urlsplit(figure["ahead_url"]).query) == {
        "queue": ["gynecology"],
        "ahead": ["yes"],
    }
    assert patient.number.encode() not in client.get(figure["url"]).content
    assert client.get(queue("confirmation")).status_code == 403
    assert client.get(queue("bogus")).status_code == 400
    assert client.get(queue("gynecology") + "&queue=confirmation").status_code == 400
    no_match = client.get(figure["url"] + "&q=absent")
    assert b"No matching cases" in no_match.content and figure["url"].encode() in no_match.content

    offered = choices(supervisor)
    first = screen(screener, ready, *offered)
    complete_review(make_user, ready)
    assert client.get(queue("direct")).context["page_obj"].paginator.count == 0
    client.force_login(eligible)
    assert client.get(queue()).url == queue("confirmation")
    assert client.get(queue("gynecology")).status_code == 403
    assert client.get(queue("direct")).status_code == 403
    found = assert_figure(
        client,
        "gynecology_to_confirm",
        [ready],
        oldest=first.recorded_at,
    )
    assert found["area"] == "cytology_supervision"
    rendered = client.get(found["url"] + "&sort=-screened")
    assert rendered.context["sort"] == "-screened"
    assert b"of <strong>1</strong> case" in rendered.content
    assert b"of <strong>1</strong> cases" not in rendered.content
    assert rendered.context["page_obj"][0]["screened_at"] == first.recorded_at

    grant(supervisor, screener)
    assert_figure(client, "gynecology_to_confirm", [])
    client.force_login(screener)
    assert client.get(queue("direct")).context["page_obj"].paginator.count == 1
    admin = make_user("admin-only", "admin")
    grant_capabilities(admin, SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY)
    client.force_login(admin)
    assert client.get(queue("direct")).status_code == 403
    assert client.get(queue("confirmation")).status_code == 403


def test_list_and_dashboard_queries_do_not_grow_with_queue_size(
    client, gynecology_case, screener, accessioner, accession_args
):
    client.force_login(screener)
    urls = (reverse("dashboard"), queue("gynecology"))
    for url in urls:
        assert client.get(url).status_code == 200

    def read(url):
        with CaptureQueriesContext(connection) as queries:
            response = client.get(url)
        return response, [entry["sql"] for entry in queries]

    first = [read(url) for url in urls]
    for _ in range(39):
        accession_case(actor=accessioner, **accession_args(case_type=gynecology_case.case_type))
    many = [read(url) for url in urls]
    assert [len(queries) for _, queries in first] == [len(queries) for _, queries in many]
    (dashboard, sql), (rows, _) = many
    assert rows.context["page_obj"].paginator.count == 40
    assert len(rows.context["page_obj"]) == 25
    assert (
        next(i for i in dashboard.context["figures"] if i["key"] == "gynecology_to_screen")["count"]
        == 40
    )
    (aggregate,) = [query for query in sql if "cytology_primary_queue" in query]
    assert "COUNT(" in aggregate and "MIN(" in aggregate


def test_confirmation_and_direct_query_budgets_stay_constant(
    client,
    ready,
    screener,
    eligible,
    supervisor,
    accessioner,
    accession_args,
    histotechnologist,
    he,
    make_user,
):
    offered = choices(supervisor)
    configure(make_user("full-selection-admin", "admin"), percent=100)
    screen(screener, ready, *offered)
    complete_review(make_user, ready)

    def read(user, urls, expected):
        client.force_login(user)
        for url in urls:
            client.get(url)
        counts = []
        for url in urls:
            with CaptureQueriesContext(connection) as queries:
                response = client.get(url)
            if url == reverse("dashboard"):
                figure = next(
                    item
                    for item in response.context["figures"]
                    if item["key"] == "gynecology_to_confirm"
                )
                assert figure["count"] == expected
                (aggregate,) = [
                    entry["sql"] for entry in queries if "cytology_primary_queue" in entry["sql"]
                ]
                assert "COUNT(" in aggregate and "MIN(" in aggregate
            else:
                assert response.context["page_obj"].paginator.count == expected
            counts.append(len(queries))
        return counts

    confirmation = (reverse("dashboard"), queue("confirmation"))
    direct = (queue("direct"),)
    confirmation_one = read(eligible, confirmation, 1)
    grant(supervisor, screener)
    direct_one = read(screener, direct, 1)
    grant(supervisor, screener, granted=False)
    for _ in range(39):
        case = ready_case(accessioner, accession_args, screener, histotechnologist, he, parts=1)
        screen(screener, case, *offered)
        complete_review(make_user, case)
    assert read(eligible, confirmation, 40) == confirmation_one
    grant(supervisor, screener)
    assert read(screener, direct, 40) == direct_one
