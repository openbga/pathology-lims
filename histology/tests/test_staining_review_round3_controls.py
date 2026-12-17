"""Notice delivery and normal workflow controls for the detached staining review."""

from datetime import date

import pytest
from django.db import transaction

from accounts.roles import ROLES
from core.models import AuditEvent
from histology import forms, microtomy_views, staining_views
from histology.checking import record_checked, record_stained
from histology.microtomy import Cut, cut_again, cut_slides, prepare_from_part
from histology.models import Block, Slide
from histology.services import withdraw_block
from histology.tests import test_staining_review_round2 as archived
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere, hidden
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text, reject
from patients.models import Patient
from patients.services import _record_patient

blocks = archived.blocks
ready = archived.ready
slide = archived.slide
demo_case = archived.demo_case
url = archived.url
pytestmark = pytest.mark.django_db
DEMO_IDENTIFIER = "EXAMPLE-HISTO-51097"


@pytest.fixture
def demonstration_patient(supervisor, female, mrn):
    with transaction.atomic():
        pk = _record_patient(
            actor=supervisor,
            sex=female.pk,
            family_name="Zzbenchfamily",
            given_names="Qqbenchgiven",
            birth_date=date(1984, 2, 17),
            demonstration=True,
            identifiers=[(mrn, "", DEMO_IDENTIFIER)],
            confirm_duplicates=False,
            confirmation="",
            reason="Review example.",
        )
    return Patient.objects.get(pk=pk)


@pytest.mark.parametrize(
    "action",
    [
        "stained",
        "checked",
        "scan",
        "reject",
        "cut-again",
        "ready-again",
        "cut",
        "prepare",
        "already-rejected",
        "not-awaiting",
        "not-ready-for-send-back",
        "ready-already-resolved",
        "ready-incomplete",
        "case-already-cut",
        "block-withdrawn",
        "cut-case",
        "send-back",
        "ready-incomplete-request",
        "ready-no-send-back",
        "already-replaced",
        "reject-no",
    ],
)
def test_all_session_notices_identify_source_demo_and_exclude_patient_details(
    client,
    histotechnologist,
    supervisor,
    pathologist,
    case,
    slide,
    demo_case,
    he,
    patient,
    demonstration_patient,
    monkeypatch,
    action,
):
    original = client.get
    delivered = []
    ordinary = url("staining-case", case.pk)

    def get(address, *args, **kwargs):
        response = original(address, *args, **kwargs)
        if address == ordinary:
            assert not response.context["case"].is_demonstration
            delivered.extend(str(m) for m in response.context["messages"])
        return response

    monkeypatch.setattr(client, "get", get)
    extra = {
        "cut-case",
        "send-back",
        "ready-incomplete-request",
        "ready-no-send-back",
        "already-replaced",
        "reject-no",
    }
    if action not in extra:
        archived.test_demo_bench_notice_remains_identifiable_when_delivered_to_an_ordinary_case(
            client, histotechnologist, pathologist, case, slide, demo_case, he, action
        )
    else:
        client.force_login(supervisor)
        bench = {"actor": supervisor, "case_id": demo_case.pk}
        sources = list(Block.objects.filter(part__case=demo_case).order_by("number"))
        if action == "cut-case":
            address = url(action, demo_case.pk)
            response = client.post(address, rendered_inputs(client.get(address).content.decode()))
        elif action in ("ready-incomplete-request", "ready-no-send-back"):
            response = client.post(
                url("ready-again", demo_case.pk),
                {} if action == "ready-incomplete-request" else {"send_back": 1},
            )
        else:
            slides = cut_slides(
                **bench, cuts=[Cut(b.pk, 1, 1) for b in sources], kind="initial", stain=he.pk
            )
            if action == "send-back":
                ids = [s.pk for s in slides]
                record_stained(**bench, slides=ids)
                record_checked(**bench, slides=ids)
                address = url(action, demo_case.pk)
                response = client.post(
                    address,
                    {**hidden(client.get(address).context["form"]), "reason": "Inspect example."},
                )
            elif action == "already-replaced":
                reject(supervisor, demo_case, slides[0], replace=True)
                cut_again(**bench, slide_id=slides[0].pk, first=2, stain=he.pk)
                response = client.get(url("cut-again", demo_case.pk, slides[0].pk))
            else:
                address = url("reject", demo_case.pk, slides[0].pk)
                response = client.post(
                    address,
                    {
                        **hidden(client.get(address).context["form"]),
                        "reason": "Example.",
                        "to_cut_again": "no",
                    },
                )
        assert response.status_code == 302
        client.get(ordinary)
    assert delivered, action
    for notice in delivered:
        assert f"{demo_case.number} (demonstration)" in notice
        for person in (demonstration_patient, patient):
            for value in [
                person.family_name,
                person.given_names,
                person.number,
                person.birth_date.isoformat(),
                DEMO_IDENTIFIER,
            ]:
                assert value.casefold() not in notice.casefold()


@pytest.mark.parametrize("who", [*ROLES, "portal", "inactive", "anonymous", "roleless"])
def test_microtomy_route_policy_matches_the_case_and_cutting_roles(
    client, who, make_user, clinic, case, blocks, parts, he
):
    if who != "anonymous":
        if who == "portal":
            user = make_user("scope-portal", client=clinic)
        elif who == "roleless":
            user = make_user("scope-roleless")
        else:
            user = make_user("scope-" + who, "supervisor" if who == "inactive" else who)
        client.force_login(user)
        if who == "inactive":
            user.is_active = False
            user.save(update_fields=["is_active"])
    accesses = [
        ("microtomy", [], ROLES),
        ("slides", [case.pk], ROLES),
        ("cut-case", [case.pk], ("supervisor", "admin", "histotechnologist")),
        ("cut", [case.pk, blocks[0].pk], ("supervisor", "admin", "histotechnologist")),
        ("prepare", [case.pk, parts[0].pk], ("supervisor", "admin", "histotechnologist")),
    ]
    before = AuditEvent.objects.count()
    for route, args, permitted in accesses:
        for method in [client.get, client.post]:
            response = method(url(route, *args))
            if who in {"inactive", "anonymous"}:
                assert response.status_code == 302 and "login" in response["Location"]
            elif who in permitted:
                assert response.status_code == 200, (who, route)
            else:
                assert response.status_code == 403, (who, route)
    assert AuditEvent.objects.count() == before


def test_bench_forms_keep_another_cases_material_out_of_the_selected_case(
    client, case, demo_case, blocks, slide, supervisor, he
):
    client.force_login(supervisor)
    foreign_block = Block.objects.filter(part__case=demo_case).order_by("pk").first()
    foreign_slide = cut(supervisor, demo_case, foreign_block, 1, he)
    before = (Slide.objects.count(), AuditEvent.objects.count())
    for route, target in (
        ("cut", foreign_block),
        ("prepare", foreign_block.part),
        ("reject", foreign_slide),
        ("cut-again", foreign_slide),
    ):
        address = url(route, case.pk, target.pk)
        assert client.get(address).status_code == 404
        assert client.post(address).status_code == 404
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    # A block row belonging to the other case cannot be counted against this one.
    assert data["cut-0-block"] == str(blocks[1].pk)
    data["cut-0-block"] = str(foreign_block.pk)
    refused = client.post(address, data)
    assert refused.status_code == 200 and "not in this case" in main_text(refused)
    for step in ("stained", "checked"):
        refused = client.post(url(step, case.pk), {f"{step}-slides": [slide.pk, foreign_slide.pk]})
        assert refused.status_code == 200 and "not in this case" in main_text(refused)
    assert (Slide.objects.count(), AuditEvent.objects.count()) == before


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again"])
@pytest.mark.parametrize("reason", ["valid", "field-error"])
@pytest.mark.django_db(transaction=True)
def test_single_target_redraw_shows_new_stain_and_number_and_corrected_form_saves(
    client, histotechnologist, supervisor, case, blocks, parts, slide, he, route, reason
):
    from catalog.services import update_stain

    client.force_login(histotechnologist)
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = {"cut": blocks[0], "prepare": parts[0], "cut-again": slide}[route]
    address = url(route, case.pk, target.pk)
    data = rendered_inputs(client.get(address).content.decode())
    old_first = int(data["first"])
    if reason == "field-error":
        if route == "cut-again":
            data["first"] = ""
        else:
            data["count"] = ""

    def colleague():
        update_stain(
            actor=supervisor,
            stain_id=he.pk,
            expected_revision=he.revision,
            name="Review renamed stain",
            reason="Updated example.",
        )
        if route == "prepare":
            prepare_from_part(
                actor=supervisor,
                case_id=case.pk,
                part_id=parts[0].pk,
                first=old_first,
                count=1,
                kind="touch",
                stain=he.pk,
            )
        else:
            cut(supervisor, case, blocks[0], old_first, he)

    commit_elsewhere(colleague)
    page = client.post(address, data)
    assert page.status_code == 200
    fresh = rendered_inputs(page.content.decode())
    assert fresh["first"] == str(old_first + 1) and fresh["stain"] == f"{he.pk}.2"
    assert "Review renamed stain" in main_text(page)
    if route != "cut-again":
        fresh["count"] = "2"
    response = client.post(address, fresh)
    assert response.status_code == 302
    expected = 1 if route == "cut-again" else 2
    assert (
        Slide.objects.filter(
            part__case=case,
            number__gte=old_first + 1,
            stain_revision__sequence=2,
            cut_by=histotechnologist,
        ).count()
        == expected
    )


@pytest.mark.parametrize("route", ["reject", "cut-again", "cut"])
@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.django_db(transaction=True)
def test_retired_slide_and_block_forms_do_not_duplicate_colleagues_work(
    client, case, slide, blocks, he, histotechnologist, supervisor, monkeypatch, route, valid
):
    client.force_login(histotechnologist)
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = blocks[1] if route == "cut" else slide
    address = url(route, case.pk, target.pk)
    data = rendered_inputs(client.get(address).content.decode())
    if route == "reject":
        data.update(reason="Example.", to_cut_again="yes")

        def finish():
            reject(supervisor, case, slide)

        service, module, form_type, field, label = (
            "reject_slide",
            staining_views,
            forms.RejectForm,
            "reason",
            "Reject slide",
        )
    elif route == "cut-again":

        def finish():
            cut_again(actor=supervisor, case_id=case.pk, slide_id=slide.pk, first=2, stain=he.pk)

        service, module, form_type, field, label = (
            "cut_again",
            staining_views,
            forms.RecutForm,
            "stain",
            "Record the slide",
        )
    else:

        def finish():
            withdraw_block(
                actor=supervisor,
                case_id=case.pk,
                block_id=target.pk,
                expected_revision=target.revision,
                reason="Synthetic example.",
            )

        service, module, form_type, field, label = (
            "cut_slides",
            microtomy_views,
            forms.CutForm,
            "count",
            "Record slides",
        )
    # Invalid Reject reads a consistent snapshot as the POST starts. For the other operations
    # exercise the service-refusal and field-error redraws after the initial POST reading.
    if route == "reject" and not valid:
        commit_elsewhere(finish)
    else:
        owner = module if valid else form_type
        func = service if valid else "is_valid"
        original = getattr(owner, func)
        committed = False

        def just_before(*args, **kwargs):
            nonlocal committed
            if not committed:
                committed = True
                commit_elsewhere(finish)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, func, just_before)
    first = client.post(address, data if valid else {**data, field: ""})
    assert first.status_code == 200
    assert not button(first, label)
    events = AuditEvent.objects.count()
    slides = Slide.objects.count()
    if route == "cut-again":
        assert "A1-2" in main_text(first) and "A1-3" not in main_text(first)
    for _ in range(2):
        response = client.post(address, data, follow=True)
        assert response.status_code == 200
        assert AuditEvent.objects.count() == events and Slide.objects.count() == slides
