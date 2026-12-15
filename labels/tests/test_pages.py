"""Direct addresses, browser evidence and the private label PDF response."""

from urllib.parse import urlencode

import pytest
from django.test import Client
from django.urls import reverse

from cases.tests.conftest import PASSWORD
from cases.tests.test_correction_services import cancel
from core import reveal_confirmation
from core.models import AccessKind, AccessRecord
from core.signoffs import name_of
from cytology.tests.conftest import screener as screener
from cytology.tests.test_gynecology_history import gynecology_case as gynecology_case
from histology.cytology import record_direct
from histology.tests.helpers import accession_case
from histology.tests.test_cytology import direct_args
from histology.tests.test_gynecology_slides import recorded_parts as recorded_parts
from labels.models import LabelIssue, LabelKind, LabelLayout
from labels.render import MAX_PAGES
from labels.tests.helpers import configure
from labels.tests.test_services import pdf_text
from tests.test_navigation import region, sidebar_current

pytestmark = pytest.mark.django_db


def bench_url(case):
    return reverse("labels:print", args=[case.pk, "container"])


def data_from(response, *indices, reason=""):
    options = response.context["options"]
    return {
        "expected_revision": options.layout.revision,
        "items": [options.items[index].token for index in indices],
        "reason": reason,
    }


def test_direct_routes_require_sign_in_scope_and_real_type(
    client, case, supervisor, make_user, clinic
):
    configure(supervisor)
    url = bench_url(case)
    layout_paths = [
        reverse("labels:layout-list"),
        reverse("labels:layout-detail", args=["container"]),
        reverse("labels:layout-edit", args=["container"]),
    ]
    for path in [url, *layout_paths]:
        assert client.get(path).status_code == 302
    assert client.post(url).status_code == 302

    for user in (
        make_user("labels-billing", "billing", grant=True),
        make_user("labels-portal", "supervisor", client=clinic, grant=True),
    ):
        client.force_login(user)
        for path in [url, *layout_paths]:
            assert client.get(path).status_code == 403
        assert client.post(url, {"expected_revision": 1}).status_code == 403
        assert client.post(layout_paths[-1], {"expected_revision": 1}).status_code == 403

    client.force_login(supervisor)
    assert client.get(reverse("labels:print", args=[case.pk, "unknown"])).status_code == 404
    assert client.get(reverse("labels:print", args=[2**63, "container"])).status_code == 404
    assert client.get(reverse("labels:layout-detail", args=["unknown"])).status_code == 404
    assert not LabelIssue.objects.exists()


def test_either_bench_discovers_labels_but_only_supervisor_sees_layouts(
    client, case, histotechnologist, plain_assistant, supervisor, billing
):
    for user in (histotechnologist, plain_assistant, supervisor, billing):
        client.force_login(user)
        for route, kind in (("histology:case", "container"), ("histology:slides", "slide")):
            page = client.get(reverse(route, args=[case.pk]))
            href = reverse("labels:print", args=[case.pk, kind])
            if user == billing:
                assert href not in page.content.decode()
            else:
                assert f'href="{href}">Print labels</a>' in page.content.decode()
        if user != supervisor:
            assert client.get(reverse("labels:layout-list")).status_code == 403

    client.force_login(plain_assistant)
    page = client.get(bench_url(case))
    assert b"Ask a supervisor to set the container label layout" in page.content
    assert b"Open label PDF" not in page.content.split(b"</main>")[0]
    assert AccessRecord.objects.filter(
        account=plain_assistant, kind=AccessKind.RECORD, object_id=str(case.pk)
    ).exists()
    assert not LabelIssue.objects.exists()


def assert_bench_return(client, page, *, section, list_url, bench_url, bench_label, number):
    assert page.status_code == 200
    header = page.content.decode().split("</main>")[0]
    crumbs = region(page.content, '<nav aria-label="Breadcrumb">')
    assert f'href="{list_url}">{section}</a>' in crumbs
    assert f'href="{bench_url}">{number}</a>' in crumbs
    assert f'href="{bench_url}">{bench_label}</a>' in header
    assert sidebar_current(page) == [section]
    assert client.get(list_url).status_code == 200
    assert client.get(bench_url).status_code == 200


def test_grossing_only_assistant_can_print_a_gynecologic_slide_and_return_to_slides(
    client, plain_assistant, supervisor, screener, recorded_parts, he, renderer
):
    part, _ = recorded_parts
    case = part.case
    record_direct(**direct_args(screener, part, he, "smear"))
    configure(supervisor, LabelKind.SLIDE)
    client.force_login(plain_assistant)

    slides = reverse("histology:slides", args=[case.pk])
    label = reverse("labels:print", args=[case.pk, LabelKind.SLIDE])
    assert f'href="{label}">Print labels</a>'.encode() in client.get(slides).content
    page = client.get(label)
    assert_bench_return(
        client,
        page,
        section="Cases",
        list_url=reverse("cases:list"),
        bench_url=slides,
        bench_label="Slides page",
        number=case.number,
    )
    issued = client.post(label, data_from(page, 0))
    assert issued.status_code == 200 and issued["Content-Type"] == "application/pdf"
    assert "no-store" in issued["Cache-Control"]
    assert f"{case.number}-A-1" in pdf_text(issued.content)
    assert LabelIssue.objects.get().actor == plain_assistant
    assert client.get(reverse("histology:case", args=[case.pk])).status_code == 404


def test_supervisor_uses_the_case_slides_return_on_every_gynecologic_label_tab(
    client, supervisor, gynecology_case
):
    case = gynecology_case
    client.force_login(supervisor)
    label = reverse("labels:print", args=[case.pk, LabelKind.SLIDE])
    page = client.get(label)
    for kind in LabelKind:
        label = reverse("labels:print", args=[case.pk, kind])
        tabs = region(page.content, '<nav class="vr-section-tabs" aria-label="Label types">')
        assert f'href="{label}"' in tabs
        page = client.get(label)
        tabs = region(page.content, '<nav class="vr-section-tabs" aria-label="Label types">')
        assert f'href="{label}" aria-current="page">{kind.label} labels</a>' in tabs
        assert_bench_return(
            client,
            page,
            section="Cases",
            list_url=reverse("cases:list"),
            bench_url=reverse("histology:slides", args=[case.pk]),
            bench_label="Slides page",
            number=case.number,
        )


def test_closed_gynecologic_label_post_links_to_the_readable_case(
    client, supervisor, plain_assistant, gynecology_case
):
    case = gynecology_case
    configure(supervisor)
    client.force_login(plain_assistant)
    label_url = bench_url(case)
    slides_url = reverse("histology:slides", args=[case.pk])
    case_url = reverse("cases:detail", args=[case.pk])
    opened = client.get(label_url)
    assert opened.status_code == 200
    assert f'href="{slides_url}">{case.number}</a>' in region(
        opened.content, '<nav aria-label="Breadcrumb">'
    )

    cancel(supervisor, case)

    closed = client.post(label_url, data_from(opened, 0))
    assert closed.status_code == 200
    assert b"This case closed before the PDF could open." in closed.content
    assert f'href="{case_url}">{case.number}</a>' in region(
        closed.content, '<nav aria-label="Breadcrumb">'
    )
    assert f'href="{case_url}">Case page</a>'.encode() in closed.content
    assert client.get(case_url).status_code == 200
    assert client.get(slides_url).status_code == 404
    assert client.get(label_url).status_code == 404
    assert not LabelIssue.objects.exists()


@pytest.mark.parametrize(
    ("kind", "section", "list_route", "bench_route", "bench_label"),
    [
        (LabelKind.CONTAINER, "Grossing", "queue", "case", "Grossing page"),
        (LabelKind.SLIDE, "Microtomy", "microtomy", "slides", "Slides page"),
    ],
)
def test_ordinary_labels_keep_their_bench_return(
    client, case, supervisor, kind, section, list_route, bench_route, bench_label
):
    client.force_login(supervisor)
    assert_bench_return(
        client,
        client.get(reverse("labels:print", args=[case.pk, kind])),
        section=section,
        list_url=reverse(f"histology:{list_route}"),
        bench_url=reverse(f"histology:{bench_route}", args=[case.pk]),
        bench_label=bench_label,
        number=case.number,
    )


def test_layout_form_saves_and_refuses_stale_state_with_input_kept(client, supervisor):
    client.force_login(supervisor)
    details = reverse("labels:layout-detail", args=["container"])
    edit = reverse("labels:layout-edit", args=["container"])
    data = {
        "width_mm": "57.25",
        "height_mm": "32.50",
        "barcode": "qr",
        "expected_revision": 0,
        "reason": "Stock measured at the bench.",
    }
    assert client.get(edit).context["form"]["width_mm"].value() is None
    assert client.post(edit, data)["Location"] == details

    stale = client.post(edit, data | {"reason": "Stock checked a second time.", "width_mm": "60"})
    assert b"Load current settings" in stale.content
    assert b"Stock checked a second time." in stale.content
    assert stale.context["form"]["expected_revision"].value() == "0"
    assert stale.context["form"]["width_mm"].value() == "60"
    assert LabelLayout.objects.count() == 1

    assert (
        client.post(
            edit, data | {"expected_revision": 1, "width_mm": "60", "reason": "Stock changed."}
        )["Location"]
        == details
    )
    page = client.get(details)
    for value in ("57.25 × 32.5 mm", "60 × 32.5 mm", "Stock changed.", name_of(supervisor)):
        assert value in page.content.decode()
    assert [row["title"] for row in page.context["history"]] == ["Revision 2", "Revision 1"]
    assert len(page.context["history"]) == 2
    assert all(row["at"] for row in page.context["history"])


def test_get_never_issues_and_post_serves_private_inline_pdf(
    case, patient, plain_assistant, supervisor, renderer
):
    configure(supervisor)
    browser = Client(enforce_csrf_checks=True)
    browser.force_login(plain_assistant)
    url = bench_url(case)
    page = browser.get(url)
    post = data_from(page, 0)
    assert patient.family_name.encode() not in page.content
    assert browser.get(url, post)["Content-Type"].startswith("text/html")
    assert browser.head(url).status_code == 200
    assert browser.post(url, post).status_code == 403
    assert not LabelIssue.objects.exists()

    response = browser.post(url, post | {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert (
        response["Content-Disposition"] == f'inline; filename="{case.number}-container-labels.pdf"'
    )
    assert "private" in response["Cache-Control"] and "no-store" in response["Cache-Control"]
    assert response["Pragma"] == "no-cache"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
    text = pdf_text(response.content)
    assert f"{case.number}-A" in text and patient.family_name not in text
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()
    issue = LabelIssue.objects.get()
    assert issue.actor == plain_assistant and issue.ordinal == 1


def test_stale_issue_refreshes_evidence_and_never_retries_a_partial_selection(
    client, case, supervisor, plain_assistant, renderer
):
    configure(supervisor)
    client.force_login(plain_assistant)
    url = bench_url(case)
    page = client.get(url)
    stale = data_from(page, 0, 1, reason="Keep this replacement reason.")
    first = client.post(url, data_from(page, 0))
    assert first["Content-Type"] == "application/pdf"

    refused = client.post(url, stale)
    assert b"The labels changed." in refused.content
    assert b"Keep this replacement reason." in refused.content
    assert refused.content.count(b'type="submit" form="label-print-form"') == 1
    assert refused.content.count(b'id="label-print-form"') == 1
    assert list(refused.context["selected"]) == []
    assert refused.context["options"].items[0].issued == 1
    assert (
        b'name="items"' in refused.content
        and b" checked" not in refused.content.split(b"</main>")[0]
    )
    assert LabelIssue.objects.count() == 1

    invalid = client.post(url, stale | {"reason": "x" * 1001})
    assert b"select the labels again" in invalid.content
    assert b"at most 1000 characters" in invalid.content
    assert len(invalid.context["form"]["reason"].value()) == 1001
    assert not invalid.context["selected"]
    assert LabelIssue.objects.count() == 1

    configure(supervisor, expected_revision=1, width_mm=LabelLayout.objects.get().width_mm + 1)
    revised = client.post(url, data_from(refused, 0))
    assert b"This label layout changed." in revised.content
    assert revised.context["form"]["expected_revision"].value() == 2
    assert list(revised.context["selected"]) == []
    assert LabelIssue.objects.count() == 1

    no_reason = client.post(url, data_from(revised, 0))
    assert b"Give a reason." in no_reason.content
    assert no_reason.context["selected"] == data_from(revised, 0)["items"]
    reprint = client.post(url, data_from(revised, 0, reason="Label torn at the bench."))
    assert reprint["Content-Type"] == "application/pdf"
    history = client.get(url)
    assert b"Label torn at the bench." in history.content
    assert name_of(plain_assistant).encode() in history.content
    assert f"Reprint · {case.number}-A".encode() in history.content
    assert LabelIssue.objects.get(ordinal=2).layout.revision == 2


@pytest.mark.confirmation
def test_named_pdf_checks_the_capability_then_confirms_then_records_the_read(
    client, case, patient, assistant, plain_assistant, supervisor, make_user, renderer, fresh_limits
):
    configure(supervisor, include_name=True)
    reveal_confirmation.save_rule(
        actor=make_user("labels-admin", "admin"),
        first_reveal=True,
        expected_revision=0,
        reason="Shared station.",
    )
    url = bench_url(case)
    client.force_login(plain_assistant)
    page = client.get(url)
    assert b"Permission required" in page.content
    assert b"label-print-form" not in page.content
    assert client.post(url, data_from(page, 0)).status_code == 403

    client.logout()
    assert (
        client.post(
            reverse("account_login"), {"login": assistant.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    page = client.get(url)
    assert patient.family_name.encode() not in page.content
    assert b'form="label-print-form">Open PDF with patient name</button>' in page.content
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()

    confirm = reverse("account-confirm-reveal")
    posted = client.post(page.context["post_url"], data_from(page, 0))
    assert posted["Location"] == f"{confirm}?{urlencode({'next': url})}"
    assert not LabelIssue.objects.exists()
    assert not AccessRecord.objects.filter(kind=AccessKind.REVEALED).exists()

    done = client.post(confirm, {"next": url, "confirm_password": PASSWORD})
    assert done["Location"] == url
    assert client.get(url).status_code == 200
    assert not LabelIssue.objects.exists()
    pdf = client.post(page.context["post_url"], data_from(page, 0))
    assert pdf["Content-Type"] == "application/pdf"
    assert patient.family_name in pdf_text(pdf.content)
    assert patient.family_name not in pdf["Content-Disposition"]
    record = AccessRecord.objects.get(kind=AccessKind.REVEALED)
    assert (record.account, record.capacity, record.object_type, record.object_id) == (
        assistant,
        AccessRecord.Capacity.LABORATORY,
        "patients.patient",
        str(patient.pk),
    )


def test_one_part_with_over_200_containers_cannot_issue_a_partial_pdf(
    client, accessioner, accession_args, supervisor, plain_assistant
):
    configure(supervisor)
    args = accession_args()
    args["parts"][0]["containers"] = MAX_PAGES + 1
    case = accession_case(actor=accessioner, **args)
    client.force_login(plain_assistant)
    url = bench_url(case)
    page = client.get(url)
    assert b"This part exceeds the 200-page limit." in page.content
    assert b"Open label PDF" not in page.content.split(b"</main>")[0]
    refusal = client.post(url, data_from(page, 0))
    assert b"Choose between 1 and 200 labels for one PDF." in refusal.content
    assert not LabelIssue.objects.exists()
