"""Frozen amendments, protected staff documents and the actual printed pages. Invented data."""

import subprocess
from copy import deepcopy
from datetime import UTC, datetime
from xml.etree import ElementTree

import pytest
from django.template.loader import render_to_string
from django.utils.html import escape, strip_tags

from cases.tests import test_patient_merges
from reports import content, render
from reports.amendment_fields import correction
from reports.selectors import version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import IDENTIFIER_VALUE, poppler_program
from reports.tests.conftest import sign as sign_out
from reports.tests.test_addendum_document import UNSUPPORTED, addendum_document, render_page
from reports.tests.test_render import content as original

FORMER = ("Zzrenderfamily", "Qqrendergiven", "Medical record number", "Earlier issuer", "ZZ-77")
CURRENT = ("Zznewfamily", "Qqnewgiven", "Example number", "New issuer", "ZZ-88")
CATEGORY = {"id": 4, "revision": 2, "code": "DETAIL", "name": "Report detail"}
kept = test_patient_merges.duplicate


def shared(document):
    return deepcopy(
        {
            key: value
            for key, value in document.items()
            if key not in ("version", "signature", "amendment", "addition")
        }
    )


def sign(body):
    sequence = body["version"]["sequence"]
    return content.signed(
        body,
        signer_id=sequence + 7,
        signer_name=f"Example Signer {sequence}",
        signed_at=datetime(2026, 4, sequence, 13, 15, tzinfo=UTC),
    )


def amended(target, source, sequence, corrected, changes, reason):
    return sign(
        content.amendment(
            target,
            source=source,
            sequence=sequence,
            corrected=corrected,
            category=CATEGORY.copy(),
            reason=reason,
            changes=changes,
        )
    )


@pytest.fixture
def chain(settings):
    """The original and its addendum corrected separately, then the addendum corrected again."""
    settings.TIME_ZONE = "America/New_York"
    first = original(demonstration=True, text="Earlier diagnosis.")
    first["patient"]["identifier"]["issuer"] = FORMER[3]
    second = addendum_document(first)
    before = [content.canonical(document) for document in (first, second)]
    corrected = shared(first)
    corrected["patient"].update(
        family_name=CURRENT[0],
        given_names=CURRENT[1],
        identifier={"scheme": CURRENT[2], "issuer": CURRENT[3], "value": CURRENT[4]},
    )
    corrected["diagnoses"][0]["diagnosis"] = "Updated diagnosis."
    third = amended(
        first,
        first,
        3,
        corrected,
        [
            "Diagnosis (A)",
            "Family name",
            "Given names",
            "Identifier scheme",
            "Identifier issuer",
            "Identifier",
        ],
        "Update the identification and finding.",
    )
    settings.TIME_ZONE = "Asia/Kolkata"
    corrected = shared(third)
    corrected["parts"][0]["site"] = "Updated site"
    corrected["diagnoses"][0]["comment"] = "Updated comment."
    fourth = amended(second, third, 4, corrected, ["Comment (A)", "Site (A)"], "Clarify the site.")
    corrected = shared(fourth)
    corrected["case"].update(collected_time=None, clinical_history="Updated history.")
    fifth = amended(
        fourth,
        fourth,
        5,
        corrected,
        ["Collection time", "Clinical history"],
        "Clarify the history.",
    )
    settings.TIME_ZONE = "Pacific/Auckland"
    assert [content.canonical(document) for document in (first, second)] == before
    return first, second, third, fourth, fifth


@pytest.mark.parametrize("index", [0, 1], ids=["original", "addendum"])
def test_legacy_addendum_call_keeps_the_same_canonical_body(chain, index):
    target = chain[index]
    expected = addendum_document(target, sequence=index + 2)
    expected.pop("signature")
    body = content.addendum(
        target,
        sequence=index + 2,
        text=expected["addition"]["text"],
        results=expected["addition"]["results"],
    )
    assert content.canonical(body) == content.canonical(expected)


def test_mixed_chain_keeps_only_the_corrected_fields_and_the_targets_own_addition(chain):
    first, second, third, fourth, fifth = chain
    assert third["amendment"]["preserved"] is None
    assert "addition" not in third
    assert fourth["version"] == {
        "number": "S26-000123-R4",
        "kind": "amendment",
        "sequence": 4,
    }
    assert fourth["signature"]["meaning"] == "Amendment signed"
    preserved = {
        "version": second["version"],
        "signature": second["signature"],
        "target": first["version"]["number"],
        "text": second["addition"]["text"],
        "results": second["addition"]["results"],
    }
    assert fourth["amendment"] == {
        "target": second["version"]["number"],
        "source": third["version"]["number"],
        "category": CATEGORY,
        "reason": "Clarify the site.",
        "changes": ["Comment (A)", "Site (A)"],
        "preserved": preserved,
    }
    assert fifth["amendment"]["preserved"] == preserved
    for document in (third, fourth, fifth):
        assert set(document) == set(first) | {"amendment"}
        assert all(value not in content.canonical(document) for value in FORMER)
        assert document["patient"] == third["patient"]
    assert all(value in content.canonical(second) for value in FORMER)


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_an_amendment_attributes_both_signatures_and_names_the_exact_prior_versions(chain, html):
    _, _, third, fourth, fifth = chain
    assert "Addendum" not in strip_tags(html(third))
    for document in (fourth, fifth):
        shown = " ".join(strip_tags(html(document).replace("><", "> <")).split())
        for value in (
            "Amended report",
            "Replaces " + document["amendment"]["target"],
            "Source report " + document["amendment"]["source"],
            "Report detail (DETAIL)",
            document["amendment"]["reason"],
            *document["amendment"]["changes"],
            "Amendment signed",
            document["signature"]["signer"]["name"],
            f"2026-04-{document['version']['sequence']:02d} 18:45 (UTC+05:30)",
            "Unchanged addendum S26-000123-R2",
            "Supplements S26-000123-R1",
            "Additional sections examined.",
            "Further levels reviewed.",
            "Addendum signed",
            "Example Signer 2",
            "2026-04-02 09:15 (UTC-04:00)",
            "Updated diagnosis.",
            "Updated site",
            "Updated comment.",
            *CURRENT,
        ):
            assert value in shown
        for value in (*FORMER, "Earlier diagnosis.", "Signed out", "remain current"):
            assert value not in shown
    assert "Updated history." in html(fifth) and "2026-03-07 09:15" not in html(fifth)


@pytest.mark.parametrize("html", [render.render_html, render_page])
@pytest.mark.parametrize("target_index", [1, 2], ids=["older-addendum", "amendment"])
def test_supplement_credits_the_corrected_source_even_when_the_target_is_older(
    chain, html, target_index
):
    target, source = chain[target_index], chain[2]
    document = sign(content.addendum(target, source=source, sequence=4, text="New observation."))
    assert shared(document) == shared(source)
    assert "amendment" not in document
    assert document["addition"]["original"] == {
        "version": source["version"],
        "signature": source["signature"],
    }
    shown = " ".join(strip_tags(html(document)).split())
    for value in (
        "Addendum to " + target["version"]["number"],
        "New observation.",
        "Addendum signed",
        "Example Signer 4",
        "Amended report S26-000123-R3",
        "Updated diagnosis.",
        "Amendment signed",
        "Example Signer 3",
        *CURRENT,
    ):
        assert value in shown
    for value in (*FORMER, "Signed out", "remain current", "Additional sections examined."):
        assert value not in shown


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_amendment_and_preserved_text_are_escaped_and_empty_results_are_omitted(chain, html):
    document = chain[-1]
    markup = '<img src="https://example.invalid/escaped.png">'
    note = document["amendment"]
    note["reason"] = note["category"]["name"] = note["preserved"]["text"] = markup
    note["preserved"]["results"] = ""
    shown = html(document)
    assert markup not in shown and shown.count(escape(markup)) == 3
    assert "Further-work results" not in shown


def test_withheld_staff_document_does_not_show_either_identity(chain):
    doc = render.presentation(content.withheld(chain[-1]))
    html = render_to_string("reports/_document.html", {"doc": doc, "revealed": False})
    assert "PT-000042" in html and "Identifier not shown here" in html
    for value in (*FORMER, *CURRENT, "54 years"):
        assert value not in html


def test_amendment_requires_the_frozen_correction():
    document = original()
    document["version"]["kind"] = "amendment"
    with pytest.raises(KeyError, match="amendment"):
        render.render_html(document)


@pytest.mark.parametrize(
    ("path", "field"),
    [
        ("version.number", "the amended report number"),
        ("amendment.target", "the replaced report number"),
        ("amendment.source", "the source report number"),
        ("amendment.category.name", "the amendment category"),
        ("amendment.category.code", "the amendment category code"),
        ("amendment.reason", "the amendment reason"),
        ("amendment.changes", "the changed fields"),
        ("amendment.preserved.version.number", "the addendum number"),
        ("amendment.preserved.target", "the supplemented report number"),
        ("amendment.preserved.text", "the addendum text"),
        ("amendment.preserved.results", "the further-work results"),
        ("amendment.preserved.signature.meaning", "the addendum signature meaning"),
        ("amendment.preserved.signature.signer.name", "the addendum signer's name"),
        ("signature.meaning", "the amendment signature meaning"),
        ("signature.signer.name", "the amendment signer's name"),
        ("addition.original.version.number", "the amended report number"),
        ("addition.original.signature.meaning", "the amendment signature meaning"),
        ("addition.original.signature.signer.name", "the amendment signer's name"),
    ],
)
def test_unprintable_text_is_refused_by_field_before_rendering(chain, path, field, monkeypatch):
    def never(html):
        pytest.fail("An unprintable field reached the renderer.")

    monkeypatch.setattr(render, "render_document", never)
    document = chain[-1]
    if path.startswith("addition."):
        document = sign(content.addendum(document, source=document, sequence=6, text="Extra."))
    place = document
    *parents, key = path.split(".")
    for parent in parents:
        place = place[parent]
    place[key] = [UNSUPPORTED] if key == "changes" else UNSUPPORTED
    assert UNSUPPORTED in render.render_html(document)
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(document)
    assert refused.value.fields == (field,)
    assert UNSUPPORTED not in str(refused.value)


def poppler(data, flag):
    return subprocess.check_output([poppler_program("pdftotext"), flag, "-", "-"], input=data)


@pytest.mark.django_db
def test_released_files_after_a_merge_keep_the_signed_patient_number_and_prior_files(
    drafted,
    identified,
    kept,
    supervisor,
    signer,
    viewer_signer,
    renderer,
    django_assert_num_queries,
):
    first = sign_out(signer, drafted)
    second = addendum(signer, drafted, first, text="Additional observation.")
    before = [version_pdf(supervisor, version.number)[1] for version in (first, second)]
    merged = test_patient_merges.merge(supervisor, kept, identified)
    assert merged.linked_case_numbers == (drafted.number,) and merged.identifiers_moved == 1
    third = amendment(
        viewer_signer,
        drafted,
        first,
        reason="Update the printed identification.",
        values=[("family_name", CURRENT[0]), ("identifier_value", CURRENT[4])],
    )
    fourth = amendment(viewer_signer, drafted, second)
    fifth = addendum(signer, drafted, fourth, text="New observation.")
    for version in (third, fourth, fifth):
        document = version_content(supervisor, version.number)
        printed = poppler(version_pdf(supervisor, version.number)[1], "-layout").decode()
        with django_assert_num_queries(0):
            page = render_page(document)
        for text in (page, printed):
            for value in (identified.number, CURRENT[0], CURRENT[4], "Amendment signed"):
                assert value in text
            for value in (kept.number, kept.family_name, identified.family_name, IDENTIFIER_VALUE):
                assert value not in text
            assert ("Additional observation." in text) == (version == fourth)
            assert ("New observation." in text) == (version == fifth)
        if version == fourth:
            assert f"Replaces {second.number}" in printed
            assert f"Source report {third.number}" in printed
            assert f"Addendum signed by {second.signer} at" in printed
            assert f"Amendment signed by {fourth.signer} at" in printed
    assert [version_pdf(supervisor, version.number)[1] for version in (first, second)] == before


def test_amendment_pdf_keeps_spaces_tabs_and_line_breaks_in_each_changed_value(renderer, chain):
    document = chain[-1]

    def spaced(word):
        return f"A {word}\nA  {word}\nA      {word}\nA\t{word}"

    document["amendment"]["reason"] = spaced("ReasonMarker")
    document["diagnoses"][0]["diagnosis"] = spaced("DiagnosisMarker")
    document["case"]["clinical_history"] = spaced("HistoryMarker")
    pages = ElementTree.fromstring(poppler(render.render_pdf(document), "-bbox"))
    for marker in ("ReasonMarker", "DiagnosisMarker", "HistoryMarker"):
        single, double, six, tab = [
            float(word.get("xMin")) for word in pages.findall(".//{*}word") if word.text == marker
        ]
        assert double > single and tab > double
        assert six - single == pytest.approx(5 * (double - single), abs=0.25)


@pytest.mark.parametrize("kind", ["amendment", "later-amendment", "addendum"])
def test_pdf_keeps_the_ends_of_tabbed_corrected_identity_and_findings(renderer, kind):
    first = original(demonstration=True)
    first["diagnoses"][0]["microscopic"] = "Microscopic" + "\t" * 180 + "MICROEND"
    first["parts"][0]["gross"] = "Gross" + "\t" * 180 + "GROSSEND"
    fields = {
        "family_name": "Family" + "\t" * 60 + "FAMEND",
        "given_names": "INDICATOR",
        "identifier_scheme": "Test" + "\t" * 80 + "SCHEMEEND",
        "identifier_issuer": "Issuer" + " " * 100 + "ISSUEREND",
        "identifier_value": "ID" + "\t" * 44 + "VALUEEND",
        "site:A": "Site" + "\t" * 175 + "SITEEND",
        "diagnosis:A": "Diagnosis" + "\t" * 180 + "DIAGEND",
        "comment:A": "Comment" + "\t" * 180 + "COMMENTEND",
        "clinical_history": "History" + " \t" * 175 + "HISTORYEND",
    }
    corrected, proposed, changes = correction(first, fields)
    assert proposed == fields
    reason = "Reason" + "\t" * 150 + "REASONEND"
    added = "Addendum" + "\t" * 150 + "ADDENDUMEND"
    results = "Results" + "\t" * 150 + "RESULTSEND"
    earlier = sign(content.addendum(first, sequence=2, text=added, results=results))
    document = amended(first, first, 3, corrected, changes, reason)
    if kind == "later-amendment":
        corrected, _, changes = correction(document, {"collected_time": "10:15"})
        document = amended(earlier, document, 4, corrected, changes, reason)
    elif kind == "addendum":
        document = sign(
            content.addendum(earlier, source=document, sequence=4, text=added, results=results)
        )

    before = content.canonical(document)
    pages = ElementTree.fromstring(poppler(render.render_pdf(document), "-bbox"))
    assert content.canonical(document) == before
    words = {}
    for page in pages.findall(".//{*}page"):
        width = float(page.get("width"))
        for word in page.findall(".//{*}word"):
            words[word.text.strip("(),.:")] = (word, width)
    expected = {
        "FAMEND",
        "INDICATOR",
        "SCHEMEEND",
        "ISSUEREND",
        "VALUEEND",
        "SITEEND",
        "DIAGEND",
        "COMMENTEND",
        "HISTORYEND",
        "MICROEND",
        "GROSSEND",
    }
    if kind != "amendment":
        expected.update(("ADDENDUMEND", "RESULTSEND"))
    if kind != "addendum":
        expected.add("REASONEND")
    assert expected <= words.keys()
    margin = 16 * 72 / 25.4  # The report's 16 mm side margins in PDF points.
    for marker in expected:
        word, width = words[marker]
        assert margin - 0.5 <= float(word.get("xMin")) <= float(word.get("xMax"))
        assert float(word.get("xMax")) <= width - margin + 0.5


def test_long_amendment_and_preserved_addition_fit_and_end_with_the_new_signature(renderer, chain):
    document = chain[-1]
    note = document["amendment"]
    note["reason"] = "Q" * 2_000
    note["category"]["name"] = "V" * 120
    note["preserved"]["text"] = "E\u0301chantillon sec.\n" * 550 + "End of addendum."
    note["preserved"]["results"] = "Z" * 9_980 + "\nEnd of results."
    document["diagnoses"][0]["comment"] = "Y" * 1_990 + "\nLast line"
    before = content.canonical(document)
    data = render.render_pdf(document)
    assert content.canonical(document) == before
    pages = poppler(data, "-layout").decode().rstrip("\f").split("\f")
    assert len(pages) > 4
    for number, page in enumerate(pages, 1):
        assert "Example Pathology Laboratory" in page
        assert "Case S26-000123 (demonstration) · Report S26-000123-R5" in page
        assert f"Page {number} of {len(pages)}" in page
    text = "\n".join(pages)
    assert all(value not in text for value in FORMER)
    assert all(value in text for value in CURRENT)
    for repeated, count in (("Q", 2_000), ("V", 120), ("Z", 9_980), ("Y", 1_990)):
        assert sum(len(word) for word in text.split() if not word.strip(repeated)) == count
    assert text.count("Échantillon sec.") == 550
    for phrase in (
        "Amended report",
        "Replaces S26-000123-R4",
        "Source report S26-000123-R4",
        "Unchanged addendum S26-000123-R2",
        "Supplements S26-000123-R1",
        "End of addendum.",
        "End of results.",
        "Addendum signed by Example Signer 2 at 2026-04-02 09:15 (UTC-04:00).",
        "Last line",
        "Updated history.",
    ):
        assert phrase in text
    assert "Amendment signed by Example Signer 5 at 2026-04-05 18:45 (UTC+05:30)." in pages[-1]
    assert "End of report S26-000123-R5" in pages[-1] and text.count("End of report") == 1

    for page in ElementTree.fromstring(poppler(data, "-bbox")).findall(".//{*}page"):
        width, height = float(page.get("width")), float(page.get("height"))
        for word in page.findall(".//{*}word"):
            assert 0 <= float(word.get("xMin")) <= float(word.get("xMax")) <= width + 0.5
            assert 0 <= float(word.get("yMin")) <= float(word.get("yMax")) <= height + 0.5


def test_supplement_pdf_signs_only_its_new_text_and_attributes_the_correction(renderer, chain):
    document = sign(content.addendum(chain[-1], source=chain[-1], sequence=6, text="Extra text."))
    text = poppler(render.render_pdf(document), "-layout").decode()
    positions = [
        text.index(phrase)
        for phrase in (
            "Addendum to S26-000123-R5",
            "Extra text.",
            "Addendum signed by Example Signer 6",
            "Amended report S26-000123-R5",
            "Updated diagnosis.",
            "Updated comment.",
            "Amendment signed by Example Signer 5",
            "End of report S26-000123-R6",
        )
    ]
    assert positions == sorted(positions)
    assert all(value not in text for value in (*FORMER, "Signed out", "Example Signer 2"))
    assert all(value in text for value in CURRENT)
