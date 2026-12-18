"""The pages that correct, cancel and move a case: who may open them, what they show and what a post
saves. Synthetic data only."""

from datetime import date

import pytest
from django.urls import reverse
from django.utils import timezone

from cases import corrections
from cases.models import Case, CaseCorrection, Part
from cases.services import accession_case
from cases.tests import issued
from core import reveal_confirmation
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from patients.models import Patient
from patients.services import add_identifier, create_patient

LABEL = "Invented Label Rowan"
REASON = "The requisition was read wrongly at receipt."


@pytest.fixture
def case(accessioner, accession_args):
    args = accession_args()
    args["parts"][0]["container_label"] = LABEL
    return Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)


@pytest.fixture
def other(supervisor, female):
    """Another active patient (invented)."""
    facts = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzmovefamily",
        given_names="Qqmovegiven",
        birth_date=date(1981, 7, 4),
    )
    return Patient.objects.get(pk=facts.pk)


def details(case, by=None, **changes):
    """The posted correction of `case` as it was read; with `by`, the evidence a page drawn for
    that person from that reading carries (corrections.issue)."""
    received = timezone.localtime(case.received_at)
    data = {
        "site": case.site_id or "",
        "ordering_clinician": case.ordering_clinician_id or "",
        "submitter_reference": case.submitter_reference,
        "priority": case.priority_id,
        "collected_on": case.collected_on.isoformat(),
        "collected_time": case.collected_time.strftime("%H:%M") if case.collected_time else "",
        "received_at": received.strftime("%Y-%m-%dT%H:%M"),
        "received_shown": received.isoformat(),
        "received_by": case.received_by_id,
        "received_via": case.received_via,
        "clinical_history": case.clinical_history,
        "clinical_diagnosis": case.clinical_diagnosis,
        "requisition_codes": case.requisition_codes,
        "reason": REASON,
        "expected_revision": case.revision,
    }
    if by is not None:
        data["shown"] = corrections.issue(
            actor=by,
            form="case",
            case_id=case.pk,
            revision=case.revision,
            patient=case.patient_id,
            values={
                **{key: getattr(case, column) for column, key in corrections.CASE_COLUMNS.items()},
                **corrections.case_choices(
                    site_id=case.site_id,
                    ordering_clinician_id=case.ordering_clinician_id,
                    priority_id=case.priority_id,
                    received_by_id=case.received_by_id,
                ),
            },
        )
    data.update(changes)
    return data


def part_details(part, by=None, **changes):
    """The posted correction of `part` as it was read; with `by`, the evidence a page drawn for
    that person from that reading (and its case's as it is now) carries."""
    data = {
        "site_text": part.site_text,
        "laterality": part.laterality,
        "procedure": part.procedure_id,
        "fixative": part.fixative_id,
        "containers": part.containers,
        "pieces": part.pieces or "",
        "removed_at": "",
        "fixed_at": "",
        "reason": REASON,
        "expected_revision": part.revision,
    }
    if by is not None:
        case = Case.objects.values("revision", "patient_id").get(pk=part.case_id)
        data["shown"] = corrections.issue(
            actor=by,
            form="part",
            case_id=part.case_id,
            revision=case["revision"],
            patient=case["patient_id"],
            part_id=part.pk,
            part_revision=part.revision,
            values={
                **{key: getattr(part, column) for column, key in issued.PART_COLUMNS.items()},
                **corrections.part_choices(
                    procedure_id=part.procedure_id, fixative_id=part.fixative_id
                )[0],
            },
            label=part.container_label,
        )
    data.update(changes)
    return data


def refused_everyone_else(client, make_user, clinic, billing, paths):
    """Anonymous: to the sign-in page; billing and a portal account: refused."""
    for path in paths:
        assert client.get(path).status_code == 302
    for user in (billing, make_user("portal", client=clinic)):
        client.force_login(user)
        for path in paths:
            assert client.get(path).status_code in (403, 404), (user, path)
            assert client.post(path, {"reason": REASON}).status_code in (403, 404), (user, path)
    client.logout()


def test_case_page_offers_corrections_by_role(
    client, case, accessioner, supervisor, billing, viewer_accessioner
):
    part = case.parts.get()
    detail = reverse("cases:detail", args=[case.pk])
    links = {
        "correct": reverse("cases:correct", args=[case.pk]).encode(),
        "cancel": reverse("cases:cancel", args=[case.pk]).encode(),
        "part": reverse("cases:correct-part", args=[case.pk, part.pk]).encode(),
        "move": reverse("cases:move", args=[case.pk]).encode(),
    }
    for user, offered in (
        (accessioner, {"correct", "cancel", "part"}),
        (viewer_accessioner, {"correct", "cancel", "part"}),
        (supervisor, {"correct", "cancel", "part", "move"}),
        (billing, set()),
    ):
        client.force_login(user)
        content = client.get(detail).content
        assert {name for name, link in links.items() if link in content} == offered, user
        assert LABEL.encode() not in content


def history_titles(page):
    """The titles of the case page's history items (the page help names them too)."""
    return [event["title"] for event in page.context["history"]]


def test_correct_details(client, case, accessioner, supervisor, billing, make_user, clinic, stat):
    path = reverse("cases:correct", args=[case.pk])
    refused_everyone_else(client, make_user, clinic, billing, [path])
    client.force_login(supervisor)
    assert client.get(path).status_code == 200
    client.force_login(accessioner)
    page = client.get(path)
    assert page.status_code == 200
    assert page.context["form"]["submitter_reference"].value() == case.submitter_reference
    assert page.context["form"]["expected_revision"].value() == case.revision
    assert "Kept with the correction as written" in page.content.decode()
    # A reason is required; what was typed is kept.
    missing = client.post(
        path, details(case, by=accessioner, reason="", submitter_reference="REQ-TYPED-1")
    )
    assert missing.status_code == 200 and b"REQ-TYPED-1" in missing.content
    assert missing.context["form"].errors["reason"]
    saved = client.post(
        path, details(case, by=accessioner, priority=stat.pk, submitter_reference="REQ-2")
    )
    assert saved.status_code == 302 and saved.url == reverse("cases:detail", args=[case.pk])
    case.refresh_from_db()
    assert case.priority_id == stat.pk and case.submitter_reference == "REQ-2"
    assert set(CaseCorrection.objects.get().fields) == {"priority", "submitter_reference"}
    page = client.get(saved.url)
    content = page.content.decode()
    assert f"Case {case.number} corrected." in content
    # One history item: the correction, not its change event too (the page help names the title).
    assert history_titles(page).count("Case details corrected") == 1
    assert "Priority:" in content and "Routine" in content and "STAT" in content
    assert REASON in content


def test_a_stale_correction_keeps_what_was_typed(client, case, accessioner):
    issued.correct_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
        site=None,
        ordering_clinician=None,
        submitter_reference="REQ-MEANWHILE",
        priority=case.priority_id,
        collected_on=case.collected_on,
        collected_time=case.collected_time,
        received_at=case.received_at,
        received_by=case.received_by_id,
        received_via=case.received_via,
        clinical_history="",
        clinical_diagnosis="",
        requisition_codes="",
    )
    client.force_login(accessioner)
    path = reverse("cases:correct", args=[case.pk])
    response = client.post(path, details(case, by=accessioner, submitter_reference="REQ-TYPED-2"))
    assert response.status_code == 200
    assert b"REQ-TYPED-2" in response.content
    assert b"This case changed after you opened this page" in response.content
    assert response.context["form"]["expected_revision"].value() == "2"
    case.refresh_from_db()
    assert case.submitter_reference == "REQ-MEANWHILE"


def test_a_retired_priority_stays_selectable(client, case, accessioner, routine):
    routine.is_active = False
    routine.is_default = False
    routine.save()
    client.force_login(accessioner)
    path = reverse("cases:correct", args=[case.pk])
    assert client.get(path).status_code == 200
    response = client.post(path, details(case, by=accessioner, submitter_reference="REQ-KEPT"))
    assert response.status_code == 302, response.context["form"].errors
    case.refresh_from_db()
    assert case.priority_id == routine.pk and case.submitter_reference == "REQ-KEPT"


def test_cancel_case_and_the_cancelled_page(
    client, case, accessioner, supervisor, billing, make_user, clinic
):
    path = reverse("cases:cancel", args=[case.pk])
    refused_everyone_else(client, make_user, clinic, billing, [path])
    client.force_login(accessioner)
    page = client.get(path)
    assert page.status_code == 200 and b"cannot be undone" in page.content
    assert b"btn-outline-danger" in page.content
    claims = {
        "expected_revision": case.revision,
        "shown": issued.case_evidence(accessioner, case.pk, form="cancel"),
    }
    assert client.post(path, {"reason": "", **claims}).status_code == 200
    saved = client.post(path, {"reason": REASON, **claims}, follow=True)
    assert saved.redirect_chain[-1][0] == reverse("cases:detail", args=[case.pk])
    content = saved.content.decode()
    assert f"Case {case.number} cancelled." in content
    case.refresh_from_db()
    assert case.cancelled_at is not None
    part = case.parts.get()
    for user in (accessioner, supervisor):
        client.force_login(user)
        detail = client.get(reverse("cases:detail", args=[case.pk]))
        assert detail.status_code == 200
        content = detail.content.decode()
        assert "This case was cancelled" in content
        assert history_titles(detail).count("Case cancelled") == 1
        for absent in (
            reverse("cases:correct", args=[case.pk]),
            reverse("cases:cancel", args=[case.pk]),
            reverse("cases:correct-part", args=[case.pk, part.pk]),
            reverse("cases:move", args=[case.pk]),
            reverse("cases:files", args=[case.pk]),
        ):
            assert absent not in content
    # The reveals a viewer already has stay.
    assert reverse("cases:container-label", args=[case.pk, part.pk]) in content
    for route, args in (
        ("cases:correct", [case.pk]),
        ("cases:cancel", [case.pk]),
        ("cases:move", [case.pk]),
        ("cases:correct-part", [case.pk, part.pk]),
        ("cases:files", [case.pk]),
    ):
        assert client.get(reverse(route, args=args)).status_code == 404, route


def test_part_form_for_a_keeper_without_the_permission(
    client, case, accessioner, billing, make_user, clinic
):
    part = case.parts.get()
    path = reverse("cases:correct-part", args=[case.pk, part.pk])
    refused_everyone_else(client, make_user, clinic, billing, [path])
    client.force_login(accessioner)
    page = client.get(path)
    assert page.status_code == 200
    assert "container_label" not in page.context["form"].fields
    assert LABEL.encode() not in page.content and b'name="container_label"' not in page.content
    assert "no-store" in page["Cache-Control"]
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()
    posted = part_details(
        part, by=accessioner, site_text="Skin, right forearm", container_label="Typed label"
    )
    saved = client.post(path, posted)
    assert saved.status_code == 302
    part.refresh_from_db()
    assert part.site_text == "Skin, right forearm" and part.container_label == LABEL
    assert part.revision == 2
    assert CaseCorrection.objects.get(part=part).fields == ["site_text"]
    # A stale form is refused with what was typed kept.
    stale = client.post(
        path, part_details(part, by=accessioner, site_text="Skin, typed", expected_revision=1)
    )
    assert stale.status_code == 200 and b"Skin, typed" in stale.content
    assert b"This part or its case changed after you opened this page" in stale.content
    detail = client.get(reverse("cases:detail", args=[case.pk])).content.decode()
    assert "Part corrected: part A" in detail and "Skin, right forearm" in detail


def test_part_form_for_a_holder_is_a_reveal(client, case, viewer_accessioner):
    part = case.parts.get()
    path = reverse("cases:correct-part", args=[case.pk, part.pk])
    client.force_login(viewer_accessioner)
    page = client.get(path)
    assert page.status_code == 200 and LABEL.encode() in page.content
    assert "no-store" in page["Cache-Control"]
    assert (
        AccessRecord.objects.filter(
            kind=AccessKind.REVEALED, object_type="cases.part", object_id=str(part.pk)
        ).count()
        == 1
    )
    saved = client.post(
        path, part_details(part, by=viewer_accessioner, container_label="Invented Label Corrected")
    )
    assert saved.status_code == 302
    part.refresh_from_db()
    assert part.container_label == "Invented Label Corrected"
    detail = client.get(saved.url).content.decode()
    assert "Container label changed" in detail
    assert "Invented Label Corrected" not in detail and LABEL not in detail
    record = CaseCorrection.objects.get(part=part)
    assert record.fields == ["container_label"]


def test_only_a_displayed_label_remembers_a_recent_confirmation(
    client, case, accessioner, accession_args, viewer_accessioner
):
    empty = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    client.force_login(viewer_accessioner)
    for record in (empty, case):
        page = client.get(reverse("cases:correct-part", args=[record.pk, record.parts.get().pk]))
        assert page.status_code == 200
        assert (LABEL.encode() in page.content) == (record == case)
        assert (reveal_confirmation.SESSION_KEY in client.session) == (record == case)


@pytest.mark.confirmation
def test_part_form_for_a_holder_asks_for_confirmation_first(client, case, viewer_accessioner):
    part = case.parts.get()
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    client.force_login(viewer_accessioner)
    response = client.get(reverse("cases:correct-part", args=[case.pk, part.pk]))
    assert response.status_code == 302 and "/confirm-reveal/" in response.url
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()


def test_move_page_refuses_all_but_the_supervisor(
    client, case, accessioner, viewer_accessioner, billing, make_user, clinic
):
    path = reverse("cases:move", args=[case.pk])
    refused_everyone_else(client, make_user, clinic, billing, [path])
    for user in (accessioner, viewer_accessioner):
        client.force_login(user)
        assert client.get(path).status_code == 403
        assert client.post(path, {"step": "move", "reason": REASON}).status_code == 403


def test_move_to_another_patient(client, case, supervisor, patient, other, mrn):
    add_identifier(
        actor=supervisor, patient_id=other.pk, scheme=mrn.pk, value="SYNTH-MOVE-41", issuer=""
    )
    other.refresh_from_db()
    path = reverse("cases:move", args=[case.pk])
    client.force_login(supervisor)
    page = client.get(path)
    assert page.status_code == 200 and patient.number.encode() in page.content
    assert "no-store" in page["Cache-Control"]
    names = (b"Zzcasefamily", b"Qqcasegiven", b"Zzmovefamily", b"Qqmovegiven", b"1981", b"1970")
    found = client.post(path, {"find": "1", "patient_lookup": "SYNTH-MOVE-41"})
    assert found.status_code == 200 and other.number.encode() in found.content
    assert AccessRecord.objects.filter(kind=AccessKind.FOUND, object_id=str(other.pk)).exists()
    # The case's own patient is not offered.
    own = client.post(path, {"find": "1", "patient_lookup": patient.number})
    assert own.context["find_form"].fields["patient"].choices == []
    chosen = client.post(
        path,
        {
            "step": "choose",
            "patient_lookup": other.number,
            "patient": f"{other.pk}.{other.revision}",
        },
    )
    assert chosen.status_code == 200
    content = chosen.content
    assert patient.number.encode() in content and other.number.encode() in content
    assert reverse("patients:reveal", args=[other.pk, "name"]).encode() in content
    assert reverse("patients:reveal", args=[patient.pk, "birth-date"]).encode() in content
    for answer in (page, found, chosen):
        assert not any(name in answer.content for name in names)
    claims = {"shown": chosen.context["form"]["shown"].value()}
    compared = corrections.read_evidence(
        claims["shown"], form="move", actor=supervisor, case_id=case.pk
    )
    assert compared["to"] == other.pk and compared["patient"] == patient.pk
    # The comparison has its own address, which draws it again from a new reading.
    address = chosen.context["address"]
    assert address == reverse("cases:move", args=[case.pk], query={"shown": claims["shown"]})
    assert f'data-vr-address="{address}"'.replace("&", "&amp;").encode() in chosen.content
    again = client.get(address)
    assert again.status_code == 200 and again.context["chosen"].pk == other.pk
    # Without the check, nothing is saved and the reason is kept.
    unchecked = client.post(path, {"step": "move", "reason": "Typed reason 7", **claims})
    assert unchecked.status_code == 200 and b"Typed reason 7" in unchecked.content
    assert unchecked.context["form"].errors["confirm"]
    case.refresh_from_db()
    assert case.patient_id == patient.pk
    moved = client.post(
        path, {"step": "move", "reason": REASON, "confirm": "on", **claims}, follow=True
    )
    assert moved.redirect_chain[-1][0] == reverse("cases:detail", args=[case.pk])
    content = moved.content.decode()
    assert f"Case {case.number} moved to {other.number}." in content
    assert f"{patient.number}</del>" in content and other.number in content
    assert history_titles(moved).count("Case moved to another patient") == 1
    assert not any(name.decode() in content for name in names[:4])
    case.refresh_from_db()
    assert case.patient_id == other.pk


def test_a_stale_move_is_refused_with_the_reason_kept(client, case, supervisor, patient, other):
    path = reverse("cases:move", args=[case.pk])
    client.force_login(supervisor)
    claims = {
        # The page showed the chosen patient at another revision.
        "shown": issued.move_evidence(
            supervisor, case.pk, to=other.pk, to_revision=other.revision + 1
        )
    }
    response = client.post(
        path, {"step": "move", "reason": "Typed reason 9", "confirm": "on", **claims}
    )
    assert response.status_code == 200 and b"Typed reason 9" in response.content
    assert response.context["form"].non_field_errors()
    redrawn = corrections.read_evidence(
        response.context["form"]["shown"].value(), form="move", actor=supervisor, case_id=case.pk
    )
    assert redrawn["to_revision"] == other.revision
    case.refresh_from_db()
    assert case.patient_id == patient.pk
    assert Part.objects.filter(case=case).count() == 1


def test_move_is_a_page_of_its_own_and_the_other_corrections_open_in_the_dialog():
    """Move holds reveals, so it is no plain editing form (core.form_surfaces, review CC-25)."""
    from core.form_surfaces import FORM_SURFACES

    assert {"cases:correct", "cases:correct-part", "cases:cancel"} <= set(FORM_SURFACES)
    assert "cases:move" not in FORM_SURFACES


@pytest.mark.parametrize("route", ["cases:correct", "cases:cancel", "cases:correct-part"])
def test_a_page_drawn_again_after_a_move_names_the_new_patient_by_number_only(
    client, case, accessioner, supervisor, other, route
):
    """Review CC-01: the retry names the patient the case now belongs to, by number and mark,
    never by name (patients' lookup inventory: cases/views.py)."""
    part = case.parts.get()
    args = [case.pk, part.pk] if route == "cases:correct-part" else [case.pk]
    url = reverse(route, args=args)
    client.force_login(accessioner)
    from cases.tests.test_forms_write_only_what_was_reviewed import hidden

    drawn = hidden(client.get(url))
    issued.move_case(actor=supervisor, case_id=case.pk, to_patient=other.pk, reason=REASON)
    if route == "cases:correct":
        posted = {**details(case, clinical_history="Typed before the move"), **drawn}
    elif route == "cases:correct-part":
        posted = {**part_details(part, containers=3), **drawn}
    else:
        posted = {"reason": REASON, **drawn}
    page = client.post(url, posted)
    assert page.status_code == 200 and page.context["patient_now"]["moved"] is True
    content = page.content.decode()
    assert f'This case was moved to patient <span class="vr-id">{other.number}</span>' in content
    assert "(demonstration)" not in content
    assert not any(name in content for name in ("Zzmovefamily", "Qqmovegiven", "Zzcasefamily"))
    assert not CaseCorrection.objects.filter(case=case).exclude(kind="move").exists()
