"""Frozen call logs in signed issue HTML and PDFs. All records are invented."""

import subprocess
from xml.etree import ElementTree

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils.html import escape

from clients.models import PortalAccess
from clients.services import update_contact
from core import pdf
from core.lab_profile import save_call_log_placement
from core.models import CallLogPlacement
from reports import amendments, calls, content, render
from reports.call_models import MESSAGE_LIMIT
from reports.call_selectors import call_history
from reports.models import PRINTED_CALL_LOG
from reports.selectors import preview_content, version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import poppler_program
from reports.tests.conftest import sign as issue
from reports.tests.test_addendum_document import UNSUPPORTED, render_page
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_document import CATEGORY, sign
from reports.tests.test_amendment_release import review
from reports.tests.test_call_history import recording, voiding
from reports.tests.test_render import content as original
from reports.tests.test_render import page_texts
from reports.tests.test_report_call_log import opened
from reports.tests.test_report_call_log import place as place

AFTER = CallLogPlacement.AFTER_DIAGNOSES
BEFORE = CallLogPlacement.BEFORE_SIGNATURE
PLACEMENTS = (AFTER, BEFORE)
FIRST_MESSAGE = "Shared the first synthetic finding."
SECOND_MESSAGE = "Shared the later synthetic finding."
FIRST_TIME = "2026-11-01T01:15:24.123456-04:00"
SECOND_TIME = "2026-11-01T01:15:24.123456-05:00"
HISTORICAL_TIME = "1970-01-02T11:15:30.234567-00:44:30"
HISTORICAL_DISPLAY = "1970-01-02 11:15:30.234567 (UTC-00:44:30)"
FIRST_DISPLAY = "2026-11-01 01:15:24.123456 (UTC-04:00)"
SECOND_DISPLAY = "2026-11-01 01:15:24.123456 (UTC-05:00)"
SPEAKER = "Dr. Zzappel"
RECIPIENT = "Dr. Qqexample"
LOG = 'id="report-call-log-heading"'


def section(placement, message=FIRST_MESSAGE):
    return {
        "placement": placement,
        "entries": [
            {
                "occurred_at": FIRST_TIME,
                "method": "phone",
                "speaker_name": SPEAKER,
                "recipient_name": RECIPIENT,
                "message": message,
                "read_back": True,
            }
        ],
    }


def issues(placement):
    first = original(text="Earlier synthetic diagnosis.")
    first["call_log"] = section(placement)
    second = sign(
        content.addendum(
            first,
            sequence=2,
            text="Synthetic addendum.",
            call_log=section(placement, SECOND_MESSAGE),
        )
    )
    corrected = content.shared_fields(first)
    third = sign(
        content.amendment(
            second,
            source=first,
            sequence=3,
            corrected=corrected,
            category=CATEGORY,
            reason="Correct the invented case history.",
            changes=["Clinical history"],
            call_log=section(placement, SECOND_MESSAGE),
        )
    )
    return first, second, third


@pytest.mark.parametrize("placement", PLACEMENTS)
@pytest.mark.parametrize("html", [render.render_html, render_page], ids=["print", "staff"])
def test_a_call_log_appears_once_at_its_issues_placement(html, placement, settings):
    settings.TIME_ZONE = "Pacific/Auckland"
    for document in issues(placement):
        assert_placement(html(document), LOG, document, placement)


def assert_placement(shown, log_marker, document, placement):
    kind = document["version"]["kind"]
    assert shown.count(log_marker) == 1
    assert shown.count(FIRST_MESSAGE if kind == "original" else SECOND_MESSAGE) == 1
    assert (FIRST_MESSAGE in shown) is (kind == "original")
    assert shown.count(FIRST_DISPLAY) == 1
    if placement == AFTER:
        before, after = "Earlier synthetic diagnosis.", "Microscopic description"
    elif kind == "addendum":
        before, after = "Synthetic addendum.", document["signature"]["signer"]["name"]
    else:
        before, after = "Enlarging lesion.", document["signature"]["signer"]["name"]
    assert shown.index(before) < shown.index(log_marker) < shown.index(after)


@pytest.mark.parametrize("html", [render.render_html, render_page], ids=["print", "staff"])
def test_frozen_entries_are_escaped_and_use_their_recorded_times(html):
    markup = '<img src="https://example.invalid/call.png"><strong>Invented text</strong>'
    document = original()
    document["call_log"] = section(AFTER, message=markup)
    entries = document["call_log"]["entries"]
    entries.append(
        entries[0]
        | {"occurred_at": SECOND_TIME, "method": "in_person", "message": "A  B", "read_back": False}
    )
    entries.insert(0, entries[0] | {"occurred_at": HISTORICAL_TIME, "message": "Earlier note."})
    original_document = content.canonical(document)
    shown = html(document)
    assert content.canonical(document) == original_document
    assert markup not in shown and 'src="https://example.invalid/call.png"' not in shown
    assert escape(markup) in shown
    assert (
        '<time datetime="2026-11-01T01:15:24.123-04:00" '
        f'data-vr-exact-instant="{FIRST_TIME}">{FIRST_DISPLAY}</time>'
    ) in shown
    assert (
        '<time datetime="2026-11-01T01:15:24.123-05:00" '
        f'data-vr-exact-instant="{SECOND_TIME}">{SECOND_DISPLAY}</time>'
    ) in shown
    assert (
        '<time datetime="1970-01-02T12:00:00.234+00:00" '
        f'data-vr-exact-instant="{HISTORICAL_TIME}">{HISTORICAL_DISPLAY}</time>'
    ) in shown
    assert shown.index(FIRST_DISPLAY) < shown.index(SECOND_DISPLAY)
    assert "Phone" in shown and "In person" in shown
    assert ">Yes</dd>" in shown and ">No</dd>" in shown
    assert ">A  B</dd>" in shown


@pytest.mark.parametrize(
    ("field", "label"),
    [
        ("speaker_name", "the call log's speaker name"),
        ("recipient_name", "the call log's recipient name"),
        ("message", "the call log's communicated text"),
    ],
)
def test_unprintable_text_names_only_the_field(renderer, monkeypatch, caplog, field, label):
    def never_render(html):
        pytest.fail("An unsupported glyph reached the renderer.")

    monkeypatch.setattr(render, "render_document", never_render)
    document = original()
    document["call_log"] = section(AFTER)
    secret = f"Synthetic protected entry {UNSUPPORTED}"
    document["call_log"]["entries"][0][field] = secret
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(document)
    assert refused.value.fields == (label,)
    assert secret not in str(refused.value) and secret not in caplog.text


def poppler(data, flag):
    return subprocess.check_output([poppler_program("pdftotext"), flag, "-", "-"], input=data)


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_each_pdf_places_the_current_call_log_once(renderer, placement):
    for document in issues(placement):
        text = poppler(render.render_pdf(document), "-layout").decode()
        assert_placement(text, "Call log", document, placement)


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_long_composed_call_text_and_spacing_fit_and_keep_the_report_closing(renderer, placement):
    document = issues(placement)[2]
    message = (
        "A SpaceMarker\nA  SpaceMarker\nA      SpaceMarker\nA\tSpaceMarker\n"
        + "E\u0301chantillon, Δείγμα, Образец.\n" * 100
        + "Ж" * 800
        + "\nFinal communication marker."
    )
    assert len(message) <= MESSAGE_LIMIT
    document["call_log"] = section(placement, message)
    document["call_log"]["entries"][0]["recipient_name"] = "Ł" * 280 + "RecipientEnd"
    before = content.canonical(document)
    pages = page_texts(pdf.layout(render.render_html(render.composed(document))))
    data = render.render_pdf(document)
    text = poppler(data, "-layout").decode()
    assert "Final communication marker." in text
    assert text.count("Échantillon, Δείγμα, Образец.") == 100
    assert text.count("Ж") == 800
    assert "Ł" * 280 + "RecipientEnd" in "".join(text.split())
    assert text.count("Call log") == 1 and text.count("End of report") == 1
    assert FIRST_DISPLAY in text
    assert len(pages) >= 3
    for number, page in enumerate(pages, 1):
        assert "Case S26-000123 · Report S26-000123-R3" in page
        assert f"Page {number} of {len(pages)}" in page
    assert "Amendment signed by Example Signer 3" in pages[-1]
    assert "End of report S26-000123-R3" in pages[-1]
    assert content.canonical(document) == before

    bounds = ElementTree.fromstring(poppler(data, "-bbox"))
    margin = 16 * 72 / 25.4  # 16 mm report margins, expressed in PDF points.
    positions = []
    for page in bounds.findall(".//{*}page"):
        width, height = float(page.get("width")), float(page.get("height"))
        for word in page.findall(".//{*}word"):
            left, right = float(word.get("xMin")), float(word.get("xMax"))
            top, bottom = float(word.get("yMin")), float(word.get("yMax"))
            assert margin - 0.5 <= left <= right <= width - margin + 0.5
            assert 0 <= top <= bottom <= height + 0.5
            if word.text == "SpaceMarker":
                positions.append(left)
    single, double, six, tab = positions
    assert double > single and tab > double
    assert six - single == pytest.approx(5 * (double - single), abs=0.25)


@pytest.mark.django_db
def test_a_login_stays_in_staff_history_and_never_becomes_the_printed_speaker(
    drafted, signer, supervisor, accessioner, make_user, place, renderer
):
    place(AFTER)
    speaker = make_user("exampleoperator42", "billing")
    recipient = person(drafted.client, RECIPIENT)
    call = calls.record_call(**recording(accessioner, drafted, recipient, speaker_id=speaker.pk))
    assert not call.speaker_has_name and call.speaker_name == speaker.username
    preview = preview_content(signer, drafted.pk)
    section = preview.content["call_log"]
    assert section["entries"][0]["speaker_name"] == "Laboratory staff member"
    assert speaker.username not in content.canonical(preview.content)

    speaker.last_name = SPEAKER
    speaker.save(update_fields=["last_name"])
    _, (row,) = call_history(signer, drafted.pk)
    assert row["speaker_id"] == speaker.pk and row["speaker_name"] == speaker.username
    assert (
        row["recorded_by_id"] == accessioner.pk and row["recorded_by_name"] == accessioner.username
    )
    signed = issue(signer, drafted, seen=preview.seen)
    frozen = version_content(supervisor, signed.number)
    assert frozen["call_log"] == section
    printed = poppler(version_pdf(supervisor, signed.number)[1], "-layout").decode()
    assert "Laboratory staff member" in printed
    for value in (speaker.username, SPEAKER):
        assert value not in content.canonical(frozen) and value not in printed


@pytest.mark.django_db
def test_a_later_addendum_attributes_unchanged_findings_after_a_call_log_only_amendment(
    client, drafted, signer, supervisor, accessioner, place, renderer
):
    place(AFTER)
    recipient = person(drafted.client, "Dr. Qqexampel")
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    first = issue(signer, drafted)
    second = addendum(signer, drafted, first)
    frozen = {
        version.number: (
            version_content(supervisor, version.number),
            version_pdf(supervisor, version.number)[1],
        )
        for version in (first, second)
    }
    before, earlier_pdf = frozen[second.number]
    assert recipient.name in poppler(earlier_pdf, "-layout").decode()

    def correct_name(prior, name):
        contact = update_contact(
            actor=supervisor,
            contact_id=prior.contact_id,
            expected_revision=prior.recipient_revision,
            reason="Correct the spelling.",
            name=name,
        )
        return calls.record_call(**recording(accessioner, drafted, contact, prior=prior))

    change = correct_name(call, "Dr. Qqexemplar")
    amendments.save_amendment(**opened(signer, drafted, second))
    stale = review(signer, drafted, second)
    correct_name(change, RECIPIENT)
    with pytest.raises(ValidationError) as refused:
        amendment(signer, drafted, second, seen=stale.seen)
    assert refused.value.code == "changed"
    current = review(signer, drafted, second)
    assert current.changes == (PRINTED_CALL_LOG,)
    assert current.call_log["entries"][0]["recipient_name"] == RECIPIENT
    third = amendment(signer, drafted, second, seen=current.seen)
    after = version_content(supervisor, third.number)
    assert third.sequence == 3 and third.replaces_number == second.number
    assert content.shared_fields(after) == content.shared_fields(frozen[first.number][0])
    assert after["call_log"]["entries"] == [
        before["call_log"]["entries"][0] | {"recipient_name": RECIPIENT}
    ]
    amended_pdf = version_pdf(supervisor, third.number)[1]
    frozen[third.number] = after, amended_pdf
    printed = poppler(amended_pdf, "-layout").decode()
    assert (
        RECIPIENT in printed
        and recipient.name not in printed
        and change.recipient_name not in printed
    )

    client.force_login(signer)
    original = client.get(reverse("reports:version", args=[first.number]))
    assert original.context["version"].replaced_by_number is None
    latest = reverse("reports:version", args=[third.number])
    link = f'<a href="{latest}">{third.number}</a>'
    assert (
        f"This version still stands. Read the latest shared findings in {link}."
        in original.content.decode()
    )
    for route in ("cases:detail", "signout:case"):
        page = client.get(reverse(route, args=[drafted.pk]))
        assert f"Read {link} for the current shared findings." in page.content.decode()

    fourth = addendum(signer, drafted, first, text="Further synthetic observations.")
    document = version_content(supervisor, fourth.number)
    assert fourth.sequence == 4
    assert document["addition"]["target"] == first.number
    assert document["addition"]["original"] == {
        "version": after["version"],
        "signature": after["signature"],
    }
    assert content.shared_fields(document) == content.shared_fields(after)
    assert document["call_log"] == after["call_log"]

    client.force_login(supervisor)
    staff = client.get(reverse("reports:version", args=[fourth.number]))
    assert staff.status_code == 200 and "no-store" in staff["Cache-Control"]
    printed = poppler(version_pdf(supervisor, fourth.number)[1], "-layout").decode()
    for shown in (staff.content.decode(), " ".join(printed.split())):
        assert f"Addendum to {first.number}" in shown
        assert f"Amended report {third.number}" in shown
        assert "The findings below come from this amended report." in shown
        assert "The corrected findings below" not in shown
        assert "Further synthetic observations." in shown
        assert RECIPIENT in shown and recipient.name not in shown

    for number, (earlier_content, earlier_bytes) in frozen.items():
        assert version_content(supervisor, number) == earlier_content
        assert version_pdf(supervisor, number)[1] == earlier_bytes


@pytest.mark.django_db
def test_a_removed_call_is_absent_from_new_issues_and_old_issues_keep_their_document(
    client, drafted, signer, supervisor, viewer_signer, make_user, other_clinic, renderer
):
    admin = make_user("call-log-admin", "admin")
    recipient = person(drafted.client, RECIPIENT)
    save_call_log_placement(actor=admin, placement=AFTER, reason="Print the synthetic call log.")
    recorded = calls.record_call(**recording(signer, drafted, recipient, message=FIRST_MESSAGE))
    first = issue(signer, drafted)
    pdf_url = reverse("portal:download", args=[first.number])
    first_staff = reverse("reports:version", args=[first.number])
    first_bytes = version_pdf(supervisor, first.number)[1]
    first_call_log = version_content(supervisor, first.number)["call_log"]
    assert FIRST_MESSAGE in poppler(first_bytes, "-layout").decode()

    calls.void_call(**voiding(signer, recorded))
    second = addendum(signer, drafted, first)
    third = amendment(viewer_signer, drafted, second)
    assert version_pdf(supervisor, first.number)[1] == first_bytes
    assert version_content(supervisor, first.number)["call_log"] == first_call_log
    for version in (second, third):
        assert "call_log" not in version_content(supervisor, version.number)
        printed = poppler(version_pdf(supervisor, version.number)[1], "-layout").decode()
        assert FIRST_MESSAGE not in printed and "Call log" not in printed

    client.force_login(signer)
    metadata = client.get(first_staff)
    assert metadata.status_code == 200 and FIRST_MESSAGE not in metadata.content.decode()
    assert RECIPIENT not in metadata.content.decode()
    client.force_login(supervisor)
    staff = client.get(first_staff)
    assert staff.status_code == 200 and "no-store" in staff["Cache-Control"]
    assert all(value in staff.content.decode() for value in (LOG, RECIPIENT, FIRST_MESSAGE))
    assert recipient.email not in staff.content.decode()
    assert recipient.email not in poppler(first_bytes, "-layout").decode()

    reader = make_user("call-log-portal", client=drafted.client)
    PortalAccess.objects.create(user=reader, client=drafted.client, whole_organization=True)
    client.force_login(reader)
    portal = client.get(reverse("portal:case", args=[drafted.pk]))
    assert portal.status_code == 200 and FIRST_MESSAGE not in portal.content.decode()
    assert RECIPIENT not in portal.content.decode()
    granted = client.get(pdf_url)
    assert granted.status_code == 200 and "no-store" in granted["Cache-Control"]
    assert granted.content == first_bytes

    unrelated = make_user("unrelated-call-log-portal", client=other_clinic)
    PortalAccess.objects.create(user=unrelated, client=other_clinic, whole_organization=True)
    client.force_login(unrelated)
    denied = client.get(pdf_url)
    assert denied.status_code == 404 and FIRST_MESSAGE not in denied.content.decode()
