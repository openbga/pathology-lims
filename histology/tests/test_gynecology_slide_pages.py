"""Staff slide entry follows the marked case, one part and the reviewed preparation."""

import pytest
from django.urls import reverse

from cases.status import ACCESSIONED, status_of
from cases.tests.issued import cancel_case
from catalog.selectors import current_revision
from catalog.services import create_stain, update_stain
from core.models import AccessKind, AccessRecord, AuditEvent
from cytology.gynecology import record_history
from cytology.tests.conftest import screener as screener
from cytology.tests.test_gynecology_history import form
from cytology.tests.test_gynecology_history import gynecology_case as gynecology_case
from histology.checking import record_checked, record_stained
from histology.models import Block, Grossing, Slide
from histology.status import IN_HISTOLOGY
from histology.tests.test_gynecology_slides import recorded_parts as recorded_parts
from histology.tests.test_gynecology_slides import reject
from histology.tests.test_staining_review import hidden
from histology.tests.test_staining_review_round3_redraw import main_text
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from stations.models import Scan

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"histology:{name}", args=args)


def entry(part):
    return url("gynecology-slide", part.case_id, part.pk)


def payload(client, part, stain):
    return hidden(client.get(entry(part)).context["form"]) | {
        "stain_revision_id": current_revision(stain).pk
    }


def reads(case, user):
    return AccessRecord.objects.filter(
        account=user,
        kind=AccessKind.RECORD,
        object_type="cases.case",
        object_id=str(case.pk),
        patient_at_read_id=case.patient_id,
    )


def test_overview_routes_and_part_permissions(
    client,
    histotechnologist,
    screener,
    gynecology_case,
    make_user,
    other_clinic,
    case,
    he,
    supervisor,
):
    target = gynecology_case
    part = target.parts.first()
    overview = url("slides", target.pk)
    client.force_login(screener)
    assert status_of(screener, target) == ACCESSIONED
    opened = client.get(overview)
    assert "no-store" in opened["Cache-Control"]
    assert reads(target, screener).count() == 1
    assert b"Gynecologic cytology" in opened.content
    assert b"No slides recorded." in opened.content and b"Record slide" in opened.content
    assert b"#gynecologic-history-heading" in opened.content
    route = entry(part)
    unavailable = client.get(route)
    assert unavailable.status_code == 200 and "form" not in unavailable.context
    assert b"gynecologic history first" in unavailable.content
    assert client.post(route, {}).status_code == 409
    assert client.head(route).status_code == 200 and reads(target, screener).count() == 3
    assert client.get(url("gynecology-slide", case.pk, case.parts.first().pk)).status_code == 404
    assert client.get(url("gynecology-slide", target.pk, case.parts.first().pk)).status_code == 404

    for user in (histotechnologist, make_user("other-client", client=other_clinic)):
        client.force_login(user)
        before = reads(target, user).count()
        assert client.get(route).status_code == 403
        assert client.post(route, {"kind": "cytospin"}).status_code == 403
        assert reads(target, user).count() == before

    client.force_login(supervisor)
    normal = client.get(url("slides", case.pk))
    assert b"Grossing page" in normal.content and b"Make preparations" in normal.content
    assert b"Scan preparations" in normal.content
    marked = client.get(overview)
    for hidden_action in (
        b"Grossing page",
        b"Make preparations",
        b"Scan preparations",
        b"Cut first slides",
        b"Every block has slides",
        b"No blocks awaiting first slides",
    ):
        assert hidden_action.decode() not in main_text(marked)
    for route in (
        url("case", target.pk),
        url("gross", target.pk, part.pk),
        url("blocks", target.pk, part.pk),
        url("correct", target.pk, part.pk),
        url("photographs", target.pk, part.pk),
        url("withdraw", target.pk, 1),
        url("cut", target.pk, 1),
        url("cut-case", target.pk),
        url("prepare", target.pk, part.pk),
        reverse("stations:check", args=[target.pk, "grossing", "part", part.pk]),
        reverse("stations:check", args=[target.pk, "microtomy", "part", part.pk]),
    ):
        assert client.get(route).status_code == 404
        assert client.post(route, {}).status_code in (404, 405)
    assert not Scan.objects.exists() and not Slide.objects.exists()


def test_one_slide_from_each_part_with_current_stain_and_audited_reads(
    client, recorded_parts, he, screener, make_user, supervisor, pas
):
    a, b = recorded_parts
    case = a.case
    client.force_login(screener)
    page = client.get(entry(a))
    assert reads(case, screener).count() == 1
    assert "no-store" in page["Cache-Control"]
    for value in (b"Conventional", b"Source one", b"A-1", b"Stain revision"):
        assert value in page.content
    for value in (b"Example history", case.patient.number.encode(), b"Preparation type"):
        assert value not in page.content
    assert page.context["form"].fields.keys() == {"evidence", "stain_revision_id"}
    data = hidden(page.context["form"]) | {"stain_revision_id": current_revision(he).pk}
    for invalid in ("", 0):
        retry = client.post(entry(a), data | {"stain_revision_id": invalid})
        assert retry.status_code == 200 and retry.context["form"].has_error("stain_revision_id")
    for change in ({"kind": "cytospin"}, {"stain_revision_id": [1, 2]}, {"evidence": "x"}):
        retry = client.post(entry(a), data | change)
        assert retry.status_code == 409 and "form" not in retry.context
    assert client.post(entry(b), data).status_code == 409
    assert not Slide.objects.exists()
    assert reads(case, screener).count() == 7

    old = data
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        name="Updated example stain",
        reason="Catalog wording corrected.",
    )
    retry = client.post(entry(a), old)
    assert retry.status_code == 409 and b"stain catalog changed" in retry.content
    assert not Slide.objects.exists()

    fresh = payload(client, a, he)
    count = reads(case, screener).count()
    saved = client.post(entry(a), fresh)
    assert saved.status_code == 302 and saved.url == url("slides", case.pk)
    assert reads(case, screener).count() == count
    assert status_of(screener, case) == IN_HISTOLOGY
    slide = Slide.objects.get()
    assert (slide.part_id, slide.block_id, slide.number, slide.kind) == (a.pk, None, 1, "smear")
    event = AuditEvent.objects.get(action="slide.cut")
    assert event.actor == screener and event.object_id == str(slide.pk)
    assert event.after["stain_revision"] == current_revision(he).pk
    assert event.after["part"] == a.pk and "patient_id" not in event.after
    assert client.post(entry(a), fresh).status_code == 409
    assert Slide.objects.count() == 1
    assert client.get(entry(a)).context["next_slide"] == "A-2"

    admin = make_user("slide-admin", "admin")
    client.force_login(admin)
    page = client.get(entry(b))
    assert page.context["preparation"] == "Liquid-based"
    assert client.post(entry(b), payload(client, b, pas)).status_code == 302
    slide = Slide.objects.get(part=b)
    assert (slide.number, slide.kind, slide.cut_by) == (1, "liquid_based", admin)
    assert not Block.objects.exists() and not Grossing.objects.exists()


def test_holds_review_label_check_reject_and_replace(
    client, recorded_parts, screener, histotechnologist, accessioner, he, reason
):
    a, b = recorded_parts
    case = a.case
    client.force_login(screener)
    before = payload(client, a, he)
    issue = raised(accessioner, case, reason, a)
    assert client.post(entry(a), before).status_code == 409
    assert b"Requisition hold" in client.get(entry(a)).content
    assert client.post(entry(a), payload(client, a, he)).status_code == 302
    first = Slide.objects.get()
    assert status_of(screener, case) == IN_HISTOLOGY

    client.force_login(histotechnologist)
    bench = client.get(url("staining-case", case.pk))
    labels = reverse("labels:print", args=[case.pk, "slide"])
    assert labels.encode() in client.get(url("slides", case.pk)).content
    assert b"A-1" in client.get(labels).content
    for station, kind, item in (("staining", "slide", first.pk), ("assembly", "case", case.pk)):
        address = reverse("stations:check", args=[case.pk, station, kind, item])
        assert address.encode() in bench.content
        assert client.get(address).status_code == 200
    assert url("slides", case.pk).encode() in bench.content and not bench.context["complete"]
    record_stained(actor=histotechnologist, case_id=case.pk, slides=[first.pk])
    record_checked(actor=histotechnologist, case_id=case.pk, slides=[first.pk])
    assert status_of(screener, case) == IN_HISTOLOGY

    first.refresh_from_db()
    reject(histotechnologist, first)
    assert status_of(screener, case) == ACCESSIONED
    replacement = url("cut-again", case.pk, first.pk)
    assert replacement.encode() in client.get(url("slides", case.pk)).content
    recut = client.get(replacement)
    stain = dict(recut.context["form"].fields["stain"].choices)
    selected = next(value for value in stain if value)
    posted = hidden(recut.context["form"]) | {"stain": selected}
    assert client.post(replacement, posted).status_code == 302
    next_slide = first.replacement
    assert next_slide.number == 2 and next_slide.kind == first.kind
    assert status_of(screener, case) == IN_HISTOLOGY

    client.force_login(accessioner)
    decision = client.get(reverse("requisitions:decide", args=[case.pk, issue.pk]))
    assert url("slides", case.pk).encode() in decision.content
    assert "Grossing and blocks" not in main_text(decision)
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert status_of(screener, case) == ACCESSIONED

    client.force_login(screener)
    refused = client.get(entry(a))
    assert b"A rejected part takes no new work." in refused.content
    assert "form" not in refused.context and client.post(entry(a), before).status_code == 409
    outstanding = payload(client, b, he)
    cancel_case(actor=accessioner, case_id=case.pk, reason="Synthetic case cancelled.")
    closed = client.get(entry(b))
    assert closed.status_code == 200 and b"This case is closed." in closed.content
    assert "form" not in closed.context and client.post(entry(b), outstanding).status_code == 409
    assert Slide.objects.count() == 2


def test_history_change_while_form_open_and_no_offered_stain(
    client, recorded_parts, screener, supervisor, accessioner
):
    a, b = recorded_parts
    case = a.case
    client.force_login(screener)
    first = client.get(entry(a))
    assert b"The stain catalog offers no stain." in first.content and "form" not in first.context
    he = create_stain(actor=supervisor, code="LOCAL", name="Example stain", kind="routine")
    revision = current_revision(he)
    old = payload(client, a, he)
    reading = form(accessioner, case)
    reading["preparations"][a.pk] = reading["preparations"][b.pk]
    record_history(**reading, reason="Original entry corrected.")
    retry = client.post(entry(a), old)
    assert retry.status_code == 409 and b"changed" in retry.content
    assert retry.context["preparation"] == "Liquid-based"
    assert client.post(entry(a), payload(client, a, he)).status_code == 302
    slide = Slide.objects.get()
    assert slide.kind == "liquid_based" and slide.stain_revision == revision
