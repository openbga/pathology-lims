"""Signed send-out summaries in the workspace and in the stored PDF. Invented data only."""

import re
from copy import deepcopy
from xml.etree import ElementTree

import pytest
from django.urls import reverse
from django.utils.html import escape

from core import signoffs
from referrals import sources
from referrals.dispatch_models import TEST_MAX
from referrals.models import LaboratoryRevision
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake
from reports import content, render
from reports.models import ADDENDUM_TEXT_MAX, REFERRAL_SUMMARY
from reports.selectors import version_content, version_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import grant_sign_out
from reports.tests.conftest import sign as issue_original
from reports.tests.test_addendum_document import UNSUPPORTED, addendum_document, render_page
from reports.tests.test_amendment_document import amended, poppler, shared, sign
from reports.tests.test_marker_documents import text_of
from reports.tests.test_referral_release import correct, issue, place
from reports.tests.test_referral_release import outside as outside
from reports.tests.test_referral_release import sent as sent
from reports.tests.test_render import content as original

PLACES = [
    {"name": "Example Upper Annex", "address": "5  Example Rise\nUpper Ward\nExampleland"},
    {"name": "Example Lower Annex", "address": "6 Example Square\nLower Ward\nSampleland"},
]
TEST = "Example  study\nA / 05"
SUMMARY = "Local draft marker one.\nSecond  local line."


def original_document():
    first = original(text="Example earlier diagnosis.")
    first["case"]["clinical_history"] = "Example history."
    first["diagnoses"][0]["microscopic"] = ""
    return first


def document(*, test=TEST, locations=PLACES, summary=SUMMARY):
    return sign(
        content.addendum(
            original_document(),
            sequence=2,
            text=summary,
            referral={"test": test, "locations": deepcopy(locations)},
        )
    )


def amended_document():
    added = document()
    first = original_document()
    replacement = {
        "test": "Replacement example test",
        "locations": [{"name": "Replacement location", "address": "2 Example Way\nExampleland"}],
        "summary": "Replacement local wording.",
        "withdrawn": True,
    }
    corrected = {**shared(first), "amendment": {"referral": replacement}}
    return amended(added, first, 3, corrected, [REFERRAL_SUMMARY], "Example correction.")


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_legacy_and_regular_addenda_and_escaped_send_out_values(html, settings):
    settings.TIME_ZONE = "Asia/Kolkata"
    legacy_addendum = addendum_document(
        original_document(), text="Example added wording.", results="Example further wording."
    )
    for legacy in (original_document(), legacy_addendum):
        shown = html(legacy)
        assert "Local send-out summary" not in shown and "Performing laboratory" not in shown
    shown = html(legacy_addendum)
    assert "Addendum text" in shown and "Further-work results" in shown

    markup = '<img src="https://example.invalid/send-out">'
    added = document(test=markup, locations=[{"name": markup, "address": markup}], summary=markup)
    added["addition"]["referral"]["outside_number"] = "Private overlooked number"
    added["addition"]["referral"]["locations"][0]["revision"] = "Private overlooked revision"
    before = content.canonical(added)
    shown = html(added)
    assert markup not in shown and shown.count(escape(markup)) == 4
    assert "Private overlooked" not in shown and "Further-work results" not in shown
    assert "Local send-out summary" in shown and "Addendum text" not in shown
    assert content.canonical(added) == before
    assert "Private overlooked" not in str(render.presentation(added))

    replacement = amended_document()
    shown = html(replacement)
    text = text_of(shown)
    for value in (
        "Corrected send-out summary",
        "Replacement local wording.",
        "Withdrawn",
        "Example Signer 3",
    ):
        assert value in text
    assert "Current send-out summary" not in text
    assert 'datetime="2026-04-03T13:15:00.000+00:00"' in shown
    assert 'data-vr-exact-instant="2026-04-03T13:15:00.000000+00:00"' in shown
    assert "2026-04-03 13:15:00.000000 (UTC+00:00)" in text


@pytest.mark.parametrize(
    ("version", "path", "label"),
    [
        ("added", ("referral", "test"), "the send-out test"),
        ("added", ("referral", "locations", 1, "name"), "the performing laboratory's name"),
        ("added", ("referral", "locations", 1, "address"), "the performing laboratory's address"),
        ("added", ("text",), "the local send-out summary"),
        ("corrected", ("referral", "test"), "the send-out test"),
        ("corrected", ("referral", "locations", 0, "name"), "the performing laboratory's name"),
        (
            "corrected",
            ("referral", "locations", 0, "address"),
            "the performing laboratory's address",
        ),
        ("corrected", ("referral", "summary"), "the local send-out summary"),
        ("corrected", ("referral", "corrected_in"), "the correcting report number"),
        ("corrected", ("referral", "recorder"), "the send-out summary corrector's name"),
        (
            "corrected",
            ("preserved", "referral", "locations", 1, "address"),
            "the performing laboratory's address",
        ),
        ("corrected", ("preserved", "text"), "the local send-out summary"),
    ],
)
def test_unprintable_send_out_fields_report_only_the_field_name(monkeypatch, version, path, label):
    def never(html):
        pytest.fail("An unprintable send-out field reached the renderer.")

    monkeypatch.setattr(render, "render_document", never)
    report = document() if version == "added" else amended_document()
    field = report["addition" if version == "added" else "amendment"]
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = f"Private {UNSUPPORTED} detail"
    with pytest.raises(render.Unprintable) as error:
        render.render_pdf(report)
    assert error.value.fields == (label,)
    assert "Private" not in str(error.value)


def test_pdf_wraps_long_send_out_text_and_keeps_every_line_inside_its_pages(renderer):
    name = "Ra" * (LaboratoryRevision._meta.get_field("name").max_length // 2)
    address_limit = LaboratoryRevision._meta.get_field("address").max_length
    address_line = "3  Example Rise"
    last_line = "End of Exampleland"
    address = "\n".join(
        (
            address_line,
            "Ab" * ((address_limit - len(address_line) - len(last_line) - 2) // 2),
            last_line,
        )
    )
    test = "Tx" * (TEST_MAX // 2)
    # Fixed-length words at the beginning, middle and end make loss on an overflow page visible.
    summary = " ".join(f"synth{index:04d}X" for index in range(ADDENDUM_TEXT_MAX // 11))
    assert len(address) >= address_limit - 1 and len(summary) >= ADDENDUM_TEXT_MAX - 11
    report = document(test=test, locations=[{"name": name, "address": address}], summary=summary)
    data = render.render_pdf(report)
    raw = poppler(data, "-raw").decode()
    number = report["version"]["number"]
    body = "\n".join(
        line
        for line in raw.splitlines()
        if not (line.endswith(f"· Report {number}") or re.fullmatch(r"Page \d+ of \d+", line))
    )
    stripped = "".join(body.split())
    for value in (test, name, address, summary):
        assert "".join(value.split()) in stripped
    assert re.findall(r"synth\d{4}X", body) == summary.split()
    assert body.rstrip().endswith(f"End of report {number}")
    pages = ElementTree.fromstring(poppler(data, "-bbox")).findall(".//{*}page")
    assert len(pages) > 1
    margin = 16 * 72 / 25.4
    for page in pages:
        width, height = float(page.get("width")), float(page.get("height"))
        for word in page.findall(".//{*}word"):
            assert margin - 0.5 <= float(word.get("xMin")) <= float(word.get("xMax"))
            assert float(word.get("xMax")) <= width - margin + 0.5
            assert 0 <= float(word.get("yMin")) <= float(word.get("yMax")) <= height + 0.5


def test_pdf_keeps_the_test_address_and_summary_lines_and_spacing(renderer):
    def spaced(word):
        return f"A {word}\nA  {word}\nA      {word}"

    report = document(
        test=spaced("TestValue"),
        locations=[{"name": "Example laboratory", "address": spaced("AddressValue")}],
        summary=spaced("SummaryValue"),
    )
    words = ElementTree.fromstring(poppler(render.render_pdf(report), "-bbox")).findall(
        ".//{*}word"
    )
    for value in ("TestValue", "AddressValue", "SummaryValue"):
        matches = sorted(
            (word for word in words if word.text == value),
            key=lambda word: float(word.get("yMin")),
        )
        one, two, six = [float(word.get("xMin")) for word in matches]
        assert two > one
        assert six - one == pytest.approx(5 * (two - one), abs=0.25)


def assert_pdf_correction_time(pdf, printed, instant):
    label = f"Corrected at {instant}"
    layout = " ".join(poppler(pdf, "-layout").decode().split())
    assert f"{label} (UTC+00:00)" in layout
    # Poppler's raw extraction can omit the space on either side of the time: before the UTC
    # offset, and after a date that ends in 7, where kerning narrows it.
    day, time = instant.split(" ")
    assert re.search(rf"Corrected at {day} ?{re.escape(time)} ?\(UTC\+00:00\)", printed)


@pytest.mark.parametrize(
    "instant",
    [
        f"2026-12-13 02:29:48.{micros:06d}"
        for micros in (0, 1, 10, 100, 1_000, 10_000, 100_000, 996_957, 999_999)
    ]
    + ["2026-12-07 02:29:48.000001", "2026-12-17 23:04:40.981143", "2026-12-27 10:04:40.042943"],
)
def test_pdf_prints_the_corrector_source_and_exact_utc_instant(renderer, instant):
    report = amended_document()
    recorded_at = f"{instant.replace(' ', 'T')}+00:00"
    report["amendment"]["referral"]["recorded_at"] = recorded_at

    html = render.render_html(report)
    assert f'data-vr-exact-instant="{recorded_at}"' in html
    assert f"Corrected at {instant} (UTC+00:00)" in text_of(html)
    pdf = render.render_pdf(report)
    printed = " ".join(poppler(pdf, "-raw").decode().split())
    assert f"Source report {report['amendment']['source']}" in printed
    assert "Performing laboratory Replacement location" in printed
    assert f"Corrected in {report['version']['number']}" in printed
    assert "Corrected by Example Signer 3" in printed
    assert_pdf_correction_time(pdf, printed, instant)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "amend_before_correction", [False, True], ids=["corrected-in-r3", "unchanged-amendment-first"]
)
def test_issued_corrected_withdrawn_and_carried_documents_keep_their_attribution(
    renderer,
    sent,
    outside,
    client,
    make_user,
    supervisor,
    signer,
    viewer_signer,
    amend_before_correction,
):
    case = sent.case
    other_place = place(supervisor)
    first = issue_original(signer, case)
    source = sources.upload(
        **intake(supervisor, sent, laboratory_revision_ids=[other_place.pk, outside.pk])
    )
    added = issue(viewer_signer, case, first, source, text=SUMMARY)
    original_pdf = version_pdf(supervisor, added.number)[1]
    original_names = (other_place.name, outside.name)
    corrector = grant_sign_out(make_user("send-out-document-corrector", "pathologist", grant=True))

    versions = [(added, None, None, "Addendum to")]
    target = added
    if amend_before_correction:
        target = amendment(signer, case, added, values=[("site:A", "First example site revision")])
        versions.append((target, None, None, "Unchanged addendum"))

    second_place = place_for_replacement(supervisor)
    replacement_number = "Private replacement number"
    replacement_reason = "Private source replacement wording."
    sources.upload(
        **intake(
            supervisor,
            sent,
            SECOND,
            laboratory_revision_ids=[second_place.pk],
            report_number=replacement_number,
            reason=replacement_reason,
        )
    )
    corrected = correct(corrector, case, target, summary="Example correction wording.")
    corrected_pdf = version_pdf(supervisor, corrected.number)[1]
    withdraw = action(supervisor, sent)
    sources.withdraw(**withdraw)
    withdrawn = correct(corrector, case, corrected, summary="Example withdrawal wording.")
    carried = amendment(signer, case, withdrawn, values=[("site:A", "Later example site revision")])

    versions.extend(
        (
            (corrected, "Example correction wording.", corrected, "Historical addendum"),
            (withdrawn, "Example withdrawal wording.", withdrawn, "Historical addendum"),
            (carried, "Example withdrawal wording.", withdrawn, "Historical addendum"),
        )
    )
    client.force_login(viewer_signer)
    for version, summary, attributing, old_heading in versions:
        frozen = version_content(supervisor, version.number)
        pdf = version_pdf(supervisor, version.number)[1]
        response = client.get(reverse("reports:version", args=[version.number]))
        assert response.status_code == 200
        markup = response.content.decode()
        html = text_of(markup)
        assert ('id="report-referral-heading"' in markup) is bool(summary)
        addendum_panel = markup.split('aria-labelledby="report-addendum-heading">', 1)[1].split(
            "</section>", 1
        )[0]
        assert "<dt>Corrected in</dt>" not in addendum_panel
        raw_pdf = poppler(pdf, "-raw").decode()
        printed = " ".join(raw_pdf.split())
        if not summary:
            assert "Corrected in" not in raw_pdf
        if version == corrected:
            assert response.context["version"].replaced_by_number == withdrawn.number
            assert pdf == corrected_pdf
        for text in (html, printed):
            assert "Current send-out summary" not in text
            assert text.count(" ".join(SUMMARY.split())) == 1
            assert text.index(original_names[0]) < text.index(original_names[1])
            assert f"{old_heading} {first.number if version == added else added.number}" in text
            assert signoffs.name_of(viewer_signer) in text
            for private in (
                NUMBER.strip(),
                NAME,
                replacement_number,
                replacement_reason,
                withdraw["reason"],
            ):
                assert private not in text
            if summary:
                assert text.count(summary) == 1
                assert text.index("Corrected send-out summary") < text.index(summary)
                assert text.index(summary) < text.index(old_heading)
                assert second_place.name in text
                assert f"Corrected in {attributing.number}" in text
                assert f"Corrected by {signoffs.name_of(corrector)}" in text
                assert ("Outside report Withdrawn" in text) is (attributing == withdrawn)
            else:
                assert "Corrected send-out summary" not in text

        if summary:
            instant = f"{attributing.signed_at:%Y-%m-%d %H:%M:%S.%f}"
            assert f"Corrected at {instant} (UTC+00:00)" in html
            assert_pdf_correction_time(pdf, printed, instant)

        for revision in (other_place, outside) + ((second_place,) if summary else ()):
            for line in revision.address.splitlines():
                assert line in raw_pdf
        if version == carried:
            assert f'data-vr-exact-instant="{content.iso_instant(withdrawn.signed_at)}"' in markup
            assert f"Replaces {withdrawn.number}" in html
            assert frozen["signature"]["signer"]["name"] == signoffs.name_of(signer)
    assert version_pdf(supervisor, added.number)[1] == original_pdf


def place_for_replacement(user):
    from custody.tests.helpers import location
    from referrals import directory

    custody_place = location(user, "REPLACEMENT", "external")
    return directory.create_laboratory(
        actor=user,
        code="REPLACEMENT",
        name="Example replacement annex",
        address="New Example Way\nExample District\nExampleland",
        location_revision_id=custody_place.revisions.get().pk,
    ).revisions.get()
