"""The staining and checking pages: who may open them, the queue, a case's page and its forms
(stained, checked, scan, reject, cut again, send back, ready again). Synthetic data only."""

import re

import pytest
from django.db import connection
from django.db.models import Max
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import Stain
from core.models import AccessKind, AccessRecord, AuditEvent
from histology.checking import mark_ready_again, record_checked, record_stained, reject_slide
from histology.checking import send_back as send_case_back
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Block, SendBack, Slide
from histology.services import gross_part
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

STAFF = [
    "client_services",
    "histotechnologist",
    "billing",
    "pathologist",
    "pathologists_assistant",
    "supervisor",
    "admin",
]
CUTTERS = ["histotechnologist", "supervisor", "admin"]
NOT_CUTTERS = ["client_services", "billing", "pathologist", "pathologists_assistant"]
SEND_BACKERS = ["pathologist", "pathologists_assistant", "supervisor", "admin"]
NOT_SEND_BACKERS = ["client_services", "billing", "histotechnologist"]
PATIENT_NAMES = ("Zzcasefamily", "Qqcasegiven")


@pytest.fixture
def users(make_user):
    return {
        "client_services": make_user("cs-p", "client_services"),
        "histotechnologist": make_user("histo-p", "histotechnologist"),
        "billing": make_user("bill-p", "billing"),
        "pathologist": make_user("path-p", "pathologist"),
        "pathologists_assistant": make_user("pa-p", "pathologists_assistant"),
        "supervisor": make_user("super-p", "supervisor"),
        "admin": make_user("admin-p", "admin"),
    }


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal-p", client=clinic)


@pytest.fixture
def histo(users):
    return users["histotechnologist"]


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def b_blocks(assistant, case, parts, grossed):
    return gross(assistant, case, parts[1], ["Single"])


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
        actor=actor,
        case_id=case.pk,
        cuts=[Cut(block.pk, first, count)],
        kind=kind,
        stain=stain,
    )


def stain(actor, case, *slides):
    return record_stained(actor=actor, case_id=case.pk, slides=[s.pk for s in slides])


def check(actor, case, *slides):
    return record_checked(actor=actor, case_id=case.pk, slides=[s.pk for s in slides])


def reject(actor, case, slide, to_cut_again=True):
    slide.refresh_from_db()
    return reject_slide(
        actor=actor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="Folded section.",
        to_cut_again=to_cut_again,
    )


@pytest.fixture
def slides(case, blocks, he, histo):
    """A1-1 and A1-2 (initial, HE) and A2-1 (unstained), as cut."""
    return [*cut(histo, case, blocks[0], count=2), *cut(histo, case, blocks[1], kind="unstained")]


@pytest.fixture
def ready(case, blocks, b_blocks, he, histo):
    """A case ready for review: A1-1, A2-1 and B1-1 stained and checked."""
    made = [cut(histo, case, block)[0] for block in (*blocks, *b_blocks)]
    stain(histo, case, *made)
    check(histo, case, *made)
    return made


@pytest.fixture
def other(accessioner, accession_args, assistant, histo, he):
    """Another case with a grossed block and one slide, stained."""
    made = accession_case(actor=accessioner, **accession_args())
    block = gross(assistant, made, made.parts.get(), ["Foreign"])[0]
    slide = cut(histo, made, block)[0]
    stain(histo, made, slide)
    return made, slide


def url(name, *args):
    return reverse(f"histology:{name}", args=args)


def ticked(body, name, pk):
    """Whether the checkbox `name` of value `pk` is rendered checked."""
    found = re.search(rf'<input[^>]*name="{name}"[^>]*value="{pk}"[^>]*>', body)
    assert found, f"no checkbox {name}={pk}"
    return " checked" in found.group(0)


def page(client, case):
    return client.get(url("staining-case", case.pk)).content.decode()


# --- Who may open them --------------------------------------------------------------------------


@pytest.mark.parametrize("role", STAFF)
def test_every_staff_role_reads_the_queue_and_a_cases_page(client, users, case, slides, role):
    client.force_login(users[role])
    queue = client.get(url("staining"))
    assert queue.status_code == 200 and case.number in queue.content.decode()
    further = reverse("further_work:queue")
    assert (f'href="{further}"' in queue.content.decode()) == (role in CUTTERS)
    further_response = client.get(further)
    if role in CUTTERS:
        assert further_response.status_code == 200
        assert not further_response.context["page_obj"].paginator.count
        assert f'href="{further}" aria-current="page"' in further_response.content.decode()
    else:
        assert further_response.status_code == 403
    opened = client.get(url("staining-case", case.pk))
    assert opened.status_code == 200 and case.number in opened.content.decode()


def case_urls(case, slide, block_slide):
    return [
        url("staining-case", case.pk),
        url("stained", case.pk),
        url("checked", case.pk),
        url("scan", case.pk),
        url("reject", case.pk, slide.pk),
        url("cut-again", case.pk, block_slide.pk),
        url("send-back", case.pk),
        url("ready-again", case.pk),
    ]


def test_a_portal_account_is_refused_everything(client, portal, case, slides):
    client.force_login(portal)
    assert client.get(url("staining")).status_code == 403
    for address in case_urls(case, slides[0], slides[1]):
        assert client.get(address).status_code in (403, 405)
        assert client.post(address, {}).status_code == 403
    assert not AuditEvent.objects.filter(action__startswith="slide.stained").exists()
    assert Slide.objects.filter(stained_at__isnull=False).count() == 0


def test_a_roleless_account_is_refused(client, make_user, case, slides):
    client.force_login(make_user("no-roles-p"))
    assert client.get(url("staining")).status_code == 403
    assert client.get(url("staining-case", case.pk)).status_code == 403


def test_an_anonymous_visitor_is_sent_to_sign_in(client, case, slides):
    for address in (url("staining"), *case_urls(case, slides[0], slides[1])):
        # A page that takes POST only answers a GET with 405 before it asks for a sign-in.
        for response in (client.get(address), client.post(address, {})):
            assert response.status_code in (302, 405)
            if response.status_code == 302:
                assert "login" in response["Location"]
        assert client.post(address, {}).status_code == 302
    assert not Slide.objects.filter(stained_at__isnull=False).exists()


# --- The case's page ----------------------------------------------------------------------------


def test_the_page_of_a_case_without_slides_says_so(client, histo, case, blocks):
    client.force_login(histo)
    body = page(client, case)
    assert '<p class="mb-0">No slides to stain.</p>' in body
    assert '<p class="mb-0">No slides to check.</p>' in body
    assert "No slides cut yet." in body
    assert "A1" in body  # the blocks still to cut


def test_the_page_shows_slides_by_code_in_the_panel_of_their_step(client, histo, case, slides):
    check_me = slides[0]
    stain(histo, case, check_me)
    client.force_login(histo)
    body = page(client, case)
    for code in ("A1-1", "A1-2", "A2-1"):
        assert code in body
    assert '<p class="mb-0">No slides to stain.</p>' not in body
    assert '<p class="mb-0">No slides to check.</p>' not in body
    assert "Stained, to check" in body and "Cut, to stain" in body
    assert "Unstained, kept in histology" in body
    assert ticked(body, "stained-slides", slides[1].pk) is False
    assert ticked(body, "checked-slides", check_me.pk) is False


def test_the_page_says_when_every_slide_is_stained_and_checked(client, histo, case, ready):
    client.force_login(histo)
    body = page(client, case)
    assert '<p class="mb-0">No slides to stain.</p>' in body
    assert '<p class="mb-0">No slides to check.</p>' in body
    assert "3 of 3 slides checked" in body and "Ready for review" in body


@pytest.mark.parametrize("role", STAFF)
def test_the_page_offers_the_forms_only_to_those_who_may_use_them(
    client, users, case, slides, role
):
    stain(users["histotechnologist"], case, slides[0])
    client.force_login(users[role])
    body = page(client, case)
    for name in ("stained", "checked", "scan"):
        assert (url(name, case.pk) in body) is (role in CUTTERS)


@pytest.mark.parametrize("role", STAFF)
def test_send_back_is_offered_only_to_the_reviewing_roles_of_a_ready_case(
    client, users, case, ready, role
):
    client.force_login(users[role])
    assert (url("send-back", case.pk) in page(client, case)) is (role in SEND_BACKERS)


def test_send_back_is_not_offered_while_the_case_is_in_histology(client, users, case, slides):
    client.force_login(users["pathologist"])
    assert url("send-back", case.pk) not in page(client, case)


def test_a_case_sent_back_shows_the_reason_and_who_sent_it(client, users, case, ready):
    send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Slide mislabelled.", seen_handoffs=0
    )
    client.force_login(users["histotechnologist"])
    body = page(client, case)
    assert "Slide mislabelled." in body and "path-p" in body
    assert url("ready-again", case.pk) in body and "Mark ready again" in body


def test_ready_again_is_not_offered_while_slides_are_incomplete(client, users, histo, case, ready):
    send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Slide broken.", seen_handoffs=0
    )
    reject(histo, case, ready[0])
    client.force_login(histo)
    assert url("ready-again", case.pk) not in page(client, case)


@pytest.mark.parametrize("role", STAFF)
def test_pages_never_name_the_patient(client, users, case, slides, patient, role):
    client.force_login(users[role])
    addresses = [url("staining"), url("staining-case", case.pk)]
    if role in CUTTERS:
        reject(users["histotechnologist"], case, slides[1])
        addresses += [
            url("reject", case.pk, slides[0].pk),
            url("cut-again", case.pk, slides[1].pk),
        ]
    for address in addresses:
        response = client.get(address, follow=True)
        assert response.status_code == 200
        body = response.content.decode()
        assert case.number in body
        assert not any(name in body for name in PATIENT_NAMES) and patient.number not in body


def test_send_back_page_never_names_the_patient(client, users, case, ready, patient):
    client.force_login(users["pathologist"])
    body = client.get(url("send-back", case.pk)).content.decode()
    assert not any(name in body for name in PATIENT_NAMES) and patient.number not in body


def test_opening_the_page_is_noted(client, histo, case, slides):
    client.force_login(histo)
    assert not AccessRecord.objects.filter(kind=AccessKind.RECORD).exists()
    client.get(url("staining-case", case.pk))
    record = AccessRecord.objects.get(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    )
    assert record.account_id == histo.pk


def test_a_case_that_does_not_exist_is_not_found(client, histo):
    client.force_login(histo)
    for name in ("staining-case", "stained", "checked", "scan", "send-back", "ready-again"):
        address = url(name, 10**9)
        assert client.get(address).status_code in (404, 405)
        assert client.post(address, {}).status_code == 404


# --- Recording stained and checked --------------------------------------------------------------


def test_stained_records_the_ticked_slides_and_redirects(client, histo, case, slides):
    client.force_login(histo)
    answer = client.post(url("stained", case.pk), {"stained-slides": [slides[0].pk, slides[1].pk]})
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    assert Slide.objects.filter(stained_by=histo).count() == 2
    assert AuditEvent.objects.filter(action="slide.stained", actor=histo).count() == 2
    body = client.get(answer["Location"]).content.decode()
    assert "2 slides recorded stained: A1-1, A1-2." in body


def test_checked_records_the_ticked_slides_and_redirects(client, histo, case, slides):
    stain(histo, case, slides[0], slides[1])
    client.force_login(histo)
    answer = client.post(url("checked", case.pk), {"checked-slides": [slides[0].pk]})
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    assert Slide.objects.filter(checked_by=histo).count() == 1
    assert AuditEvent.objects.filter(action="slide.checked").count() == 1
    assert "1 slide recorded checked: A1-1." in client.get(answer["Location"]).content.decode()


def test_checking_the_last_slide_makes_the_case_ready(client, histo, case, blocks, b_blocks, he):
    made = [cut(histo, case, block)[0] for block in (*blocks, *b_blocks)]
    stain(histo, case, *made)
    client.force_login(histo)
    client.post(url("checked", case.pk), {"checked-slides": [made[0].pk, made[1].pk]})
    assert "Ready for review" not in page(client, case).split("Slides page")[0]
    client.post(url("checked", case.pk), {"checked-slides": [made[2].pk]})
    assert "The case has left the histology queues" in page(client, case)


def test_a_refused_stained_post_shows_the_error_and_keeps_the_ticks(client, histo, case, slides):
    stain(histo, case, slides[0])
    client.force_login(histo)
    answer = client.post(url("stained", case.pk), {"stained-slides": [slides[0].pk, slides[1].pk]})
    body = answer.content.decode()
    assert answer.status_code == 200
    assert "A1-1 was recorded stained already" in body
    assert ticked(body, "stained-slides", slides[1].pk) is True
    assert Slide.objects.filter(stained_at__isnull=False).count() == 1
    assert AuditEvent.objects.filter(action="slide.stained").count() == 1


def test_a_refused_checked_post_shows_the_error_and_keeps_the_ticks(client, histo, case, slides):
    stain(histo, case, slides[0])
    client.force_login(histo)
    answer = client.post(url("checked", case.pk), {"checked-slides": [slides[0].pk, slides[1].pk]})
    body = answer.content.decode()
    assert answer.status_code == 200 and "A1-2 is not recorded stained yet" in body
    assert ticked(body, "checked-slides", slides[0].pk) is True
    assert not Slide.objects.filter(checked_at__isnull=False).exists()


@pytest.mark.parametrize("data", [{}, {"stained-slides": ["abc"]}, {"stained-slides": ["0"]}])
def test_an_invalid_stained_post_is_shown_again(client, histo, case, slides, data):
    client.force_login(histo)
    answer = client.post(url("stained", case.pk), data)
    assert answer.status_code == 200
    assert "Choose" in answer.content.decode()
    assert not Slide.objects.filter(stained_at__isnull=False).exists()


def test_a_stained_post_naming_a_slide_of_another_case_saves_nothing(
    client, histo, case, slides, other
):
    _other_case, foreign = other
    client.force_login(histo)
    answer = client.post(url("stained", case.pk), {"stained-slides": [slides[0].pk, foreign.pk]})
    assert answer.status_code == 200 and "not in this case" in answer.content.decode()
    assert not Slide.objects.filter(pk=slides[0].pk, stained_at__isnull=False).exists()


@pytest.mark.parametrize("role", NOT_CUTTERS)
def test_other_roles_cannot_record_steps(client, users, case, slides, role):
    stain(users["histotechnologist"], case, slides[0])
    before = AuditEvent.objects.count()
    client.force_login(users[role])
    assert (
        client.post(url("stained", case.pk), {"stained-slides": [slides[1].pk]}).status_code == 403
    )
    assert (
        client.post(url("checked", case.pk), {"checked-slides": [slides[0].pk]}).status_code == 403
    )
    assert client.post(url("scan", case.pk), {"identifier": "A1-1"}).status_code == 403
    assert AuditEvent.objects.count() == before


def test_the_step_forms_take_post_only(client, histo, case, slides):
    client.force_login(histo)
    for name in ("stained", "checked", "scan", "ready-again"):
        assert client.get(url(name, case.pk)).status_code == 405


# --- The scan form ------------------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["A1-1", "a1-1", " A1-1 "])
def test_scan_checks_a_slide_by_its_code(client, histo, case, slides, typed):
    stain(histo, case, slides[0])
    client.force_login(histo)
    answer = client.post(url("scan", case.pk), {"identifier": typed})
    assert answer.status_code == 302
    assert answer["Location"] == f"{url('staining-case', case.pk)}?scan=1"
    assert Slide.objects.get(pk=slides[0].pk).checked_by_id == histo.pk
    assert "Slide A1-1 recorded checked." in client.get(answer["Location"]).content.decode()


def test_scan_takes_the_full_label_in_lower_case(client, histo, case, slides):
    stain(histo, case, slides[0])
    client.force_login(histo)
    answer = client.post(url("scan", case.pk), {"identifier": f"{case.number.lower()}-a1-1"})
    assert answer.status_code == 302
    assert Slide.objects.get(pk=slides[0].pk).checked_at is not None


def test_scan_refuses_the_label_of_another_cases_slide_and_saves_nothing(
    client, histo, case, slides, other
):
    other_case, foreign = other
    client.force_login(histo)
    answer = client.post(url("scan", case.pk), {"identifier": f"{other_case.number}-A1-1"})
    body = answer.content.decode()
    assert answer.status_code == 200 and "is not a slide of this case" in body
    assert other_case.number in body
    assert not Slide.objects.filter(checked_at__isnull=False).exists()
    assert not AuditEvent.objects.filter(action="slide.checked").exists()
    assert Slide.objects.get(pk=foreign.pk).checked_at is None


@pytest.mark.parametrize(
    "typed, message",
    [
        ("A9-9", "No slide A9-9 in this case."),
        ("", "required"),
        ("A1-1", "not recorded stained yet"),
        ("A2-1", "unstained slide"),
    ],
)
def test_scan_refuses_what_it_cannot_check_with_a_message(
    client, histo, case, slides, typed, message
):
    client.force_login(histo)
    answer = client.post(url("scan", case.pk), {"identifier": typed})
    assert answer.status_code == 200 and message in answer.content.decode()
    assert not Slide.objects.filter(checked_at__isnull=False).exists()


# --- Reject -------------------------------------------------------------------------------------


def reject_post(opened, **changes):
    form = opened.context["form"]
    return {
        "expected_revision": form["expected_revision"].value(),
        "seen_controls": form["seen_controls"].value(),
        "reason": "Folded section.",
        "to_cut_again": "yes",
    } | changes


@pytest.mark.parametrize("role", CUTTERS)
def test_the_reject_form_opens_and_rejects_for_the_cutting_roles(client, users, case, slides, role):
    client.force_login(users[role])
    address = url("reject", case.pk, slides[0].pk)
    opened = client.get(address)
    assert opened.status_code == 200 and "Reject slide A1-1" in opened.content.decode()
    answer = client.post(address, reject_post(opened))
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    rejected = Slide.objects.get(pk=slides[0].pk)
    assert rejected.rejected_by_id == users[role].pk and rejected.to_cut_again is True
    assert "Slide A1-1 rejected, to cut again." in client.get(answer["Location"]).content.decode()


@pytest.mark.parametrize("role", NOT_CUTTERS)
def test_the_reject_form_is_refused_to_other_roles(client, users, case, slides, role):
    address = url("reject", case.pk, slides[0].pk)
    client.force_login(users["histotechnologist"])
    opened = client.get(address)
    client.force_login(users[role])
    assert client.get(address).status_code == 403
    assert client.post(address, reject_post(opened)).status_code == 403
    assert not Slide.objects.filter(rejected_at__isnull=False).exists()


def test_reject_not_to_cut_again(client, histo, case, slides):
    client.force_login(histo)
    address = url("reject", case.pk, slides[0].pk)
    answer = client.post(address, reject_post(client.get(address), to_cut_again="no"))
    assert answer.status_code == 302
    assert Slide.objects.get(pk=slides[0].pk).to_cut_again is False
    assert "rejected, not cut again" in client.get(answer["Location"]).content.decode()


@pytest.mark.parametrize(
    "changes",
    [{"reason": ""}, {"to_cut_again": "maybe"}, {"expected_revision": "x"}, {"reason": "x" * 1001}],
)
def test_an_invalid_reject_post_is_shown_again(client, histo, case, slides, changes):
    client.force_login(histo)
    address = url("reject", case.pk, slides[0].pk)
    answer = client.post(address, reject_post(client.get(address), **changes))
    assert answer.status_code == 200
    assert not Slide.objects.filter(rejected_at__isnull=False).exists()


def test_a_stale_reject_post_is_refused_and_redrawn_with_the_new_revision(
    client, histo, users, case, slides
):
    client.force_login(histo)
    address = url("reject", case.pk, slides[0].pk)
    opened = client.get(address)
    stain(users["supervisor"], case, slides[0])
    answer = client.post(address, reject_post(opened, reason="Kept reason."))
    body = answer.content.decode()
    assert answer.status_code == 200 and "changed by someone else" in body
    assert "Kept reason." in body
    assert re.search(r'name="expected_revision"[^>]*value="2"', body)
    assert not Slide.objects.filter(rejected_at__isnull=False).exists()


def test_the_reject_form_of_a_rejected_slide_redirects(client, histo, case, slides):
    client.force_login(histo)
    address = url("reject", case.pk, slides[0].pk)
    opened = client.get(address)
    reject(histo, case, slides[0])
    assert client.get(address).status_code == 302
    answer = client.post(address, reject_post(opened))
    assert answer.status_code == 200 and "rejected already" in answer.content.decode()
    assert AuditEvent.objects.filter(action="slide.rejected").count() == 1


# --- Cut again ----------------------------------------------------------------------------------


def cut_again_post(he, first, seen=1):
    return {"first": first, "stain": f"{he.pk}.{seen}"}


@pytest.mark.parametrize("role", CUTTERS)
def test_the_cut_again_form_opens_and_cuts_for_the_cutting_roles(
    client, users, case, slides, he, role
):
    reject(users["histotechnologist"], case, slides[0])
    client.force_login(users[role])
    address = url("cut-again", case.pk, slides[0].pk)
    opened = client.get(address)
    body = opened.content.decode()
    assert opened.status_code == 200 and "Cut slide A1-1 again" in body and "A1-3" in body
    answer = client.post(address, cut_again_post(he, 3))
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    made = Slide.objects.get(replaces=slides[0])
    assert (made.number, made.kind, made.cut_by_id) == (3, "recut", users[role].pk)
    assert "Slide A1-1 cut again as A1-3." in client.get(answer["Location"]).content.decode()


@pytest.mark.parametrize("role", NOT_CUTTERS)
def test_the_cut_again_form_is_refused_to_other_roles(client, users, case, slides, he, role):
    reject(users["histotechnologist"], case, slides[0])
    client.force_login(users[role])
    address = url("cut-again", case.pk, slides[0].pk)
    assert client.get(address).status_code == 403
    assert client.post(address, cut_again_post(he, 3)).status_code == 403
    assert not Slide.objects.filter(replaces__isnull=False).exists()


def test_cutting_an_unstained_slide_again_offers_no_stain(client, histo, case, slides):
    reject(histo, case, slides[2])
    client.force_login(histo)
    address = url("cut-again", case.pk, slides[2].pk)
    body = client.get(address).content.decode()
    assert "An unstained slide is cut again unstained." in body
    assert client.post(address, {"first": 2}).status_code == 302
    assert Slide.objects.get(replaces=slides[2]).kind == "unstained"


@pytest.mark.parametrize("state", ["not rejected", "not to cut again", "cut again already"])
def test_the_cut_again_form_redirects_when_the_slide_is_not_awaiting(
    client, histo, case, slides, he, state
):
    if state == "not to cut again":
        reject(histo, case, slides[0], to_cut_again=False)
    elif state == "cut again already":
        reject(histo, case, slides[0])
        cut_again(actor=histo, case_id=case.pk, slide_id=slides[0].pk, first=3, stain=he.pk)
    client.force_login(histo)
    address = url("cut-again", case.pk, slides[0].pk)
    assert client.get(address).status_code == 302
    before = Slide.objects.count()
    assert client.post(address, cut_again_post(he, 4)).status_code == 302
    assert Slide.objects.count() == before


def test_a_cut_again_post_with_a_moved_number_is_refused_and_redrawn(
    client, histo, users, case, slides, blocks, he
):
    reject(histo, case, slides[0])
    client.force_login(histo)
    cut(users["supervisor"], case, blocks[0])  # A1-3 is cut meanwhile
    answer = client.post(url("cut-again", case.pk, slides[0].pk), cut_again_post(he, 3))
    body = answer.content.decode()
    assert answer.status_code == 200 and "A1-4" in body
    assert re.search(r'name="first"[^>]*value="4"', body)
    assert not Slide.objects.filter(replaces__isnull=False).exists()


def test_a_cut_again_post_with_a_changed_stain_is_refused_and_says_so(
    client, histo, supervisor, case, slides, he
):
    from catalog.services import update_stain

    reject(histo, case, slides[0])
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        reason="New note.",
        note="Keep the bath fresh.",
    )
    client.force_login(histo)
    answer = client.post(url("cut-again", case.pk, slides[0].pk), cut_again_post(he, 3, seen=1))
    assert answer.status_code == 200
    assert "changed in the catalog" in answer.content.decode()
    assert not Slide.objects.filter(replaces__isnull=False).exists()


def test_the_cut_again_post_needs_a_stain_for_a_stained_slide(client, histo, case, slides):
    reject(histo, case, slides[0])
    client.force_login(histo)
    answer = client.post(url("cut-again", case.pk, slides[0].pk), {"first": 3})
    assert answer.status_code == 200 and "Choose the stain" in answer.content.decode()
    assert not Slide.objects.filter(replaces__isnull=False).exists()


def test_the_slides_page_offers_cut_again_to_cutters(client, users, case, slides):
    reject(users["histotechnologist"], case, slides[0])
    for role in STAFF:
        client.force_login(users[role])
        body = client.get(url("slides", case.pk)).content.decode()
        assert (url("cut-again", case.pk, slides[0].pk) in body) is (role in CUTTERS)


# --- Send back and ready again ------------------------------------------------------------------


@pytest.mark.parametrize("role", SEND_BACKERS)
def test_the_send_back_form_opens_and_sends_a_ready_case_back(client, users, case, ready, role):
    client.force_login(users[role])
    address = url("send-back", case.pk)
    opened = client.get(address)
    assert opened.status_code == 200 and f"Send {case.number} back to histology" in (
        opened.content.decode()
    )
    # The claims the page wrote: the case's send-backs and histology work as it read them.
    form = opened.context["form"]
    claims = {name: str(form[name].value()) for name in ("seen_handoffs", "seen_work")}
    answer = client.post(address, {"reason": "A slide is broken.", **claims})
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    found = SendBack.objects.get(case=case)
    assert found.sent_by_id == users[role].pk and found.reason == "A slide is broken."
    assert (
        f"{case.number} sent back to histology." in client.get(answer["Location"]).content.decode()
    )


@pytest.mark.parametrize("role", NOT_SEND_BACKERS)
def test_the_send_back_form_is_refused_to_other_roles(client, users, case, ready, role):
    client.force_login(users[role])
    address = url("send-back", case.pk)
    assert client.get(address).status_code == 403
    posted = {"reason": "A slide is broken.", "seen_handoffs": "0"}
    assert client.post(address, posted).status_code == 403
    assert not SendBack.objects.exists()


def test_the_send_back_form_redirects_while_the_case_is_not_ready(client, users, case, slides):
    client.force_login(users["pathologist"])
    assert client.get(url("send-back", case.pk)).status_code == 302
    answer = client.post(url("send-back", case.pk), {"reason": "Not ready.", "seen_handoffs": "0"})
    assert answer.status_code == 200 and "not ready for review" in answer.content.decode()
    assert not SendBack.objects.exists()


def test_a_send_back_post_without_a_reason_is_shown_again(client, users, case, ready):
    client.force_login(users["pathologist"])
    answer = client.post(url("send-back", case.pk), {"reason": "  ", "seen_handoffs": "0"})
    assert answer.status_code == 200 and not SendBack.objects.exists()


@pytest.mark.parametrize("role", CUTTERS)
def test_ready_again_marks_the_case_ready_for_the_cutting_roles(client, users, case, ready, role):
    found = send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Mislabelled.", seen_handoffs=0
    )
    client.force_login(users[role])
    answer = client.post(url("ready-again", case.pk), {"send_back": found.pk})
    assert answer.status_code == 302 and answer["Location"] == url("staining-case", case.pk)
    assert SendBack.objects.get(pk=found.pk).resolved_by_id == users[role].pk
    assert "The case is ready for review again." in client.get(answer["Location"]).content.decode()


@pytest.mark.parametrize("role", NOT_CUTTERS)
def test_ready_again_is_refused_to_other_roles(client, users, case, ready, role):
    found = send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Mislabelled.", seen_handoffs=0
    )
    client.force_login(users[role])
    assert client.post(url("ready-again", case.pk), {"send_back": found.pk}).status_code == 403
    assert SendBack.objects.get(pk=found.pk).resolved_at is None


def test_ready_again_with_incomplete_slides_says_so_and_changes_nothing(
    client, users, histo, case, ready
):
    found = send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Mislabelled.", seen_handoffs=0
    )
    reject(histo, case, ready[0])
    client.force_login(histo)
    answer = client.post(url("ready-again", case.pk), {"send_back": found.pk}, follow=True)
    assert "slides of this case are not complete" in answer.content.decode()
    assert SendBack.objects.get(pk=found.pk).resolved_at is None


def test_ready_again_with_a_resolved_send_back_says_so(client, users, histo, case, ready):
    found = send_case_back(
        actor=users["pathologist"], case_id=case.pk, reason="Mislabelled.", seen_handoffs=0
    )
    mark_ready_again(actor=histo, case_id=case.pk, send_back_id=found.pk)
    client.force_login(histo)
    answer = client.post(url("ready-again", case.pk), {"send_back": found.pk}, follow=True)
    assert "marked ready again already" in answer.content.decode()
    assert AuditEvent.objects.filter(action="case.ready_again").count() == 1


@pytest.mark.parametrize("data", [{}, {"send_back": "x"}, {"send_back": "0"}])
def test_an_incomplete_ready_again_post_is_told_to_reopen_the_page(client, histo, case, data):
    client.force_login(histo)
    answer = client.post(url("ready-again", case.pk), data, follow=True)
    assert "the request was incomplete" in answer.content.decode()


# --- The right record ---------------------------------------------------------------------------


def test_a_slide_of_another_case_is_not_found(client, histo, case, slides, other, he):
    _other_case, foreign = other
    client.force_login(histo)
    opened = client.get(url("reject", _other_case.pk, foreign.pk))
    reject(histo, _other_case, foreign)
    before = (Slide.objects.count(), AuditEvent.objects.count())
    for name in ("reject", "cut-again"):
        address = url(name, case.pk, foreign.pk)
        assert client.get(address).status_code == 404
        assert client.post(address, reject_post(opened)).status_code == 404
    assert client.post(url("reject", case.pk, 10**9), reject_post(opened)).status_code == 404
    assert (Slide.objects.count(), AuditEvent.objects.count()) == before


def test_a_case_the_user_cannot_read_is_not_found_for_a_slide_form(client, make_user, slides):
    client.force_login(make_user("no-roles-q"))
    for name in ("reject", "cut-again"):
        assert client.get(url(name, 10**9, slides[0].pk)).status_code in (403, 404)


# --- Query budget -------------------------------------------------------------------------------


def test_the_queue_queries_do_not_grow_with_the_cases(
    client, histo, accessioner, accession_args, assistant, he
):
    client.force_login(histo)

    def count():
        with CaptureQueriesContext(connection) as queries:
            answer = client.get(url("staining"))
        assert answer.status_code == 200
        return len(queries), answer

    def add(index):
        made = accession_case(actor=accessioner, **accession_args())
        block = gross(assistant, made, made.parts.get(), [f"note {index}"])[0]
        cut(histo, made, block, count=2)

    for index in range(3):
        add(index)
    few, _ = count()
    for index in range(3, 30):
        add(index)
    many, answer = count()
    assert (
        len(answer.context["page_obj"]) == 25 and answer.context["page_obj"].paginator.count == 30
    )
    print("QUERIES", few, many)
    assert many <= few
    assert many <= BUDGET  # measured 16 for 30 cases, with room for the page chrome


BUDGET = 25
