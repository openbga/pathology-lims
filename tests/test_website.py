"""The presentation website (website/, built by tools/website/build.py and published to GitHub
Pages): it builds from this branch, its roadmap page is docs/roadmap.md, and what it promises
visitors matches the repository."""

import html
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SITE_URL = "https://openbga.github.io/pathology-lims/"
VISIT_COUNTER = "https://plausible.io/js/pa-As5SrVpCQgama4d7wsW_9.js"


def _builder():
    spec = importlib.util.spec_from_file_location("website_build", ROOT / "tools/website/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _builder()
FRAME = (ROOT / "website/roadmap/index.html").read_text()
OVERVIEW = (ROOT / "website/index.html").read_text()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    return builder.build(tmp_path_factory.mktemp("website") / "site")


def test_site_builds_with_every_link_resolved(site):
    """build() checks each local address and fragment; a broken one fails the build."""
    assert (site / "index.html").is_file() and (site / "roadmap" / "index.html").is_file()


def test_site_loads_only_the_shared_visit_counter(site):
    """The site is registered with the visit counter the OpenBGA project sites share: beside its
    structured data, a page carries that counter's loader and the short script that starts it,
    and nothing else is loaded from another site."""
    counter = [f' async src="{VISIT_COUNTER}"', ""]
    for page in sorted(site.rglob("*.html")):
        markup = page.read_text()
        scripts = re.findall(r"<script\b([^>]*)>", markup)
        assert scripts in (counter, [' type="application/ld+json"', *counter]), page
        loaded = re.findall(r'(?:src|href)="((?:https?:)?//[^"]+\.js)"', markup)
        assert loaded == [VISIT_COUNTER], page
        (started,) = re.findall(r"<script>(.*?)</script>", markup, flags=re.S)
        assert "plausible.init()" in started, page


def test_no_other_product_is_named_except_as_a_link_to_it(site):
    """The site's own pages are this product's: a sibling OpenBGA product appears only as a link
    to its own site, and no sibling host, palette or screenshot is left. (The roadmap page shows
    docs/roadmap.md, which names siblings where it ports from them.)"""
    sources = [ROOT / "website/index.html", ROOT / "website/roadmap/index.html"]
    sources += [ROOT / "website/assets/site.css", ROOT / "tools/website/build.py"]
    sources += [ROOT / "tools/website/shots.py", ROOT / ".github/workflows/pages.yml"]
    siblings = ("Lab Ops", "QM LIMS", "Environmental LIMS", "Veterinary LIMS")
    siblings += ("lab-ops", "qm-lims", "environmental-lims", "veterinary-lims", "Damson")
    for source in sources:
        text = source.read_text()
        linked = re.sub(r'<a href="https://openbga\.github\.io/[a-z-]+/">[^<]*</a>', "", text)
        for name in (*siblings, "veterinar", "animal", "russet", "#f2ebe4", "#8a4626"):
            assert name.lower() not in linked.lower(), (source.name, name)
    shots = {path.name for path in (site / "assets" / "shots").iterdir()}
    assert shots == {
        f"{name}{dark}-{width}.webp"
        for name, widths in (
            ("sign-in", (1440,)),
            ("dashboard", (1440, 2880)),
            ("organization", (1440,)),
            ("portal", (1440,)),
            ("phone-portal", (780,)),
        )
        for dark in ("", "-dark")
        for width in widths
    }


def test_wording_keeps_the_projects_voice():
    """No em dashes, and no claim that the software is compliant, accredited, certified or
    validated, or a medical device, beyond saying it does not make a laboratory so."""
    for source in (ROOT / "website/index.html", ROOT / "website/roadmap/index.html"):
        text = source.read_text()
        assert "\u2014" not in text and "&mdash;" not in text, source.name
        words = re.sub(r"<[^>]+>", " ", text.split("<body>")[1])
        for claim in ("compliant", "accredited", "certified", "validated", "medical device"):
            for sentence in re.findall(rf"[^.]*\b{claim}\b[^.]*\.", words):
                assert re.search(r"\bnot\b|\bno\b", sentence), (source.name, sentence)


ITEMS = """# Roadmap

Planned work, without dates. See the [product scope](product.md).

## Built

| Area | What is in place |
| --- | --- |
| Clients | Organizations & sites |
| Audit | 2026-12-08 |

## Next

### Accession a case: its parts

- **Delivers:** a case numbered at receipt, set with `CASE_PREFIX`.
- **Depends on:** [patients](#patients).
- **Leaves out:** gynecologic history.

### Patients

- **Delivers:** patients and identifiers.
  Continued on a second line.

## Exploring

Not ready to build. Each waits for evidence.

- Preliminary reports before sign-out.
- Autopsy and bone marrow cases.
"""


def test_roadmap_items_render_as_cards_with_their_fields():
    page = builder.render_roadmap(FRAME, ITEMS)
    assert '<li id="accession-a-case-its-parts">' in page
    assert (
        "<dt>Delivers</dt><dd>a case numbered at receipt, set with <code>CASE_PREFIX</code>.</dd>"
    ) in page
    assert '<dd><a href="#patients">patients</a>.</dd>' in page
    assert "<dd>patients and identifiers. Continued on a second line.</dd>" in page
    assert "<li>Autopsy and bone marrow cases.</li>" in page
    assert "Organizations &amp; sites" in page
    assert '<td class="date">2026-12-08</td>' in page
    # Links to other documents lead to the file on the main branch.
    assert 'href="https://github.com/openbga/pathology-lims/blob/main/docs/product.md"' in page


def test_roadmap_summary_names_each_stage_and_counts_the_rest():
    many = "## Next\n\n" + "\n\n".join(f"### Item {n}\n\n- **Delivers:** x." for n in range(9))
    page = builder.render_roadmap(FRAME, ITEMS.split("## Next")[0] + many)
    board = page.split('aria-label="Roadmap at a glance">')[1].split("</nav>")[0]
    assert "<li>Clients</li>" in board  # a stage without items lists its table's first column
    assert '<li><a href="#item-5">Item 5</a></li>' in board and "Item 6" not in board
    assert '<li class="more"><a href="#next">See all 9 planned items</a></li>' in board
    # A stage with neither shows its opening sentence.
    assert "<p>Not ready to build.</p>" in builder.render_roadmap(FRAME, ITEMS)


def test_roadmap_summary_preserves_workflow_links_and_labels_direct_links_to_plans():
    items = ITEMS.replace("| Clients |", "| [Client & site records](workflows.md) |")
    items += "\n## Later\n\n### File slides\n\nKeep the location of each slide.\n"
    page = builder.render_roadmap(FRAME, items)
    board = page.split('aria-label="Roadmap at a glance">')[1].split("</nav>")[0]
    assert f'<a href="{builder.SOURCE_URL}docs/workflows.md">Client &amp; site records</a>' in board
    for slug, stage, label in (
        ("patients", "next", "Planned next"),
        ("file-slides", "later", "Planned for later"),
    ):
        card = page.split(f'<li id="{slug}">')[1].split("</li>")[0]
        assert f'<a class="status" href="#{stage}">{label}</a>' in card


def test_text_snippets_appear_in_built_and_link_to_the_workflow(site):
    heading = "Text snippets for gross and diagnosis"
    anchor = "text-snippets-for-gross-and-diagnosis"
    guide = f"{builder.SOURCE_URL}docs/workflows.md#{anchor}"
    roadmap = (site / "roadmap" / "index.html").read_text()
    built = roadmap.split('id="built"', 1)[1].split("</section>", 1)[0]
    assert f'<a href="{guide}">{heading}</a>' in built
    assert f'<li id="{anchor}">' not in roadmap
    assert f'<a href="{guide}">Use text snippets</a>' in (site / "index.html").read_text()
    assert f"## {heading}" in (ROOT / "docs/workflows.md").read_text().splitlines()


def test_roadmap_has_its_own_search_and_sharing_metadata(site):
    page = (site / "roadmap" / "index.html").read_text()
    title = re.search(r"<title>(.+?)</title>", page)[1]
    description = re.search(r'<meta name="description" content="([^"]+)">', page)[1]
    url = SITE_URL + "roadmap/"
    assert f'<link rel="canonical" href="{url}">' in page
    assert f'<meta property="og:url" content="{url}">' in page
    assert f'<meta property="og:title" content="{title}">' in page
    assert f'<meta property="og:description" content="{description}">' in page
    assert title not in OVERVIEW and description not in OVERVIEW


@pytest.mark.parametrize(
    "markdown, message",
    [
        ("## Next\n\n#### Too deep\n", "use ## for a section"),
        ("## Next\n\n- one\n  - nested\n", "keep lists flat"),
        ("## Next\n\n| A | B |\n| --- | --- |\n| only one |\n", "same number of cells"),
        ("## Next\n\nSee [the plan](missing.md).\n", "not a file in this project"),
        ("## Notes\n\nNothing staged.\n", "none of the sections"),
    ],
)
def test_roadmap_the_page_cannot_show_is_refused(markdown, message):
    with pytest.raises(builder.SiteError, match=message):
        builder.render_roadmap(FRAME, markdown)


def test_broken_local_links_fail_the_check(tmp_path):
    (tmp_path / "index.html").write_text(
        '<a href="missing/">x</a><a href="#nowhere">y</a><img src="https://example.invalid/a.png">'
    )
    with pytest.raises(builder.SiteError) as error:
        builder.check_site(tmp_path)
    assert "missing/ leads to no file" in str(error.value)
    assert "#nowhere names an id" in str(error.value)
    assert "example.invalid" not in str(error.value)


def test_overview_lists_the_next_items_in_the_roadmaps_order(site):
    """The journey built next is the roadmap's Next section, in its order, each step a link to
    its card; the overview has no list of its own to keep in step."""
    _, sections = builder.parse_roadmap((ROOT / "docs/roadmap.md").read_text())
    upcoming = next(section for section in sections if section.slug == "next")
    page = (site / "index.html").read_text()
    journey = page.split('<ol class="journey"')[1].split("</ol>")[0]
    assert re.findall(r'href="roadmap/#([^"]+)"', journey) == [item.slug for item in upcoming.items]
    assert "<!-- roadmap:" not in page
    assert [item.slug for item in upcoming.items] == ["structured-findings-on-cases-and-reports"]
    roadmap = (site / "roadmap" / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    assert (
        '<li id="significant-findings-and-the-call-log">\n'
        "<h3>Significant findings and the call log</h3>" in built
    )
    assert (
        '<li id="further-work-ordered-from-the-microscope">\n'
        "<h3>Further work ordered from the microscope</h3>" in built
    )
    assert (
        '<li id="immunohistochemistry-and-in-situ-hybridization">\n'
        "<h3>Immunohistochemistry and in situ hybridization</h3>" in built
    )
    assert (
        '<li id="send-out-tests-to-another-laboratory">\n'
        "<h3>Send-out tests to another laboratory</h3>" in built
    )
    assert (
        '<li id="non-gynecologic-cytology-cases-and-preparations">\n'
        "<h3>Non-gynecologic cytology cases and preparations</h3>" in built
    )
    guide = f"{builder.SOURCE_URL}docs/workflows.md#record-and-review-non-gynecologic-cytology"
    assert f'<a href="{guide}">Record and review non-gynecologic cytology</a>' in page
    assert f'href="{guide}"' in built
    assert (
        "## Record and review non-gynecologic cytology"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )
    assert (
        '<li id="gynecologic-cytology-cases-with-their-history">\n'
        "<h3>Gynecologic cytology cases with their history</h3>" in built
    )
    guide = f"{builder.SOURCE_URL}docs/workflows.md#record-gynecologic-history-and-slides"
    assert f'<a href="{guide}">Record gynecologic history and slides</a>' in page
    assert f'href="{guide}"' in built
    assert (
        "## Record gynecologic history and slides"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )
    # Two columns; the line of the first column ends at the middle step.
    rows = (len(upcoming.items) + 1) // 2
    assert f'style="--rows: {rows}"' in journey and journey.count('class="column-end"') == 1
    with pytest.raises(builder.SiteError, match="Next section with items"):
        builder.render_next(OVERVIEW, ITEMS.split("## Next")[0])


def test_gynecologic_screening_appears_in_built_and_links_to_the_workflow(site):
    roadmap = (site / "roadmap" / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    screening = built.split('<li id="gynecologic-screening-and-release">')[1].split("</li>")[0]
    assert "<h3>Gynecologic screening and release</h3>" in screening
    guide = f"{builder.SOURCE_URL}docs/workflows.md#record-and-release-gynecologic-screening"
    assert f'href="{guide}"' in screening
    overview = (site / "index.html").read_text()
    assert f'<a href="{guide}">Record and release gynecologic screening</a>' in overview
    assert (
        "## Record and release gynecologic screening"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )


def test_cytology_dashboard_lists_only_shipped_figures_in_built(site):
    _, sections = builder.parse_roadmap((ROOT / "docs/roadmap.md").read_text())
    built = next(section for section in sections if section.slug == "built")
    dashboard = next(item for item in built.items if item.slug == "cytotechnologists-dashboard")
    (table,) = [block for block in dashboard.blocks if block[0] == "table"]
    assert [row[0] for row in table[2]] == [
        "Non-gynecologic cases to screen",
        "Gynecologic cases to screen",
        "Negative cases to rescreen",
        "My slides in the current 24 hours",
        "My days without hours entered",
    ]

    roadmap = (site / "roadmap" / "index.html").read_text()
    built_markup = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    assert '<li id="cytotechnologists-dashboard">' in built_markup
    guide_anchor = "find-cases-that-need-screening"
    guide = f"{builder.SOURCE_URL}docs/workflows.md#{guide_anchor}"
    assert f'<a href="{guide}">Screening</a>' in built_markup
    overview = (site / "index.html").read_text()
    assert f'<a href="{guide}">Find cases that need screening</a>' in overview
    gynecologic_guide = f"{builder.SOURCE_URL}docs/workflows.md#find-gynecologic-screening-work"
    assert f'<a href="{gynecologic_guide}">Screening, Gynecologic</a>' in built_markup
    figures = roadmap.split('id="dashboards" aria-labelledby=')[1].split("</section>")[0]
    assert f'<a href="{gynecologic_guide}">Screening, Awaiting confirmation</a>' in figures
    assert f'<a href="{gynecologic_guide}">Find gynecologic screening work</a>' in overview
    (waiting,) = [row for row in table[2] if row[0] == "Negative cases to rescreen"]
    assert "Can rescreen gynecologic cytology" in waiting[2]
    assert "oldest selection" in waiting[2]
    rescreen_anchor = "find-and-record-rescreens-and-decisions"
    rescreen_guide = f"{builder.SOURCE_URL}docs/workflows.md#{rescreen_anchor}"
    assert waiting[-1].endswith(f"(workflows.md#{rescreen_anchor})")
    assert f'<a href="{rescreen_guide}">Rescreening, Waiting</a>' in built_markup
    assert f'<a href="{rescreen_guide}">Find rescreens and decisions</a>' in overview
    assert (
        "### Find gynecologic screening work"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )
    assert (
        "### Find cases that need screening"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )
    workload_guides = {
        "My workload, Slides in 24 hours": "review-daily-hours-and-rolling-totals",
        "My workload, Days without hours": "record-or-correct-screening-hours",
    }
    for label, anchor in workload_guides.items():
        link = f"{builder.SOURCE_URL}docs/workflows.md#{anchor}"
        assert f'<a href="{link}">{label}</a>' in built_markup

    definitions = next(section for section in sections if section.slug == "dashboards")
    (shipped, *_) = [block for block in definitions.blocks if block[0] == "table"]
    (due,) = [row for row in shipped[2] if row[0] == "Workload limits due for reassessment"]
    (changed,) = [row for row in shipped[2] if row[0] == "Rescreens that changed the category"]
    assert "Can supervise cytology" in changed[1]
    assert "oldest current rescreen" in changed[2]
    assert changed[-1].endswith(f"(workflows.md#{rescreen_anchor})")
    assert f'<a href="{rescreen_guide}">Rescreening, Changed</a>' in figures
    assert "Can supervise cytology" in due[1]
    assert due[-1].endswith("(workflows.md#assess-and-review-personal-limits)")
    guide = f"{builder.SOURCE_URL}docs/workflows.md#assess-and-review-personal-limits"
    assert f'<a href="{guide}">Workload limits, Due for reassessment</a>' in figures

    (correlation,) = [
        row for row in shipped[2] if row[0] == "Correlations and look-back reviews open"
    ]
    anchor = "find-correlations-and-look-back-reviews"
    correlation_guide = f"{builder.SOURCE_URL}docs/workflows.md#{anchor}"
    assert "Can supervise cytology" in correlation[1]
    assert "oldest finding signature" in correlation[2]
    assert correlation[-1].endswith(f"(workflows.md#{anchor})")
    assert f'<a href="{correlation_guide}">Correlations and look-back reviews, Open</a>' in figures
    assert f'<a href="{correlation_guide}">Find correlations and look-back reviews</a>' in overview
    assert (
        "### Find correlations and look-back reviews"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )

    planned = next(
        item for item in definitions.items if item.slug == "planned-cytology-dashboard-figures"
    )
    assert all(block[0] != "table" for block in planned.blocks)
    look_back = "correlation-with-histology-and-the-five-year-look-back"
    preserved_link = figures.split(f'<li id="{planned.slug}">')[1].split("</li>")[0]
    assert f'href="#{look_back}"' in preserved_link
    assert figures.count("Correlations and look-back reviews open") == 1
    assert f'href="#{planned.slug}"' in built_markup


def test_cytology_supervision_and_outside_consultations_are_built(site):
    roadmap = (site / "roadmap" / "index.html").read_text()
    overview = (site / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    workload = built.split('<li id="screening-workload-limits-and-records">')[1].split("</li>")[0]
    assert "<h3>Screening workload limits and records</h3>" in workload
    guide = f"{builder.SOURCE_URL}docs/workflows.md#record-and-review-screening-workload"
    operations = f"{builder.SOURCE_URL}docs/operations.md#upgrade-for-screening-workload"
    assert f'href="{guide}"' in workload and f'href="{guide}"' in overview
    assert f'href="{operations}"' in workload and f'href="{operations}"' in overview
    next_items = roadmap.split('id="next" aria-labelledby=')[1].split("</section>")[0]
    rescreening_slug = "rescreening-of-negative-gynecologic-cases"
    rescreening = built.split(f'<li id="{rescreening_slug}">')[1].split("</li>")[0]
    assert "<h3>Rescreening of negative gynecologic cases</h3>" in rescreening
    rescreen_guide = f"{builder.SOURCE_URL}docs/workflows.md#rescreen-negative-gynecologic-cases"
    rescreen_operations = f"{builder.SOURCE_URL}docs/operations.md#upgrade-for-rescreening"
    assert f'href="{rescreen_guide}"' in rescreening and f'href="{rescreen_guide}"' in overview
    assert f'href="{rescreen_operations}"' in rescreening
    assert f'href="{rescreen_operations}"' in overview
    assert 'href="#screening-workload-limits-and-records"' in rescreening

    correlation_slug = "correlation-with-histology-and-the-five-year-look-back"
    correlation = built.split(f'<li id="{correlation_slug}">')[1].split("</li>")[0]
    assert "<h3>Correlation with histology and the five-year look-back</h3>" in correlation
    assert f'href="#{rescreening_slug}"' in correlation
    assert 'href="#previous-cases-of-the-patient"' in correlation
    assert f'href="#{correlation_slug}"' in rescreening
    assert f'id="{correlation_slug}"' not in next_items
    for file, anchor, heading in (
        (
            "workflows",
            "correlate-gynecologic-findings-and-review-prior-cases",
            "Correlate gynecologic findings and review prior cases",
        ),
        (
            "operations",
            "upgrade-for-correlation-and-look-back",
            "Upgrade for correlation and look-back",
        ),
    ):
        link = f"{builder.SOURCE_URL}docs/{file}.md#{anchor}"
        assert f'href="{link}"' in correlation
        assert f'<a href="{link}">{heading}</a>' in overview
        assert f"## {heading}" in (ROOT / f"docs/{file}.md").read_text().splitlines()

    annual_slug = "annual-cytology-statistics"
    annual = built.split(f'<li id="{annual_slug}">')[1].split("</li>")[0]
    assert "<h3>Annual cytology statistics</h3>" in annual
    assert f'href="#{correlation_slug}"' in annual
    assert f'href="#{annual_slug}"' in correlation
    assert f'id="{annual_slug}"' not in next_items
    assert roadmap.count(f'id="{annual_slug}"') == 1
    for file, anchor, heading in (
        ("workflows", "review-annual-cytology-statistics", "Review annual cytology statistics"),
        (
            "operations",
            "upgrade-for-annual-cytology-statistics",
            "Upgrade for annual cytology statistics",
        ),
    ):
        link = f"{builder.SOURCE_URL}docs/{file}.md#{anchor}"
        assert f'href="{link}"' in annual
        assert f'<a href="{link}">{heading}</a>' in overview
        assert f"## {heading}" in (ROOT / f"docs/{file}.md").read_text().splitlines()

    consultation_slug = "consultation-cases-on-outside-material"
    consultation = built.split(f'<li id="{consultation_slug}">')[1].split("</li>")[0]
    assert "<h3>Consultation cases on outside material</h3>" in consultation
    assert f'id="{consultation_slug}"' not in next_items
    assert roadmap.count(f'id="{consultation_slug}"') == 1
    for file, anchor, heading in (
        (
            "workflows",
            "record-a-consultation-on-outside-material",
            "Record a consultation on outside material",
        ),
        ("operations", "upgrade-for-outside-consultations", "Upgrade for outside consultations"),
    ):
        link = f"{builder.SOURCE_URL}docs/{file}.md#{anchor}"
        assert f'href="{link}"' in consultation
        assert f'<a href="{link}">{heading}</a>' in overview
        assert f"## {heading}" in (ROOT / f"docs/{file}.md").read_text().splitlines()


def test_intraoperative_consultations_are_built_and_link_to_the_guides(site):
    roadmap = (site / "roadmap" / "index.html").read_text()
    overview = (site / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    next_items = roadmap.split('id="next" aria-labelledby=')[1].split("</section>")[0]
    slug = "intraoperative-consultations"
    consultation = built.split(f'<li id="{slug}">')[1].split("</li>")[0]
    assert "<h3>Intraoperative consultations</h3>" in consultation
    assert 'href="#significant-findings-and-the-call-log"' in consultation
    assert f'id="{slug}"' not in next_items
    assert roadmap.count(f'id="{slug}"') == 1
    for file, fragment, heading in (
        ("workflows", "record-intraoperative-consultations", "Record intraoperative consultations"),
        (
            "operations",
            "upgrade-for-intraoperative-consultations",
            "Upgrade for intraoperative consultations",
        ),
    ):
        link = f"{builder.SOURCE_URL}docs/{file}.md#{fragment}"
        assert f'href="{link}"' in consultation
        assert f'<a href="{link}">{heading}</a>' in overview
        assert f"## {heading}" in (ROOT / f"docs/{file}.md").read_text().splitlines()


def test_template_authoring_and_file_transfer_are_built_and_findings_planned(site):
    roadmap = (site / "roadmap" / "index.html").read_text()
    overview = (site / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    next_items = roadmap.split('id="next" aria-labelledby=')[1].split("</section>")[0]
    later = roadmap.split('id="later" aria-labelledby=')[1].split("</section>")[0]
    marker = 'id="structured-report-templates"'
    templates = built.split(f"<li {marker}>")[1].split("</li>")[0]
    assert "<h3>Structured report templates</h3>" in templates
    assert roadmap.count(marker) == 1
    assert 'id="structured-findings-on-cases-and-reports"' in next_items
    assert 'id="template-files-export-and-import"' in built
    assert 'id="template-files-export-and-import"' not in later
    for file, fragment, heading in (
        ("workflows", "set-up-report-templates", "Set up report templates"),
        ("operations", "upgrade-for-report-templates", "Upgrade for report templates"),
    ):
        link = f"{builder.SOURCE_URL}docs/{file}.md#{fragment}"
        assert f'href="{link}"' in templates
        assert f'<a href="{link}">{heading}</a>' in overview
        assert f"## {heading}" in (ROOT / f"docs/{file}.md").read_text().splitlines()
    demo = "try-report-templates-in-the-demonstration"
    assert f'href="{builder.SOURCE_URL}docs/workflows.md#{demo}"' in templates
    assert f"docs/workflows.md#{demo}" in (ROOT / "README.md").read_text()
    assert (
        "### Try report templates in the demonstration"
        in (ROOT / "docs/workflows.md").read_text().splitlines()
    )


def test_archive_filing_loans_and_disposal_are_built(site):
    roadmap = (site / "roadmap" / "index.html").read_text()
    built = roadmap.split('id="built" aria-labelledby=')[1].split("</section>")[0]
    later = roadmap.split('id="later" aria-labelledby=')[1].split("</section>")[0]
    for anchor in (
        "storage-locations-and-filing",
        "loans-and-retrievals",
        "disposal-with-authorization",
    ):
        assert f'id="{anchor}"' in built
        assert f'id="{anchor}"' not in later
    workflows = (ROOT / "docs/workflows.md").read_text().splitlines()
    for anchor, heading in (
        ("file-blocks-and-slides-in-the-archive", "## File blocks and slides in the archive"),
        ("lend-blocks-and-slides", "## Lend blocks and slides"),
        ("dispose-of-blocks-and-slides", "## Dispose of blocks and slides"),
    ):
        assert f'href="{builder.SOURCE_URL}docs/workflows.md#{anchor}"' in built
        assert heading in workflows


def test_each_capability_says_built_or_planned_and_planned_ones_link_to_the_roadmap():
    tiles = re.findall(r"<li>\s*<span class=\"mark mark-(\w+)\">(.*?)</li>", OVERVIEW, re.S)
    assert {kind for kind, _ in tiles} == {"built", "planned"}
    status = {re.search(r"<h3>(.*?)</h3>", tile)[1]: kind for kind, tile in tiles}
    assert status["Sign-out and reports"] == "built"
    assert status["Amended reports"] == "built"
    assert status["Significant findings and the call log"] == "built"
    assert status["Previous cases"] == "built"
    assert status["Further work ordered from the microscope"] == "built"
    assert status["Immunohistochemistry and in situ hybridization"] == "built"
    assert status["Duplicate patients and merging"] == "built"
    assert status["Access review"] == "built"
    assert status["Reports in the client portal"] == "built"
    assert status["Quality indicators for supervisors"] == "built"
    assert status["Non-gynecologic cytology"] == "built"
    assert status["Gynecologic cytology intake"] == "built"
    assert status["Gynecologic cytology screening records"] == "built"
    assert status["Screening workload limits and records"] == "built"
    assert status["Rescreening of negative gynecologic cases"] == "built"
    assert status["Correlation with histology and the five-year look-back"] == "built"
    assert status["Annual cytology statistics"] == "built"
    assert status["Consultation cases on outside material"] == "built"
    assert status["Intraoperative consultations"] == "built"
    assert status["Structured report templates"] == "built"
    assert status["Structured findings"] == "planned"
    assert status["Archive, retention and disposal"] == "built"
    assert status["Cytology dashboard"] == "built"
    assert status["Specimen label printing"] == "built"
    assert status["Scanning at each station"] == "built"
    assert status["Locations and material custody"] == "built"
    assert status["Processing runs and embedding"] == "built"
    assert status["Stain runs and controls"] == "built"
    for kind, tile in tiles:
        links = re.findall(r'href="roadmap/#[^"]+"', tile)
        assert (kind == "planned") == bool(links), tile


def test_overview_links_to_the_demo_and_paid_hosting():
    assert 'href="https://openbga-pathology-lims.onrender.com/"' in OVERVIEW
    assert 'href="https://bgasoft.com/openbga/#hosting"' in OVERVIEW


def test_structured_data_says_the_software_is_free_and_agpl(site):
    block = re.search(r'<script type="application/ld\+json">(.*?)</script>', OVERVIEW, re.S)
    data = json.loads(block[1])
    assert data["@type"] == "SoftwareApplication" and data["name"] == "OpenBGA Pathology LIMS"
    assert data["isAccessibleForFree"] is True
    description = re.search(r'<meta name="description" content="([^"]+)">', OVERVIEW)[1]
    assert data["description"] == html.unescape(description)
    assert f'<meta property="og:description" content="{description}">' in OVERVIEW
    assert data["author"] == {
        "@type": "Organization",
        "name": "BGASoft Inc.",
        "url": "https://bgasoft.com",
    }
    assert data["offers"] == {"@type": "Offer", "price": "0", "priceCurrency": "USD"}
    assert data["license"] == "https://spdx.org/licenses/AGPL-3.0-only.html"
    assert 'license = "AGPL-3.0-only"' in (ROOT / "pyproject.toml").read_text()
    assert data["url"] == SITE_URL
    for key in ("image", "screenshot"):
        assert data[key].startswith(SITE_URL)
        assert (site / data[key].removeprefix(SITE_URL)).is_file(), data[key]


def test_trial_commands_are_the_readme_commands():
    """The overview repeats the Docker trial from the README; the two must not drift apart."""
    block = re.search(r"<pre><code>(.*?)</code></pre>", OVERVIEW, re.S)[1]
    commands = html.unescape(re.sub(r"<[^>]+>", "", block)).replace("\\\n  ", "")
    readme = (ROOT / "README.md").read_text()
    for line in commands.splitlines():
        assert line in readme, line
    for account in re.findall(r"<code>(demo_\w+)</code>", OVERVIEW):
        assert f"`{account}`" in readme, account
