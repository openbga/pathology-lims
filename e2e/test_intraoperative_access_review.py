"""Read numbered consultation revisions in live activity and signed findings."""

import re
from pathlib import Path
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import Permission
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect

from access_review.models import Finding
from accounts.roles import REVIEW_ACCESS_CAPABILITY
from cases.tests.conftest import PASSWORD
from cases.tests.conftest import accession_args as accession_args
from cases.tests.conftest import accessioner as accessioner
from cases.tests.conftest import clinic as clinic
from cases.tests.conftest import female as female
from cases.tests.conftest import formalin as formalin
from cases.tests.conftest import histotechnologist as histotechnologist
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import patient as patient
from cases.tests.conftest import punch as punch
from cases.tests.conftest import received as received
from cases.tests.conftest import routine as routine
from cases.tests.conftest import supervisor as supervisor
from cases.tests.conftest import surgical as surgical
from histology.tests.conftest import assistant as assistant
from histology.tests.conftest import he as he
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case

pytestmark = pytest.mark.django_db(transaction=True)


def _assert_values_fit(row):
    sizes = row.evaluate(
        r"""tr => [...tr.cells].slice(1, 4).map(cell => {
            const value = cell.firstElementChild;
            const text = document.createTreeWalker(value, NodeFilter.SHOW_TEXT);
            const splitWords = [];
            while (text.nextNode()) {
                for (const word of text.currentNode.data.matchAll(/[\w-]+/g)) {
                    const range = document.createRange();
                    range.setStart(text.currentNode, word.index);
                    range.setEnd(text.currentNode, word.index + word[0].length);
                    if (range.getClientRects().length !== 1) splitWords.push(word[0]);
                }
            }
            return {
                label: cell.dataset.vrLabel,
                cell: cell.getBoundingClientRect().width,
                value: value.getBoundingClientRect().width,
                splitWords
            };
        })"""
    )
    for size in sizes:
        if size["label"] == "Record":
            assert size["value"] >= min(110, size["cell"] * 0.52), size
        assert not size["splitWords"], size


@pytest.mark.parametrize(
    ("width", "theme"), [(360, "light"), (390, "dark"), (1366, "light"), (1366, "dark")]
)
def test_consultation_activity_rows(page, request, width, theme, slide_case, signer, supervisor):
    case, _ = slide_case
    supervisor.user_permissions.add(Permission.objects.get(codename=REVIEW_ACCESS_CAPABILITY))
    call = conversation(signer, case)
    for _ in range(2):
        received = receipt(signer, case)
        reported = result(signer, received, call_id=call.pk)
        reviewed = correlation(signer, reported)
    revisions = {
        "Intraoperative receipt revision": received,
        "Intraoperative preliminary result revision": reported,
        "Intraoperative correlation revision": reviewed,
    }
    page.set_viewport_size({"width": width, "height": 860})
    page.emulate_media(color_scheme=theme)
    sign_in(page, supervisor.username, PASSWORD)
    query = urlencode({"source": "change", "person": signer.pk})
    activity = reverse("access_review:patient", args=[case.patient_id])
    page.goto(f"{activity}?{query}")
    main = page.get_by_role("main")

    def check_rows(label, *, live):
        table = main.get_by_role("table", name=label, exact=True)
        expect(table).to_be_visible()
        for description, revision in revisions.items():
            row = (
                table.get_by_role("row")
                .filter(has_text=description)
                .filter(has=page.get_by_text(f"Key {revision.pk}", exact=True))
            )
            expect(row).to_contain_text(case.number)
            expect(row).to_contain_text("Consultation 2 · revision 1")
            expect(row).to_contain_text(case.patient.number)
            if width < 576:
                expect(row.locator('td[data-vr-label="Record"]')).to_have_count(1)
                expect(row.locator('td[data-vr-label="Patient"]')).to_have_count(1)
                _assert_values_fit(row)
                if live:
                    for link in (signer.username, case.patient.number):
                        box = row.get_by_role("link", name=re.compile(f"^{link}")).bounding_box()
                        assert box and box["height"] >= 44 and box["width"] >= 44, box
                summary = row.get_by_text("References", exact=True)
                assert summary.bounding_box()["height"] >= 44
            if target := request.config.getoption("--screenshots-dir"):
                destination = Path(target)
                destination.mkdir(parents=True, exist_ok=True)
                kind = description.removeprefix("Intraoperative ").removesuffix(" revision")
                row.screenshot(path=destination / f"{label}-{kind}-{width}-{theme}.png")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    check_rows("Activity", live=True)
    main.get_by_role("link", name="Review and sign", exact=True).click()
    field(main, "Findings").fill("Checked the synthetic consultation activity.")
    field(main, "Your password").fill(PASSWORD)
    main.get_by_role("button", name="Sign findings", exact=True).click()
    expect(main.get_by_role("heading", level=1)).to_contain_text("AR-")
    finding = Finding.objects.get()
    check_rows("Signed entries", live=False)

    later = receipt(signer, case)
    page.goto(reverse("access_review:finding", args=[finding.pk]))
    check_rows("Signed entries", live=False)
    later_row = main.get_by_role("row").filter(has_text="Intraoperative receipt revision")
    expect(later_row.get_by_text(f"Key {later.pk}", exact=True)).to_have_count(0)
    assert not page.console_errors
