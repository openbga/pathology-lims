"""The grossing pages: who may open them, the right record, patient information, the forms and the
queue."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from attachments.tests.conftest import SAMPLES
from catalog.models import Priority
from core.models import AccessKind, AccessRecord, AuditEvent
from histology.models import Block, Grossing
from histology.services import gross_part
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

STAFF = ["accessioner", "histotechnologist", "billing", "pathologist", "assistant", "supervisor"]
GROSSERS = ["pathologist", "assistant", "supervisor"]
NON_GROSSERS = ["accessioner", "histotechnologist", "billing"]


@pytest.fixture
def users(accessioner, histotechnologist, billing, pathologist, assistant, supervisor):
    return {
        "accessioner": accessioner,
        "histotechnologist": histotechnologist,
        "billing": billing,
        "pathologist": pathologist,
        "assistant": assistant,
        "supervisor": supervisor,
    }


def form_urls(case, part, block):
    return {
        "gross": reverse("histology:gross", args=[case.pk, part.pk]),
        "blocks": reverse("histology:blocks", args=[case.pk, part.pk]),
        "correct": reverse("histology:correct", args=[case.pk, part.pk]),
        "photographs": reverse("histology:photographs", args=[case.pk, part.pk]),
        "withdraw": reverse("histology:withdraw", args=[case.pk, block.pk]),
    }


def block_post(first, *notes, **extra):
    data = {
        "first_number": str(first),
        "block-TOTAL_FORMS": str(len(notes)),
        "block-INITIAL_FORMS": "0",
        **extra,
    }
    for index, note in enumerate(notes):
        data[f"block-{index}-content_note"] = note
    return data


def gross_post(part, *notes, **extra):
    data = {
        "description": "Skin punch, 4 mm.",
        "submission": "entire",
        "tissue_kept": "no",
        "inking": "",
        "decalcification": "",
        "expected_procedure_id": str(part.procedure_id),
        "block-TOTAL_FORMS": str(len(notes)),
        "block-INITIAL_FORMS": "0",
        **extra,
    }
    for index, note in enumerate(notes):
        data[f"block-{index}-content_note"] = note
    return data


def second_case(accessioner, accession_args):
    return accession_case(actor=accessioner, **accession_args())


# --- Authorization ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", STAFF)
def test_every_staff_role_reads_the_queue_and_the_case_page(client, users, case, grossed, name):
    client.force_login(users[name])
    assert client.get(reverse("histology:queue")).status_code == 200
    page = client.get(reverse("histology:case", args=[case.pk]))
    assert page.status_code == 200 and case.number in page.content.decode()


def test_portal_and_roleless_accounts_are_refused_the_reads(
    client, make_user, clinic, case, grossed, parts
):
    for user in (make_user("portal", client=clinic), make_user("no-roles")):
        client.force_login(user)
        assert client.get(reverse("histology:queue")).status_code in (403, 404)
        assert client.get(reverse("histology:case", args=[case.pk])).status_code in (403, 404)
        for url in form_urls(case, parts[0], Block.objects.first()).values():
            assert client.get(url).status_code in (403, 404)
            assert client.post(url, {}).status_code in (403, 404)


def test_anonymous_visitors_are_sent_to_sign_in(client, case, parts):
    for url in (
        reverse("histology:queue"),
        reverse("histology:case", args=[case.pk]),
        reverse("histology:gross", args=[case.pk, parts[0].pk]),
    ):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response.url


@pytest.mark.parametrize("name", NON_GROSSERS)
def test_forms_are_refused_to_other_staff_roles(client, users, case, parts, grossed, name):
    client.force_login(users[name])
    urls = form_urls(case, parts[1], Block.objects.first())
    urls["blocks"] = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    for kind, url in urls.items():
        assert client.get(url).status_code == 403, kind
        assert client.post(url, {"description": "x"}).status_code == 403, kind
    assert Grossing.objects.count() == 1 and Block.objects.count() == 2


@pytest.mark.parametrize("name", GROSSERS)
def test_forms_open_for_the_grossing_roles(client, users, case, parts, grossed, name):
    client.force_login(users[name])
    assert client.get(reverse("histology:gross", args=[case.pk, parts[1].pk])).status_code == 200
    for kind in ("blocks", "correct", "photographs"):
        url = reverse(f"histology:{kind}", args=[case.pk, parts[0].pk])
        assert client.get(url).status_code == 200, kind
    block = Block.objects.first()
    assert client.get(reverse("histology:withdraw", args=[case.pk, block.pk])).status_code == 200


@pytest.mark.parametrize("name", NON_GROSSERS)
def test_gross_post_by_other_roles_saves_nothing(client, users, case, parts, name):
    client.force_login(users[name])
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    assert client.post(url, gross_post(parts[0], "One")).status_code == 403
    assert not Grossing.objects.exists() and not Block.objects.exists()


# --- The right record ---------------------------------------------------------------------------


def test_part_or_block_of_another_case_is_not_found(
    client, assistant, accessioner, accession_args, case, parts, grossed
):
    other = second_case(accessioner, accession_args)
    foreign_part = other.parts.get()
    gross_part(
        actor=assistant,
        case_id=other.pk,
        part_id=foreign_part.pk,
        description="Other case",
        submission="entire",
        tissue_kept=False,
        blocks=["Foreign"],
    )
    foreign_block = Block.objects.get(part=foreign_part)
    client.force_login(assistant)
    before = (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count())
    for kind in ("gross", "blocks", "correct", "photographs"):
        url = reverse(f"histology:{kind}", args=[case.pk, foreign_part.pk])
        assert client.get(url).status_code == 404, kind
        assert (
            client.post(url, gross_post(foreign_part, "x", first_number="1")).status_code == 404
        ), kind
    url = reverse("histology:withdraw", args=[case.pk, foreign_block.pk])
    assert client.get(url).status_code == 404
    assert client.post(url, {"reason": "x", "expected_revision": "1"}).status_code == 404
    foreign_block.refresh_from_db()
    assert foreign_block.withdrawn_at is None
    assert (Grossing.objects.count(), Block.objects.count(), AuditEvent.objects.count()) == before


def test_nonexistent_ids_are_not_found(client, assistant, case, parts, grossed):
    client.force_login(assistant)
    assert client.get(reverse("histology:case", args=[case.pk + 999])).status_code == 404
    for kind in ("gross", "blocks", "correct", "photographs"):
        assert (
            client.get(reverse(f"histology:{kind}", args=[case.pk, parts[0].pk + 999])).status_code
            == 404
        )
        assert (
            client.get(reverse(f"histology:{kind}", args=[case.pk + 999, parts[0].pk])).status_code
            == 404
        )
    block = Block.objects.first()
    assert (
        client.get(reverse("histology:withdraw", args=[case.pk, block.pk + 999])).status_code == 404
    )
    assert (
        client.post(reverse("histology:withdraw", args=[case.pk, block.pk + 999]), {}).status_code
        == 404
    )


def test_pages_of_parts_not_grossed_yet(client, assistant, case, parts):
    client.force_login(assistant)
    for kind in ("blocks", "correct", "photographs"):
        url = reverse(f"histology:{kind}", args=[case.pk, parts[0].pk])
        assert client.get(url).status_code == 404, kind


# --- Patient information ------------------------------------------------------------------------


@pytest.mark.parametrize("name", STAFF)
def test_grossing_page_shows_the_patient_by_number_never_by_name(
    client, users, case, grossed, patient, name
):
    client.force_login(users[name])
    body = client.get(reverse("histology:case", args=[case.pk])).content.decode()
    assert case.number in body and patient.number in body
    assert "Female" in body and "Lesion of the forearm, enlarging." in body
    assert "Age at collection" in body
    assert "Zzcasefamily" not in body and "Qqcasegiven" not in body


@pytest.mark.parametrize("name", GROSSERS)
def test_form_pages_never_contain_the_name(client, users, case, parts, grossed, name):
    client.force_login(users[name])
    for url in (
        reverse("histology:gross", args=[case.pk, parts[1].pk]),
        reverse("histology:blocks", args=[case.pk, parts[0].pk]),
        reverse("histology:correct", args=[case.pk, parts[0].pk]),
    ):
        body = client.get(url).content.decode()
        assert "Zzcasefamily" not in body and "Qqcasegiven" not in body


def test_reveal_button_only_for_a_holder_of_the_capability(
    client, assistant, plain_assistant, case, grossed, patient
):
    reveal = reverse("patients:reveal", args=[patient.pk, "name"])
    client.force_login(assistant)
    page = client.get(reverse("histology:case", args=[case.pk])).content.decode()
    assert reveal in page and "grossing-patient-name" in page
    assert "Zzcasefamily" not in page
    client.force_login(plain_assistant)
    page = client.get(reverse("histology:case", args=[case.pk])).content.decode()
    assert reveal not in page and "grossing-patient-name" not in page


def test_queue_names_no_patient(client, assistant, case, patient):
    client.force_login(assistant)
    body = client.get(reverse("histology:queue")).content.decode()
    assert case.number in body
    assert "Zzcasefamily" not in body and "Qqcasegiven" not in body
    assert patient.number not in body


def test_opening_the_grossing_page_is_noted(client, assistant, case, grossed):
    client.force_login(assistant)
    assert not AccessRecord.objects.filter(kind=AccessKind.RECORD).exists()
    client.get(reverse("histology:case", args=[case.pk]))
    record = AccessRecord.objects.get(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    )
    assert record.account_id == assistant.pk


def test_responses_are_not_stored(client, assistant, case, parts, grossed):
    client.force_login(assistant)
    for url in (
        reverse("histology:queue"),
        reverse("histology:case", args=[case.pk]),
        reverse("histology:blocks", args=[case.pk, parts[0].pk]),
    ):
        assert "no-store" in client.get(url)["Cache-Control"]


# --- The forms ----------------------------------------------------------------------------------


def test_gross_form_end_to_end(client, assistant, case, parts):
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    drawn = client.post(url, gross_post(parts[0], "One", add_block="1"))
    assert drawn.status_code == 200
    assert drawn.context["formset"].total_form_count() == 2
    assert not Grossing.objects.exists()
    saved = client.post(url, gross_post(parts[0], "Bisected", "Rest"))
    assert saved.status_code == 302 and saved.url == reverse("histology:case", args=[case.pk])
    grossing = Grossing.objects.get()
    assert grossing.grossed_by == assistant and grossing.tissue_kept is False
    assert list(Block.objects.order_by("number").values_list("content_note", flat=True)) == [
        "Bisected",
        "Rest",
    ]
    assert AuditEvent.objects.filter(action="grossing.recorded", actor=assistant).count() == 1
    page = client.get(saved.url)
    assert "A1" in page.content.decode() and "Bisected" in page.content.decode()
    # An already grossed part sends a GET back to the case page.
    assert client.get(url).status_code == 302


def test_gross_form_invalid_input_is_shown_again(client, assistant, case, parts):
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    page = client.post(url, gross_post(parts[0], "One", description=""))
    assert page.status_code == 200 and not Grossing.objects.exists()
    page = client.post(url, gross_post(parts[0], submission="entire"))
    assert page.status_code == 200 and b"at least one" in page.content
    assert not Grossing.objects.exists()


def test_gross_after_someone_else_grossed_keeps_the_typing(
    client, assistant, supervisor, case, parts
):
    gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        description="Grossed first",
        submission="entire",
        tissue_kept=False,
        blocks=["Theirs"],
    )
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    page = client.post(url, gross_post(parts[0], "Mine", description="My typed description"))
    body = page.content.decode()
    assert page.status_code == 200
    assert "My typed description" in body and "meanwhile" in body and "super" in body
    assert "Mine" in body
    assert Grossing.objects.get().description == "Grossed first" and Block.objects.count() == 1


def test_blank_block_rows(client, assistant, case, parts):
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    # A submitted part with only blank rows is refused by the service.
    page = client.post(url, gross_post(parts[0], ""))
    assert page.status_code == 200 and b"Record the blocks submitted, at least one." in page.content
    # An empty row before a filled one would move its number: refused, nothing saved.
    page = client.post(url, gross_post(parts[0], "", "Filled"))
    assert page.status_code == 200
    assert "empty between filled ones" in str(page.context["formset"].non_form_errors())
    assert not Grossing.objects.exists() and not Block.objects.exists()
    # A part not submitted is saved with the one blank row the form draws.
    saved = client.post(url, gross_post(parts[0], "", submission="none"))
    assert saved.status_code == 302
    assert Grossing.objects.get().submission == "none" and not Block.objects.exists()
    # Blank rows after the filled ones are no blocks.
    url = reverse("histology:gross", args=[case.pk, parts[1].pk])
    assert client.post(url, gross_post(parts[1], "First", "")).status_code == 302
    assert list(Block.objects.values_list("content_note", flat=True)) == ["First"]


def test_empty_row_refusal_is_visible_on_the_page(client, assistant, case, parts):
    client.force_login(assistant)
    url = reverse("histology:gross", args=[case.pk, parts[0].pk])
    page = client.post(url, gross_post(parts[0], "", "Filled"))
    assert b"empty between filled ones" in page.content


def test_blocks_page_of_a_part_not_submitted_redirects(client, assistant, case, parts):
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[0].pk,
        description="Gross only",
        submission="none",
        tissue_kept=False,
    )
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    response = client.get(url, follow=True)
    assert response.redirect_chain == [(reverse("histology:case", args=[case.pk]), 302)]
    assert "not submitted" in response.content.decode()
    refused = client.post(url, block_post(1, "Extra"))
    assert refused.status_code == 200 and b"not submitted" in refused.content
    assert not Block.objects.exists()


def test_blocks_form_adds_blocks(client, assistant, case, parts, grossed):
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    page = client.get(url)
    assert 'name="first_number"' in page.content.decode() and 'value="3"' in page.content.decode()
    saved = client.post(url, block_post(3, "Level", "Deeper"))
    assert saved.status_code == 302
    assert list(Block.objects.filter(part=parts[0]).values_list("number", flat=True)) == [
        1,
        2,
        3,
        4,
    ]


def test_blocks_form_with_a_stale_first_number(client, assistant, supervisor, case, parts, grossed):
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    client.get(url)  # the person saw A3
    from histology.services import add_blocks

    add_blocks(
        actor=supervisor, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["Theirs"]
    )
    page = client.post(url, block_post(3, "Mine"))
    body = page.content.decode()
    assert page.status_code == 200
    assert Block.objects.filter(part=parts[0]).count() == 3
    assert not Block.objects.filter(content_note="Mine").exists()
    assert "Block A4" in body and 'name="first_number" value="4"' in body.replace(
        "\n", " "
    ).replace('type="hidden" ', "").replace('id="id_first_number"', "")
    assert "meanwhile" in body and "Mine" in body


def test_blocks_add_row_with_a_stale_number_shows_the_message(
    client, assistant, supervisor, case, parts, grossed
):
    from histology.services import add_blocks

    add_blocks(
        actor=supervisor, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["Theirs"]
    )
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    page = client.post(url, block_post(3, "Mine", add_block="1"))
    body = page.content.decode()
    assert page.status_code == 200 and "meanwhile" in body
    assert page.context["formset"].total_form_count() == 2
    assert Block.objects.filter(part=parts[0]).count() == 3


def test_withdraw_form(client, assistant, case, grossed):
    client.force_login(assistant)
    block = Block.objects.get(number=2)
    url = reverse("histology:withdraw", args=[case.pk, block.pk])
    stale = client.post(url, {"reason": "Cut in error", "expected_revision": "9"})
    assert stale.status_code == 200 and b"changed by someone else" in stale.content
    assert client.post(url, {"reason": "", "expected_revision": "1"}).status_code == 200
    block.refresh_from_db()
    assert block.withdrawn_at is None
    done = client.post(url, {"reason": "Cut in error", "expected_revision": "1"})
    assert done.status_code == 302
    block.refresh_from_db()
    assert block.withdrawn_at and block.withdrawn_by == assistant and block.revision == 2
    assert AuditEvent.objects.filter(action="block.withdrawn", reason="Cut in error").exists()
    # Opening it again sends the person back to the case.
    assert client.get(url).status_code == 302


def test_correct_form_and_photographs(client, assistant, case, parts, grossed):
    client.force_login(assistant)
    url = reverse("histology:correct", args=[case.pk, parts[0].pk])
    assert "Received in formalin" in client.get(url).content.decode()
    data = {
        "description": "Corrected text",
        "submission": "entire",
        "tissue_kept": "yes",
        "inking": "",
        "decalcification": "",
        "expected_procedure_id": str(parts[0].procedure_id),
        "expected_revision": "1",
        "reason": "Typo",
    }
    assert client.post(url, {**data, "expected_revision": "4"}).status_code == 200
    assert client.post(url, data).status_code == 302
    grossed.refresh_from_db()
    assert grossed.description == "Corrected text" and grossed.revision == 2
    from django.core.files.uploadedfile import SimpleUploadedFile

    url = reverse("histology:photographs", args=[case.pk, parts[0].pk])
    upload = SimpleUploadedFile("Private-Name.png", SAMPLES["photo.png"], "image/png")
    saved = client.post(url, {"files": upload})
    assert saved.status_code == 302, saved.content.decode()[:2000]
    from attachments.models import Attachment

    assert Attachment.objects.get().original_name == "gross-A.png"


# --- The queue ----------------------------------------------------------------------------------


def row_order(response, numbers):
    body = response.content.decode()
    return sorted(numbers, key=body.index)


def test_queue_lists_cases_with_parts_to_gross_in_priority_then_receipt_order(
    client, assistant, accessioner, accession_args, routine, case, parts
):
    # A priority the laboratory ranks before Routine (lower position comes first).
    stat = Priority.objects.create(code="URGENT", name="Urgent", position=1)
    now = timezone.now()

    def received(**changes):
        # collected the day before: never later than received, whatever the clock
        return accession_args(collected_on=(now - timedelta(days=1)).date(), **changes)

    older = accession_case(actor=accessioner, **received(received_at=now - timedelta(hours=9)))
    newer = accession_case(actor=accessioner, **received(received_at=now - timedelta(hours=2)))
    urgent = accession_case(
        actor=accessioner, **received(received_at=now - timedelta(minutes=5), priority=stat)
    )
    done = accession_case(actor=accessioner, **accession_args())
    gross_part(
        actor=assistant,
        case_id=done.pk,
        part_id=done.parts.get().pk,
        description="Done",
        submission="none",
        tissue_kept=False,
    )
    client.force_login(assistant)
    page = client.get(reverse("histology:queue"))
    body = page.content.decode()
    assert done.number not in body
    # "case" is received an hour ago by the fixture: the latest of the routine ones.
    numbers = [urgent.number, older.number, newer.number, case.number]
    for number in numbers:
        assert number in body
    # Urgent comes first although received last; routine cases follow in received order.
    assert numbers == row_order(page, numbers)


def test_queue_drops_a_case_once_its_last_part_is_grossed(client, assistant, case, parts):
    client.force_login(assistant)
    url = reverse("histology:queue")
    assert case.number in client.get(url).content.decode()
    for index, part in enumerate(parts):
        gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=part.pk,
            description="Done",
            submission="none",
            tissue_kept=False,
        )
        shown = case.number in client.get(url).content.decode()
        assert shown is (index == 0)


def test_queue_query_count_does_not_grow_with_rows(
    client, assistant, accessioner, accession_args, stat
):
    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(reverse("histology:queue")).status_code == 200
        return len(queries)

    client.force_login(assistant)
    now = timezone.now()
    for index in range(5):
        accession_case(
            actor=accessioner,
            **accession_args(
                collected_on=(now - timedelta(days=1)).date(),
                received_at=now - timedelta(minutes=index),
            ),
        )
    few = count()
    for index in range(25):
        accession_case(
            actor=accessioner,
            **accession_args(
                collected_on=(now - timedelta(days=1)).date(),
                received_at=now - timedelta(minutes=index),
                priority=stat,
            ),
        )
    many = count()
    assert many <= few
    assert many <= 25


def test_empty_row_refusal_is_visible_on_the_blocks_page(client, assistant, case, parts, grossed):
    client.force_login(assistant)
    url = reverse("histology:blocks", args=[case.pk, parts[0].pk])
    page = client.post(
        url,
        {
            "first_number": "3",
            "block-TOTAL_FORMS": "2",
            "block-INITIAL_FORMS": "0",
            "block-0-content_note": "",
            "block-1-content_note": "Filled",
        },
    )
    assert page.status_code == 200
    assert b"empty between filled ones" in page.content
    assert Block.objects.filter(part=parts[0]).count() == 2
