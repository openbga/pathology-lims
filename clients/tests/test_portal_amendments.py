"""Clients see and download the exact signed versions available to their account."""

import re

import pytest

from clients import portal_cases
from clients.tests.test_portal_cases import detail, pdf, reads
from clients.tests.test_portal_cases import portal as portal
from clients.tests.test_portal_cases import reader as reader
from clients.tests.test_portal_home import figures, home, linked
from reports.models import ReportFile
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - issue genuine signed versions
from reports.tests.conftest import IDENTIFIER_VALUE, sign

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]


def stored_pdf(version):
    return bytes(ReportFile.objects.with_pdf().get(version_id=version.pk).pdf)


def signed_table(response):
    return (
        response.content.decode().split('aria-label="Signed reports"', 1)[1].split("</table>", 1)[0]
    )


def test_replacement_chain_separates_latest_shared_and_added_findings(
    portal, reader, drafted, signer, viewer_signer
):
    original = sign(signer, drafted)
    original_pdf = stored_pdf(original)
    older = addendum(signer, drafted, original, text="Synthetic additional finding still applies.")
    to_replace = addendum(viewer_signer, drafted, older, text="Synthetic second addition.")
    replaced_pdf = stored_pdf(to_replace)
    corrected = amendment(signer, drafted, original, reason="Synthetic correction reason.")
    revised_addition = amendment(
        signer, drafted, to_replace, values=(("site:A", "Synthetic replacement site"),)
    )
    revised_again = amendment(
        signer, drafted, revised_addition, values=(("site:A", "Synthetic corrected site"),)
    )
    latest = addendum(signer, drafted, older, text="Synthetic addition with the amended context.")
    versions = (latest, revised_again, revised_addition, corrected, to_replace, older, original)

    def report_queue(key):
        return {row.current: row.report_kind for row in linked(portal, figures(home(portal))[key])}

    additional = {
        latest.number: "Addendum",
        revised_again.number: "Amended report",
        revised_addition.number: "Amended report",
        corrected.number: "Amended report",
        to_replace.number: "Addendum",
        older.number: "Addendum",
    }
    additions_key = "addenda-and-amended-reports"
    assert report_queue(additions_key) == additional
    assert report_queue("new-reports") == {**additional, original.number: "Original"}

    response = portal.get(detail(drafted))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    table = signed_table(response)
    rows = dict(re.findall(r'<tr id="report-([^"]+)"[^>]*>(.*?)</tr>', table, flags=re.S))
    assert list(rows) == [version.number for version in versions]
    assert "Latest" in rows[latest.number] and table.count("Latest") == 1
    assert "Current shared findings" in rows[revised_again.number]
    assert table.count("Current shared findings") == 1
    assert "Added findings still apply" in rows[revised_again.number]
    assert "Earlier shared context" in rows[older.number]
    assert "Added findings still apply" in rows[older.number]
    assert "Earlier shared context" not in rows[latest.number]
    assert "Current for its findings" not in table
    assert all(
        private not in table
        for private in (
            IDENTIFIER_VALUE,
            "Synthetic additional finding",
            "Synthetic second addition",
            "Synthetic correction reason",
            "Synthetic corrected site",
        )
    )
    assert ">Replaces</th>" in table and ">Replaced by</th>" in table
    for previous, replacement in (
        (original, corrected),
        (to_replace, revised_addition),
        (revised_addition, revised_again),
    ):
        assert "Replaced</span>" in rows[previous.number]
        assert "Added findings still apply" not in rows[previous.number]
        assert f'href="#report-{replacement.number}"' in rows[previous.number]
        assert f'href="#report-{previous.number}"' in rows[replacement.number]
    assert f'href="#report-{older.number}"' in rows[to_replace.number]
    assert f'href="#report-{older.number}"' in rows[latest.number]

    for version in versions:
        assert rows[version.number].count(f'href="{pdf(version)}"') == 1
    assert report_queue("new-reports") == {}
    assert report_queue(additions_key) == additional
    opened = reads(reader).filter(object_type="reports.reportversion")
    assert set(opened.filter(kind="record").values_list("object_id", flat=True)) == {
        str(version.pk) for version in versions
    }
    for version, preserved in ((original, original_pdf), (to_replace, replaced_pdf)):
        download = portal.get(pdf(version))
        assert download.status_code == 200
        assert download.content == preserved
        assert "private" in download["Cache-Control"] and "no-store" in download["Cache-Control"]
    assert set(opened.filter(kind="file").values_list("object_id", flat=True)) == {
        str(original.pk),
        str(to_replace.pk),
    }


def test_partial_visibility_withholds_the_hidden_target_replacement_and_signer(
    portal, reader, drafted, signer, viewer_signer, monkeypatch
):
    original = sign(signer, drafted)
    hidden = addendum(viewer_signer, drafted, original)
    replacement = amendment(signer, drafted, hidden)
    scope = portal_cases.portal_versions

    monkeypatch.setattr(
        portal_cases, "portal_versions", lambda user: scope(user).exclude(pk=hidden.pk)
    )
    response = portal.get(detail(drafted))
    assert response.status_code == 200
    for private in (hidden.number, hidden.signer):
        assert private.encode() not in response.content
    assert b"Replaces</th>" not in response.content and b"Replaced by</th>" not in response.content
    assert "Added findings still apply" not in signed_table(response)
    assert pdf(replacement).encode() in response.content
    assert portal.get(pdf(hidden)).status_code == 404

    monkeypatch.setattr(
        portal_cases, "portal_versions", lambda user: scope(user).exclude(pk=replacement.pk)
    )
    response = portal.get(detail(drafted))
    assert response.status_code == 200
    assert replacement.number.encode() not in response.content
    table = signed_table(response)
    assert "Replaced by</th>" not in table and "Current shared findings" not in table
    assert pdf(hidden).encode() in response.content
    assert portal.get(pdf(replacement)).status_code == 404

    monkeypatch.setattr(portal_cases, "portal_versions", scope)
    response = portal.get(detail(drafted))
    assert response.status_code == 200
    table = signed_table(response)
    assert "Replaced by</th>" in table and "Added findings still apply" in table
    assert portal.get(pdf(replacement)).status_code == 200
    assert set(
        reads(reader)
        .filter(object_type="reports.reportversion", kind="file")
        .values_list("object_id", flat=True)
    ) == {str(replacement.pk)}
