"""Synthetic screened cases through sign-out, frozen document reads and stored PDF downloads."""

from hashlib import sha256
from xml.etree import ElementTree

import pytest
from django.urls import reverse
from django.utils.html import escape

from core import signoffs
from core.models import AccessCapacity, AccessKind, AccessRecord, RevealConfirmationRule
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import details, direct, screen
from histology.tests.test_staining_services import done
from reports import content, painted, proof, render
from reports.models import ReportFile, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import grant_sign_out, sign
from reports.tests.test_addendum_document import render_page
from reports.tests.test_amendment_document import poppler
from reports.tests.test_copy_notices import reader
from reports.tests.test_cytology_release import FIRST, NOTE, REASON, REVISED, SECOND, diagnose
from reports.tests.test_cytology_release import ready as ready
from reports.tests.test_marker_documents import text_of
from reports.tests.test_pages import no_patient_value, seen_on, sign_url, version_url
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


def section(html):
    return html.split('aria-labelledby="report-cytology-heading">', 1)[1].split("</section>", 1)[0]


def access(response, user, target, *kinds, capacity=AccessCapacity.LABORATORY):
    notes = AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).order_by("pk")
    assert list(
        notes.values_list("account_id", "object_type", "object_id", "capacity", "kind")
    ) == [(user.pk, target._meta.label_lower, str(target.pk), capacity, kind) for kind in kinds]
    assert "no-store" in response["Cache-Control"]


def reviewed_material(text):
    for item in (
        "A. Source one",
        "Preparation A-1 · Cytospin",
        "Preparation A1 · Cell block",
        "Checked slides A1-2, A1-3",
        "Preparation B-1 · Liquid-based preparation",
        f"Adequacy {SECOND}",
    ):
        assert text.count(item) == 1
    for private in (NOTE, "318.00700", "Synthetic block.", "screener", "A1-1"):
        assert private not in text


def test_preview_and_signed_version_require_their_own_access(
    client, ready, identified, signer, screener, viewer_signer, clinic, other_clinic, clinic_site
):
    case = ready
    client.force_login(screener)
    denied = client.get(sign_url(case))
    assert denied.status_code == 403
    access(denied, screener, case)

    client.force_login(signer)
    shown = client.get(sign_url(case))
    access(shown, signer, case, AccessKind.RECORD)
    assert shown.status_code == 200 and no_patient_value(shown.content.decode())
    preview = section(shown.content.decode())
    assert FIRST in preview and "Original review" not in preview and "Corrected by" not in preview
    reviewed_material(text_of(preview))
    assert 'id="report-gross-heading"' not in shown.content.decode()
    issued = sign(signer, case, seen=seen_on(shown))
    version = ReportVersion.objects.get(pk=issued.pk)
    page = version_url(issued.number)
    pdf = reverse("reports:download", args=[issued.number])
    limited = client.get(page)
    assert limited.status_code == 200 and "Content not shown" in limited.content.decode()
    assert (
        FIRST not in limited.content.decode()
        and "report-cytology-heading" not in limited.content.decode()
    )
    access(limited, signer, version, AccessKind.RECORD)
    refused = client.get(pdf)
    assert refused.status_code == 403
    access(refused, signer, version)

    client.force_login(viewer_signer)
    revealed = client.get(page)
    access(revealed, viewer_signer, version, AccessKind.RECORD, AccessKind.REVEALED)
    assert revealed.status_code == 200
    panel = section(revealed.content.decode())
    assert FIRST in panel and "Original review" in panel
    reviewed_material(text_of(panel))
    downloaded = client.get(pdf)
    access(downloaded, viewer_signer, version, AccessKind.FILE)
    assert downloaded.status_code == 200 and downloaded["Content-Type"] == "application/pdf"
    assert downloaded.content == bytes(ReportFile.objects.with_pdf().get(version=version).pdf)
    reviewed_material(" ".join(poppler(downloaded.content, "-layout").decode().split()))

    url = reverse("portal:download", args=[issued.number])
    ordering = reader(clinic, "ordering-example")
    client.force_login(ordering)
    portal = client.get(url)
    assert portal.status_code == 200 and portal.content == downloaded.content
    access(portal, ordering, version, AccessKind.FILE, capacity=AccessCapacity.CLIENT)
    for outsider in (
        reader(other_clinic, "another-example"),
        reader(clinic, "site-only", clinic_site),
    ):
        client.force_login(outsider)
        denied = client.get(url)
        assert denied.status_code == 404
        access(denied, outsider, version)


@pytest.mark.confirmation
def test_first_reveal_checks_apply_to_the_preparations_and_pdf(
    client, ready, signer, viewer_signer
):
    issued = sign(signer, ready)
    version = ReportVersion.objects.get(pk=issued.pk)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(viewer_signer)
    shown = client.get(version_url(issued.number))
    assert reverse("account-confirm-reveal") in shown.content.decode()
    assert (
        "report-cytology-heading" not in shown.content.decode()
        and FIRST not in shown.content.decode()
    )
    access(shown, viewer_signer, version, AccessKind.RECORD)
    answer = client.get(reverse("reports:download", args=[issued.number]))
    assert answer.status_code == 302 and answer["Location"].startswith(
        reverse("account-confirm-reveal")
    )
    access(answer, viewer_signer, version)


def test_an_amended_adequacy_stays_with_its_signer_and_the_original_preparation_review(
    ready, signer, viewer_signer, make_user, django_assert_num_queries, settings
):
    case = ready
    writer = grant_sign_out(make_user("example-writer", "pathologist"))
    settings.TIME_ZONE = "Asia/Kathmandu"
    first = sign(signer, case)
    added = addendum(writer, case, first)
    before = {
        issue.pk: (
            version_pdf(viewer_signer, issue.number)[1],
            version_content(viewer_signer, issue.number),
        )
        for issue in (first, added)
    }
    review_time = content.laboratory_display(content.local_instant(first.signed_at))
    settings.TIME_ZONE = "Europe/Berlin"
    corrected = amendment(
        viewer_signer, case, added, values=[("adequacy:A", REVISED)], reason=REASON
    )
    revised = amendment(signer, case, corrected, values=[("site:B", "Updated source")])
    later = addendum(writer, case, revised, text="Another synthetic finding.")
    settings.TIME_ZONE = "Pacific/Auckland"
    for issue in (first, added, corrected, revised, later):
        body = version_content(viewer_signer, issue.number)
        facts, pdf = version_pdf(viewer_signer, issue.number)
        stored = ReportVersion.objects.select_related("signoff").get(pk=issue.pk)
        assert signoffs.intact(stored.signoff)
        signed = signoffs.signed(stored.signoff)["record"]
        assert signed["pdf_sha256"] == facts.pdf_sha256 == sha256(pdf).hexdigest()
        assert signed["content_sha256"] == content.checksum(content.canonical(body))
        if issue.pk in before:
            assert (pdf, body) == before[issue.pk]
        with django_assert_num_queries(0):
            screen_html = render_page(body)
        printed = " ".join(poppler(pdf, "-layout").decode().split())
        updated = issue in (corrected, revised, later)
        source = "Updated source" if issue in (revised, later) else "Source two"
        for text in (text_of(screen_html), printed):
            assert f"A, B. Source one; {source}" in text and "Example grouped finding." in text
            assert "Gross description" not in text
            reviewed_material(text)
            assert (
                f"Original review Report version {first.number} "
                f"Reviewed by signer Reviewed at {review_time}" in text
            )
            assert text.count("Original review") == 1
            assert (
                text.index("A. Source one")
                < text.index("Preparation A-1")
                < text.index("Preparation A1")
            )
            assert (
                text.index("Checked slides")
                < text.index(f"B. {source}")
                < text.index("Preparation B-1")
            )
            assert (" ".join(FIRST.split()) in text) is not updated
            assert (" ".join(REVISED.split()) in text) is updated
            if issue in (added, corrected, revised, later):
                assert "Addendum signed" in text and signoffs.name_of(writer) in text
            if updated:
                assert text.count(f"Corrected in {corrected.number}") == 1
                assert f"Corrected by {signoffs.name_of(viewer_signer)}" in text
                assert (
                    f"Corrected at {corrected.signed_at:%Y-%m-%d %H:%M:%S.%f} (UTC+00:00)" in text
                )
                assert text.index("Corrected at") < text.index(f"B. {source}")
            else:
                assert "Corrected in" not in text
        if updated:
            assert (
                f'data-vr-exact-instant="{content.iso_instant(corrected.signed_at)}"' in screen_html
            )


def test_rejected_part_keeps_its_disposition_without_review_or_adequacy(
    cyto_case,
    cyto_parts,
    screener,
    histotechnologist,
    he,
    supervisor,
    signer,
    lab,
    accessioner,
    reason,
    viewer_signer,
):
    a, b = cyto_parts
    details(screener, a, FIRST)
    details(screener, b, SECOND)
    done(histotechnologist, cyto_case, direct(screener, a, he, "smear"))
    screen(screener, cyto_case)
    issue = raised(accessioner, cyto_case, reason, b)
    decided(accessioner, issue, "reject", reviewed_material=True)
    diagnose(cyto_case, signer, supervisor, parts=[a.pk])
    issued = sign(signer, cyto_case)
    doc = version_content(viewer_signer, issued.number)
    pdf = version_pdf(viewer_signer, issued.number)[1]
    for text in (text_of(render_page(doc)), " ".join(poppler(pdf, "-layout").decode().split())):
        assert text.count("B. Source two") == 1 and SECOND not in text
        assert "Preparation A-1 · Smear" in text
        assert "Specimen condition and disposition B. Source two" in text
        assert "Condition Container was leaking. Decision Rejected" in text
        assert "Disposition Specimen reviewed at receipt." in text
        assert "Internal decision note" not in text and "Gross description" not in text


def test_long_multilingual_adequacy_is_painted_and_wraps_in_the_stored_pdf(
    ready, signer, viewer_signer
):
    first = sign(signer, ready)
    line = "Ħəlena -> E\u0301chantillon"
    rows = [f"Δ{i:03} example" for i in range(85)]
    long_word = "Ж" * 750
    value = "\n".join([line, *rows, long_word, "End of assessment."])
    assert len(value) <= 2000
    issued = amendment(viewer_signer, ready, first, values=[("adequacy:A", value)], reason=REASON)
    doc = version_content(viewer_signer, issued.number)
    assert escape(value) in section(render_page(doc))
    pdf = version_pdf(viewer_signer, issued.number)[1]
    pages = poppler(pdf, "-layout").decode().rstrip("\f").split("\f")
    assert len(pages) >= 3
    for index, page in enumerate(pages, start=1):
        assert ready.number in page and issued.number in page
        assert f"Page {index} of {len(pages)}" in page
    printed = "\n".join(pages)
    assert [row.strip() for row in printed.splitlines() if row.strip().startswith("Δ")] == rows
    assert printed.count("Ж") == len(long_word) and render.composed(line) in printed
    assert any(
        proof._painted_as(row, render.composed(line), 400) for row in painted.painted_lines(pdf)
    )
    assert (
        printed.index("End of assessment.") < printed.index("Corrected by") < printed.index(SECOND)
    )
    assert "Amendment signed by" in pages[-1] and f"End of report {issued.number}" in pages[-1]
    margin = 16 * 72 / 25.4
    for page in ElementTree.fromstring(poppler(pdf, "-bbox")).findall(".//{*}page"):
        width, height = float(page.get("width")), float(page.get("height"))
        for word in page.findall(".//{*}word"):
            assert margin - 0.5 <= float(word.get("xMin")) <= float(word.get("xMax"))
            assert float(word.get("xMax")) <= width - margin + 0.5
            assert 0 <= float(word.get("yMin")) <= float(word.get("yMax")) <= height + 0.5
