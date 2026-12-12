"""Frozen marker sections in the staff document and the signed file. Invented data only."""

from xml.etree import ElementTree

import pytest
from django.urls import reverse
from django.utils.html import escape, strip_tags

from access_review import activity
from access_review.tests.conftest import review_grant as review_grant
from access_review.tests.conftest import viewer as viewer
from clients.models import ClientSite
from core import signoffs
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports import content, painted, proof, render
from reports.selectors import version_content, version_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.further_addenda import issue
from reports.tests.test_addendum_document import render_page
from reports.tests.test_amendment_document import poppler
from reports.tests.test_call_log_document import AFTER, BEFORE, issues, section
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link
from reports.tests.test_marker_issuance import REVISED, VALUES, completed, record
from reports.tests.test_marker_issuance import choice as choice
from reports.tests.test_marker_issuance import ready as ready
from reports.tests.test_marker_issuance import stain as stain
from reports.tests.test_render import content as original


def sample(**changes):
    return {
        "part": "A",
        "kind": "ish",
        "output": "S26-000123-A1-3",
        "name": "Example marker",
        "code": "EX2",
        "revision": 3,
        "choice": {"name": "Example choice", "code": "EX3", "revision": 4},
        "recorder": "Example Recorder",
        "recorded_at": "2026-03-09T11:15:13.000456+00:00",
        **VALUES,
        **changes,
    }


def text_of(html):
    return " ".join(strip_tags(html.replace("><", "> <")).split())


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_only_frozen_fields_display_and_old_issues_omit_the_section(html, settings):
    settings.TIME_ZONE = "Asia/Kolkata"
    for document in issues(AFTER):
        assert "report-markers" not in html(document)
        assert "marker" not in " ".join(label for label, _ in render.printed_fields(document))
    body = original()
    markup = '<img src="https://example.invalid/marker">'
    row = sample(narrative=markup, supplier="Internal detail")
    body["markers"] = [row]
    before = content.canonical(body)
    shown = html(body)
    assert markup not in shown and escape(markup) in shown and "Internal detail" not in shown
    assert 'datetime="2026-03-09T11:15:13.000+00:00"' in shown
    assert f'data-vr-exact-instant="{row["recorded_at"]}"' in shown
    text = text_of(shown)
    for value in (
        "Part A · ISH · Output S26-000123-A1-3",
        "Example marker (EX2, revision 3)",
        "Example choice (EX3, revision 4)",
        "Recorded by Example Recorder",
        "Recorded at 2026-03-09 11:15:13.000456 (UTC+00:00)",
        "Intensity +0.00 example units",
        "Proportion -0012.340000 other units",
    ):
        assert value in text
    assert content.canonical(body) == before
    body["markers"] = [
        sample(choice=None, intensity="", intensity_unit="", proportion="", proportion_unit="")
    ]
    text = text_of(html(body))
    assert VALUES["narrative"] in text
    for empty in ("Result from list", "Intensity", "Proportion", "Corrected by"):
        assert empty not in text


@pytest.mark.parametrize(
    ("leaf", "label"),
    [
        ("part", "output"),
        ("kind", "output"),
        ("output", "output"),
        ("code", "name or code"),
        ("name", "name or code"),
        ("choice.name", "result from the list"),
        ("choice.code", "result from the list"),
        ("narrative", "result text"),
        ("intensity", "intensity or unit"),
        ("intensity_unit", "intensity or unit"),
        ("proportion", "proportion or unit"),
        ("proportion_unit", "proportion or unit"),
        ("recorder", "recorder's name"),
    ],
)
def test_refuse_unprintable_marker_fields_without_echoing_text(monkeypatch, leaf, label):
    def never(html):
        pytest.fail("A control character reached the renderer.")

    monkeypatch.setattr(render, "render_document", never)
    first, second, third = issues(BEFORE)
    for document, owner in (
        (first, first),
        (second, second["addition"]),
        (third, third["amendment"]["preserved"]),
        (third, third["amendment"]),
    ):
        row = sample()
        owner["markers"] = [row]
        target = row["choice"] if leaf.startswith("choice.") else row
        target[leaf.split(".")[-1]] = "Private\x1fvalue"
        with pytest.raises(render.Unprintable) as error:
            render.render_pdf(document)
        assert error.value.fields == (f"the marker {label}",)
        assert "Private" not in str(error.value)
        del owner["markers"]


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_a_call_log_before_signature_stays_with_the_issue_that_prints_it(html):
    _, added, amended = issues(BEFORE)
    row = sample(output="S26-000123-FWORK-1-1")
    added["addition"]["markers"] = [row]
    amended["amendment"]["preserved"]["markers"] = [row]
    correction = row | {
        "narrative": REVISED,
        "corrected_in": amended["version"]["number"],
        "recorder": amended["signature"]["signer"]["name"],
        "recorded_at": "2026-04-03T13:15:00.000000+00:00",
    }
    amended["amendment"]["markers"] = [correction]
    text = text_of(html(added))
    assert text.index(VALUES["narrative"]) < text.index("Call log") < text.index("Addendum signed")
    text = text_of(html(amended))
    assert text.index("Addendum signed") < text.index(REVISED) < text.index("Call log")
    assert text.count("Call log") == 1 and text.index("Call log") < text.index("Amendment signed")
    correction["corrected_in"] = "Private\x1fnumber"
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(amended)
    assert refused.value.fields == ("the correcting report number",)
    assert "Private" not in str(refused.value)


def test_real_marker_pages_preserve_long_lines_exact_values_and_painted_letters(renderer):
    body = original()
    body["call_log"] = section(AFTER)
    line = "Ħəlena -> E\u0301chantillon"
    body["markers"] = [
        sample(narrative=line + "\n" + "Ж" * 3900 + "\nLast example line."),
        sample(output="S26-000123-A1-4", choice=None, narrative="Another example."),
    ]
    before = content.canonical(body)
    pdf = render.render_pdf(body)
    assert content.canonical(body) == before
    pages = poppler(pdf, "-layout").decode().rstrip("\f").split("\f")
    assert len(pages) >= 3
    for number, page in enumerate(pages, 1):
        assert f"Page {number} of {len(pages)}" in page and "S26-000123-R1" in page
    assert "Signed out by Avery Example" in pages[-1] and "End of report" in pages[-1]
    text = "\n".join(pages)
    assert text.count("Ж") == 3900
    assert text.index("Call log") < text.index("Marker results") < text.index("Last example line.")
    assert text.index("Last example line.") < text.index("Another example.")
    assert "+0.00 example units" in text and "-0012.340000 other units" in text
    assert render.composed(line) in text
    assert any(
        proof._painted_as(row, render.composed(line), 400) for row in painted.painted_lines(pdf)
    )
    margin = 16 * 72 / 25.4
    for page in ElementTree.fromstring(poppler(pdf, "-bbox")).findall(".//{*}page"):
        width, height = float(page.get("width")), float(page.get("height"))
        for word in page.findall(".//{*}word"):
            assert margin - 0.5 <= float(word.get("xMin")) <= float(word.get("xMax"))
            assert float(word.get("xMax")) <= width - margin + 0.5
            assert 0 <= float(word.get("yMin")) <= float(word.get("yMax")) <= height + 0.5


@pytest.mark.django_db
def test_replacements_preserve_original_and_correcting_signatures_and_portal_bytes(
    renderer,
    client,
    ready,
    signer,
    viewer,
    viewer_signer,
    stain,
    choice,
    histotechnologist,
    accessioner,
    link,
    clinic,
    other_clinic,
    django_assert_num_queries,
):
    case, slide = ready
    add(accessioner, case, link)
    shared = record(signer, case, slide_id=slide.pk, choice_revision_id=choice.pk, **VALUES)
    first = sign(signer, case)
    selected = completed(signer, histotechnologist, case, first, stain)
    extra = "Original addition wording."
    record(viewer_signer, case, completion_id=selected.pk, narrative=extra)
    second = issue(signer, case, first, selected.pk)
    frozen = {v.number: version_pdf(viewer_signer, v.number)[1] for v in (first, second)}
    corrected = amendment(
        viewer_signer,
        case,
        second,
        values=[
            (f"marker:{shared.output}:intensity", "-0.000"),
            (f"marker:{selected.output}:narrative", REVISED),
        ],
    )
    fourth = amendment(signer, case, corrected)
    unrelated = amendment(signer, case, first, values=[("comment:A", "New example.")])
    for version in (first, second, corrected, fourth, unrelated):
        doc = version_content(viewer_signer, version.number)
        data = version_pdf(viewer_signer, version.number)[1]
        with django_assert_num_queries(0):
            staff = text_of(render_page(doc))
        printed = " ".join(poppler(data, "-layout").decode().split())
        for text in (staff, printed):
            assert shared.output in text and "Part A · IHC" in text
            assert "Example one (CHOICE1, revision 1)" in text
            assert "Example marker (EX01, revision 1)" in text
            for private in (stain.clone, stain.supplier, stain.protocol_note):
                assert private not in text
            has_extra = version not in (first, unrelated)
            changed = version not in (first, second)
            assert (selected.output in text) is has_extra
            assert (extra in text) is has_extra
            assert ("+0.00 example units" in text) is not changed
            assert ("-0.000 example units" in text) is changed
            assert (REVISED in text) is (changed and has_extra)
            if has_extra:
                assert text.index("Addendum marker results") < text.index(extra)
                assert text.index(extra) < text.index("Addendum signed")
                assert f"Recorded by {signoffs.name_of(viewer_signer)}" in text
            if changed:
                count = 2 if has_extra else 1
                at = corrected.signed_at
                assert text.count(f"Corrected in {corrected.number}") == count
                assert text.count(f"Corrected by {signoffs.name_of(viewer_signer)}") == count
                assert text.count(f"Corrected at {at:%Y-%m-%d %H:%M:%S.%f} (UTC+00:00)") == count
            if changed and has_extra:
                assert f"Unchanged addendum {second.number}" in text
                assert text.index("Addendum signed") < text.index(
                    "Corrected addendum marker results"
                )
                assert text.index(REVISED) < text.index("Amendment signed")
        if version in (first, second):
            assert data == frozen[version.number]

    url = reverse("portal:download", args=[fourth.number])
    expected = version_pdf(viewer_signer, fourth.number)[1]
    for user in (
        reader(clinic, "ordering-practice"),
        reader(other_clinic, "copy-practice", link.site),
    ):
        client.force_login(user)
        response = client.get(url)
        assert response.status_code == 200 and response.content == expected
        assert "no-store" in response["Cache-Control"]
        note = AccessRecord.objects.get(
            request_ref=response["X-Request-ID"],
            account=user,
            object_id=str(fourth.pk),
            object_type="reports.reportversion",
            kind=AccessKind.FILE,
            capacity=AccessCapacity.CLIENT,
        )
        # A signed version cannot move. Access review resolves it through the closed case.
        scope = {"patient": case.patient_id, "per_page": 10, "sort": "-time"}
        (shown,) = activity.rows(viewer, scope, keys=[f"read:{note.pk}"])
        assert shown["case_id"] == case.pk and shown["patient_id"] == case.patient_id
    other = ClientSite.objects.create(client=other_clinic, name="Unrelated office")
    client.force_login(reader(other_clinic, "unrelated-practice", other))
    assert client.get(url).status_code == 404
