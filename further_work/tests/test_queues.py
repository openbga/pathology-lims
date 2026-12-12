"""Further work in list links, worklist groups and report handoffs."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import SIGN_OUT_CAPABILITY
from cases.days import laboratory_date
from cases.status import status_of
from cases.tests.issued import correct_case, move_case
from cases.tests.test_corrections import details_of
from catalog.models import Priority
from catalog.selectors import current_revision
from catalog.services import create_stain
from core.models import AccessRecord, Lab
from further_work import services
from further_work.models import EventKind, Kind, order_number
from further_work.status import FURTHER_WORK
from histology.checking import handoffs, histology_work, send_back
from histology.microtomy import Cut, cut_slides
from histology.models import Block, SlideKind
from histology.services import gross_part
from histology.status import READY_FOR_REVIEW
from histology.tests.helpers import accession_case
from patients.services import create_patient
from reports.models import ReportFile, ReportVersion
from reports.services import preview_addendum, sign_addendum
from reports.stage import SIGNED_OUT
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import PASSWORD, grant_sign_out, sign, signed_in
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised
from signout.diagnosis import save_diagnosis
from signout.models import Diagnosis
from signout.selectors import unassigned_cases, worklist_cases
from signout.services import assign_case

from .test_domain import action, placement

pytestmark = pytest.mark.django_db

WAITING = "my_waiting_for_further_work"
BENCH = "further_work_to_cut_and_stain"


def queue(client, name=None, *, url=None, **query):
    response = client.get(url or reverse(f"further_work:{name}"), query)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    return response


def rows(response):
    return list(response.context["page_obj"])


def dashboard(client, key, role=None):
    response = client.get(reverse("dashboard"), {"role": role} if role else {})
    assert response.status_code == 200 and not response.context["failed"]
    return next(figure for figure in response.context["figures"] if figure["key"] == key)


def order(client_row, order):
    return client_row["url"] == reverse("further_work:detail", args=[order.case_id, order.pk])


def request_unstained(case, slide, actor, **values):
    return services.place(
        **placement(case, slide, actor, kind=Kind.UNSTAINED, revision_id=None, **values)
    )


@pytest.fixture
def make_ready(
    accessioner,  # noqa: F405
    accession_args,  # noqa: F405
    assistant,  # noqa: F405
    histotechnologist,  # noqa: F405
    signer,  # noqa: F405
    supervisor,  # noqa: F405
    lab,  # noqa: F405
):
    def ready(**args):
        case = accession_case(actor=accessioner, **accession_args(**args))
        part = case.parts.order_by("sequence").first()
        for candidate in case.parts.order_by("sequence"):
            gross_part(
                actor=assistant,
                case_id=case.pk,
                part_id=candidate.pk,
                description="Synthetic sample prepared.",
                submission="entire" if part.pk == candidate.pk else "none",
                tissue_kept=False,
                blocks=["Synthetic block"] if part.pk == candidate.pk else [],
            )
        block = Block.objects.get(part=part)
        (slide,) = cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(block.pk, 1, 1)],
            kind=SlideKind.UNSTAINED,
        )
        assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
        assert status_of(signer, case) == READY_FOR_REVIEW
        return case, slide

    return ready


def test_unsigned_orders_follow_assignment_and_current_priority(
    client, slide_case, make_ready, signer, pathologist_two, supervisor, histotechnologist
):
    case, slide = slide_case
    oldest = services.place(**placement(case, slide, signer))
    newer = request_unstained(case, slide, signer)
    other, other_slide = make_ready()
    other_order = request_unstained(other, other_slide, signer)
    urgent = Priority.objects.create(code="EXP", name="Expedited", position=1)
    correct_case(
        actor=supervisor,
        case_id=other.pk,
        reason="Adjust work priority.",
        **details_of(other, priority=urgent.pk),
    )

    client.force_login(signer)
    waiting = queue(client, "waiting")
    assert [row["url"] for row in rows(waiting)] == [
        reverse("further_work:detail", args=[other.pk, other_order.pk]),
        reverse("further_work:detail", args=[case.pk, oldest.pk]),
    ]
    body = waiting.content.decode()
    case_url = reverse("signout:case", args=[case.pk])
    oldest_url = reverse("further_work:detail", args=[case.pk, oldest.pk])
    newer_url = reverse("further_work:detail", args=[case.pk, newer.pk])
    assert f'href="{case_url}">{case.number}</a>' in body
    assert f'href="{oldest_url}">{order_number(case.number, oldest.sequence)}</a>' in body
    assert f'href="{newer_url}"' not in body
    mine = dashboard(client, WAITING)
    assert (mine["count"], mine["ahead"], mine["oldest_at"]) == (2, 1, oldest.ordered_at)
    assert len(rows(queue(client, url=mine["url"]))) == 2
    assert order(rows(queue(client, url=mine["ahead_url"]))[0], other_order)
    assert order(rows(queue(client, "waiting", priority=urgent.pk))[0], other_order)
    assert len(rows(queue(client, "waiting", priority=other.priority_id, ahead="yes"))) == 0
    assert len(rows(queue(client, "waiting", ordered_before="bad-date"))) == 0
    for name in ("ready", "histology"):
        assert not worklist_cases(signer, signer.pk, group=name).exists()
    assert set(worklist_cases(signer, signer.pk, group=FURTHER_WORK)) == {case, other}

    stale_work = histology_work(case.pk)
    old_assignment = oldest.assignment_id
    assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist_two.pk,
        seen=old_assignment,
        reason="Move this case to another pathologist.",
    )
    assert order(rows(queue(client, "waiting"))[0], other_order)
    client.force_login(pathologist_two)
    assert order(rows(queue(client, "waiting"))[0], oldest)
    assert oldest.ordered_by_id == signer.pk
    draft = Diagnosis.objects.get(case=case)
    changed = save_diagnosis(
        actor=pathologist_two,
        case_id=case.pk,
        parts=[slide.part_id],
        diagnosis_id=draft.pk,
        expected_revision=draft.revision,
        text="Revised synthetic diagnosis.",
    )
    assert changed.revision == draft.revision + 1
    with pytest.raises(ValidationError):
        save_diagnosis(
            actor=pathologist_two,
            case_id=case.pk,
            parts=[slide.part_id],
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
            text="An older draft.",
        )
    services.cancel(**action(pathologist_two, oldest, "cancel"), reason="Work no longer needed.")
    assert order(rows(queue(client, "waiting"))[0], newer)
    services.produce(**action(histotechnologist, newer, "produce"))
    assert not rows(queue(client, "waiting"))
    assert status_of(pathologist_two, case) == READY_FOR_REVIEW
    assert histology_work(case.pk) > stale_work
    with pytest.raises(ValidationError):
        send_back(
            actor=pathologist_two,
            case_id=case.pk,
            reason="Use an older review.",
            seen_handoffs=handoffs(case.pk),
            seen_work=stale_work,
        )


def test_bench_group_links_and_dates_include_held_orders(
    client, slide_case, signer, supervisor, histotechnologist, accessioner, reason, settings
):
    settings.TIME_ZONE = "Pacific/Honolulu"
    case, slide = slide_case
    example = services.place(**placement(case, slide, signer))
    unstained = request_unstained(case, slide, signer)
    stains = {}
    for kind in (Kind.SPECIAL, Kind.IHC, Kind.ISH):
        entry = create_stain(actor=supervisor, code=kind.upper(), name=kind.label, kind=kind)
        stains[kind] = services.place(
            **placement(case, slide, signer, kind=kind, revision_id=current_revision(entry).pk)
        )
    raised(accessioner, case, reason, slide.part)
    client.force_login(histotechnologist)
    figure = dashboard(client, BENCH)
    assert figure["count"] == 5
    table = figure["rows"]
    assert [(row["label"], row["count"], row["oldest"]) for row in table] == [
        ("Levels and recuts", 2, example.ordered_at),
        ("Special stains", 1, stains[Kind.SPECIAL].ordered_at),
        ("Immunohistochemistry", 1, stains[Kind.IHC].ordered_at),
        ("In situ hybridization", 1, stains[Kind.ISH].ordered_at),
    ]
    for row in table:
        assert len(rows(queue(client, url=row["url"]))) == row["count"]
        assert len(rows(queue(client, url=row["ahead_url"]))) == row["ahead"] == 0
    assert [row["number"] for row in rows(queue(client, "queue"))] == [
        order_number(case.number, item.sequence) for item in (example, unstained, *stains.values())
    ]
    assert not rows(queue(client, "queue", kind="unknown"))
    with timezone.override("Pacific/Kiritimati"):
        today = laboratory_date(example.ordered_at)
        tomorrow = today + timedelta(days=1)
        assert timezone.localdate(example.ordered_at) == tomorrow
        assert not rows(queue(client, "queue", ordered_before=today.isoformat()))
        assert len(rows(queue(client, "queue", ordered_before=tomorrow.isoformat()))) == 5

    client.force_login(signer)
    assert not rows(queue(client, "waiting", ordered_before=today.isoformat()))
    assert order(rows(queue(client, "waiting", ordered_before=tomorrow.isoformat()))[0], example)


def test_signed_work_is_personal_until_complete_and_shared_when_awaiting_addendum(
    client, slide_case, signer, synthetic_pdf, histotechnologist, pathologist_two, pathologist
):
    case, slide = slide_case
    sign(signer, case)
    target_id = ReportVersion.objects.get().pk
    original_pdf = ReportFile.objects.with_pdf().get(version_id=target_id).pdf
    colleague = grant_sign_out(pathologist_two)
    initial = request_unstained(case, slide, signer, target_id=target_id)
    pending = request_unstained(case, slide, signer, target_id=target_id)
    their_order = request_unstained(case, slide, colleague, target_id=target_id)
    client.force_login(signer)
    personal = dashboard(client, WAITING)
    assert (personal["count"], personal["oldest_at"]) == (1, initial.ordered_at)
    assert order(rows(queue(client, "waiting"))[0], initial)
    assert not worklist_cases(signer, signer.pk).exists()
    assert status_of(signer, case) == SIGNED_OUT
    client.force_login(histotechnologist)
    assert len(rows(queue(client, "queue"))) == 3
    services.produce(**action(histotechnologist, initial, "produce"))
    completion = initial.events.get(kind=EventKind.COMPLETED)
    assert len(rows(queue(client, "queue"))) == 2
    for reader in (signer, colleague):
        client.force_login(reader)
        assert order(rows(queue(client, "awaiting"))[0], initial)
    assert order(rows(queue(client, "waiting"))[0], their_order)
    proposed = {
        "actor": colleague,
        "case_id": case.pk,
        "target_id": target_id,
        "text": "Synthetic follow-up issued.",
        "results": "Synthetic further-work results.",
        "completion_id": completion.pk,
    }
    seen = preview_addendum(**proposed).seen
    with signed_in(colleague):
        sign_addendum(**proposed, password=PASSWORD, seen=seen)
    assert not rows(queue(client, "awaiting"))
    assert ReportFile.objects.with_pdf().get(version_id=target_id).pdf == original_pdf
    client.force_login(pathologist)
    assert not rows(queue(client, "waiting"))
    assert client.get(reverse("further_work:awaiting")).status_code == 403
    client.force_login(signer)
    assert order(rows(queue(client, "waiting"))[0], pending)
    signer.user_permissions.remove(Permission.objects.get(codename=SIGN_OUT_CAPABILITY))
    assert not rows(queue(client, "waiting"))
    assert client.get(reverse("further_work:awaiting")).status_code == 403


def test_queues_refuse_disallowed_accounts_and_keep_moved_patient_out_of_rows(
    client, slide_case, signer, pathologist_two, supervisor, histotechnologist, make_user, clinic
):
    case, slide = slide_case
    original_patient_number = case.patient.number
    pending = request_unstained(case, slide, signer)
    new_patient = create_patient(
        actor=supervisor,
        sex=case.sex_at_collection,
        family_name="ImaginaryQueueMove",
        given_names="Synthetic",
    )
    move_case(actor=supervisor, case_id=case.pk, to_patient=new_patient.pk, reason="Correct match.")
    assert type(pending).objects.values_list("patient_id", flat=True).get() == case.patient_id
    assert case.patient_id != new_patient.pk
    for reader, name in ((signer, "waiting"), (histotechnologist, "queue")):
        client.force_login(reader)
        listing = queue(client, name)
        assert order(rows(listing)[0], pending)
        body = listing.content.decode()
        for private in (new_patient.number, original_patient_number, "ImaginaryQueueMove"):
            assert private not in body
        detail = client.get(rows(listing)[0]["url"])
        assert detail.status_code == 200
        assert AccessRecord.objects.filter(
            account=reader, patient_at_read_id=new_patient.pk, object_id=str(case.pk)
        ).exists()
    signer.groups.clear()
    assert unassigned_cases(supervisor, FURTHER_WORK).filter(pk=case.pk).exists()
    client.force_login(signer)
    assert client.get(reverse("further_work:waiting")).status_code == 403
    client.force_login(pathologist_two)
    assert client.get(reverse("further_work:queue")).status_code == 403
    client.force_login(make_user("client-queue", client=clinic))
    for name in ("queue", "waiting", "awaiting"):
        assert client.get(reverse(f"further_work:{name}")).status_code == 403


def test_dashboard_and_list_query_counts_are_constant_for_one_and_forty_cases(
    client, make_ready, signer, histotechnologist
):
    def make():
        case, slide = make_ready()
        return request_unstained(case, slide, signer)

    def sample(count):
        totals = {}
        for user, key, name in (
            (signer, WAITING, "waiting"),
            (histotechnologist, BENCH, "queue"),
        ):
            client.force_login(user)
            with CaptureQueriesContext(connection) as dashboard_queries:
                assert dashboard(client, key)["count"] == count
            with CaptureQueriesContext(connection) as queue_queries:
                assert len(rows(queue(client, name, per_page=50))) == count
            totals[key] = (len(dashboard_queries), len(queue_queries))
        return totals

    make()
    sample(1)  # warm permissions and template caches
    one = sample(1)
    for _ in range(39):
        make()
    assert sample(40) == one


def test_supervisor_stage_links_count_cases_once_and_delay_starts_at_receipt(
    client, make_ready, signer, supervisor, histotechnologist
):
    Lab.objects.filter(pk=1).update(case_delay_days=2)
    ago = timezone.now() - timedelta(days=7)
    urgent = Priority.objects.create(code="FAST", name="Expedited delay", position=1)
    delayed, delayed_slide = make_ready(
        received_at=ago, collected_on=laboratory_date(ago), priority=urgent
    )
    first = request_unstained(delayed, delayed_slide, signer)
    second = request_unstained(delayed, delayed_slide, signer)
    fresh, fresh_slide = make_ready()
    request_unstained(fresh, fresh_slide, signer)

    def stage_row():
        stages = dashboard(client, "work_by_stage")
        return next(row for row in stages["rows"] if row["code"] == FURTHER_WORK)

    client.force_login(supervisor)
    further = stage_row()
    assert (further["count"], further["ahead"], further["oldest"]) == (2, 1, ago)
    assert (further["delayed"], further["delayed_ahead"], further["delayed_oldest"]) == (1, 1, ago)
    for url, count in ((further["url"], 2), (further["ahead_url"], 1), (further["delayed_url"], 1)):
        result = client.get(url)
        assert result.status_code == 200
        assert result.context["page_obj"].paginator.count == count

    services.produce(**action(histotechnologist, first, "produce"))
    assert stage_row()["count"] == 2
    services.cancel(**action(signer, second, "cancel"), reason="Only one output needed.")
    assert status_of(signer, delayed) == READY_FOR_REVIEW
    assert (stage_row()["count"], stage_row()["delayed"]) == (1, 0)
