"""The label field, bench links, record destinations and station checks as staff see them."""

import re

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from accounts.models import KeptDraft
from cases.closing import CLOSED_PAGE, CLOSED_POST
from cases.tests import issued
from core.models import AccessKind, AccessRecord, AuditEvent
from core.security_headers import DEFAULT_PERMISSIONS_POLICY
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides
from histology.services import add_blocks, withdraw_block
from reports.tests.conftest import sign
from stations.models import Inventory, Scan
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db


def url(case, station, source=None):
    return reverse("stations:check", kwargs=target(case, station, source))


def token(response, key="form"):
    form = response.context[key]
    assert not form.is_bound
    return form["token"].value()


def submit(client, path, page, identifier):
    return client.post(path, {"token": token(page), "identifier": identifier})


def start_data(response):
    return {"action": "start", "token": token(response, "inventory_form")}


def content(response):
    assert response.status_code == 200
    return response.content.decode().split("<main ")[1].split("</main>")[0]


def reads(response):
    return list(
        AccessRecord.objects.filter(
            request_ref=response["X-Request-ID"], kind=AccessKind.RECORD, object_type="cases.case"
        ).values_list("object_id", flat=True)
    )


def test_scan_opens_the_record_and_the_destination_notes_its_read(client, case, material, billing):
    client.force_login(billing)
    path = reverse("stations:scan")
    for suffix, route, anchor in [
        ("", "cases:detail", ""),
        ("-A", "cases:detail", f"part-{material.part.pk}"),
        ("-A1", "histology:case", f"block-{material.block.pk}"),
        ("-A1-1", "histology:slides", f"slide-{material.slide.pk}"),
        ("-A-1", "histology:slides", f"slide-{material.direct.pk}"),
        ("-A1-2", "histology:slides", f"slide-{material.aside.pk}"),
    ]:
        page = client.get(path)
        assert reads(page) == []
        found = submit(client, path, page, case.number + suffix)
        assert found.status_code == 302
        assert found["Location"] == reverse(route, args=[case.pk], fragment=anchor or None)
        assert found["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
        assert reads(found) == []
        opened = client.get(found["Location"])
        assert reads(opened) == [str(case.pk)]
        if anchor:
            assert content(opened).count(f'id="{anchor}"') == 1
    assert Scan.objects.filter(actor=billing, station="lookup", outcome="found").count() == 6


@pytest.mark.parametrize(
    "role", ["portal", "no-role", "billing", "pathologist", "histotechnologist", "supervisor"]
)
def test_only_the_right_roles_have_links_and_can_submit(
    client, make_user, clinic, role, case, material
):
    if role == "portal":
        actor = make_user("outside", client=clinic)
    else:
        actor = make_user("reader", *([] if role == "no-role" else [role]))
    client.force_login(actor)
    staff = role not in {"portal", "no-role"}
    gross = role in {"supervisor", "pathologist"}
    cut = role in {"supervisor", "histotechnologist"}
    general = reverse("stations:scan")
    assert client.get(general).status_code == (200 if staff else 403)
    if not staff:
        assert client.post(general, {}).status_code == 403
    for route, station, source, allowed in [
        ("case", "grossing", material.part, gross),
        ("case", "embedding", material.block, cut),
        ("slides", "microtomy", material.part, cut),
        ("slides", "microtomy", material.block, cut),
        ("staining-case", "staining", material.slide, cut),
        ("staining-case", "assembly", case, cut),
    ]:
        path = url(case, station, source)
        if staff:
            bench = client.get(reverse(f"histology:{route}", args=[case.pk]))
            assert (f'href="{path}"' in content(bench)) is allowed
        page = client.get(path)
        assert page.status_code == (200 if allowed else 403)
        if allowed:
            assert reads(page) == [str(case.pk)]
            assert page.context["page_documentation"]["id"] == f"stations-{station}"
        else:
            assert client.post(path, {}).status_code == 403
            assert page["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
            assert reads(page) == []
    assert not Scan.objects.exists() and not Inventory.objects.exists()


def test_links_and_station_scope_follow_live_material_and_role_changes(
    client, case, another_case, material, histotechnologist, supervisor
):
    user = histotechnologist
    client.force_login(user)
    old = url(case, "embedding", material.uncut)
    stale = client.get(old)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=1,
        reason="Synthetic withdrawal.",
    )
    rejected = url(case, "staining", material.slide)
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=material.slide.pk,
        expected_revision=1,
        reason="Synthetic rejection.",
        to_cut_again=False,
    )
    aside = url(case, "staining", material.aside)
    assert old not in content(client.get(reverse("histology:case", args=[case.pk])))
    staining = content(client.get(reverse("histology:staining-case", args=[case.pk])))
    assert rejected not in staining and aside not in staining
    for missing in [
        old,
        rejected,
        aside,
        url(another_case, "embedding", material.block),
        url(case, "assembly", another_case),
        reverse("stations:check", args=[2**63, "embedding", "block", material.block.pk]),
    ]:
        response = client.get(missing)
        assert response.status_code == 404 and not reads(response)
        assert response["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    response = submit(client, old, stale, f"{case.number}-A2")
    assert response.status_code == 302 and response.url == reverse("cases:detail", args=[case.pk])
    assert Scan.objects.get().outcome == "stale"
    assert response["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    for suffix, anchor in [
        ("A2", f"block-{material.uncut.pk}"),
        ("A1-1", f"slide-{material.slide.pk}"),
    ]:
        path = reverse("stations:scan")
        assert submit(client, path, client.get(path), f"{case.number}-{suffix}").url.endswith(
            f"#{anchor}"
        )
    path = url(case, "embedding", material.block)
    page = client.get(path)
    user.groups.clear()
    assert submit(client, path, page, f"{case.number}-A1").status_code == 403
    assert not Scan.objects.filter(outcome="matched").exists()


def test_no_identifier_is_trimmed_truncated_kept_or_echoed(
    client, case, material, supervisor, patient, caplog
):
    client.force_login(supervisor)
    private = "SYNTHETIC-PERSONAL-VALUE"
    for path in [reverse("stations:scan"), url(case, "embedding", material.block)]:
        assert resolve(path).func.handles_patient_information
        page = client.get(path)
        for invalid in [
            private,
            "",
            None,
            f"{case.number}-A1 ",
            f"{case.number}-A1\x00",
            f"{case.number}-A1" + "1" * 1000,
            [private, f"{case.number}-A1"],
            "A1",
        ]:
            data = {"token": token(page)}
            if invalid is not None:
                data["identifier"] = invalid
            current = client.post(path, data)
            assert token(current) != token(page)
            html = content(current)
            assert "No record found. Scan the full identifier again." in html
            assert private not in current.content.decode() + str(current.headers)
            assert patient.number not in html and "Zzcasefamily" not in html
            assert 'method="post"' in html and "novalidate" in html and "data-vr-keep" not in html
            [field] = re.findall(r'<input [^>]*name="identifier"[^>]*>', html)
            assert "maxlength" not in field and 'value="' not in field
            assert 'autocomplete="off"' in field and "autofocus" in field
            assert 'aria-invalid="true"' in field and 'aria-describedby="scan-result ' in field
            page = current
    assert Scan.objects.filter(outcome="unknown", scanned_id=None).count() == 16
    assert not KeptDraft.objects.exists()
    assert private not in str(list(AuditEvent.objects.values())) + caplog.text


def test_only_the_scan_response_with_a_control_allows_camera_and_never_caches(
    case, material, histotechnologist, settings
):
    client = Client(enforce_csrf_checks=True)
    general = reverse("stations:scan")
    station = url(case, "microtomy", material.uncut)
    assert client.get(general)["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    client.force_login(histotechnologist)
    policy = "default-src 'self'; frame-ancestors 'none'; object-src 'none'"
    settings.CONTENT_SECURITY_POLICY = policy
    for path in [general, station]:
        page = client.get(path)
        assert "data-vr-scan-camera" in content(page)
        assert page["Permissions-Policy"] == (
            "camera=(self), microphone=(), geolocation=(), payment=(), usb=()"
        )
        assert page["Content-Security-Policy"] == policy and page["X-Frame-Options"] == "DENY"
        assert "private" in page["Cache-Control"] and "no-store" in page["Cache-Control"]
        refused = submit(client, path, page, case.number)
        assert refused.status_code == 403
        assert refused["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
        assert client.put(path)["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY
    assert not Scan.objects.exists()
    checked = client.post(
        station,
        {
            "token": token(page),
            "identifier": f"{case.number}-A2",
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        },
    )
    assert "No slides recorded" in content(checked)
    assert "Check source again" in content(checked)
    for inactive in [
        checked,
        client.get(url(case, "assembly")),
        client.get(reverse("histology:staining-case", args=[case.pk])),
        client.get(reverse("histology:slides", args=[case.pk])),
        client.get(reverse("cases:detail", args=[case.pk])),
    ]:
        assert "data-vr-scan-camera" not in content(inactive)
        assert inactive["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY


def test_bad_evidence_does_not_count_and_response_has_fresh_form(
    client, case, material, supervisor
):
    client.force_login(supervisor)
    for path in [reverse("stations:scan"), url(case, "embedding", material.block)]:
        page = client.get(path)
        original = token(page)
        for value in [None, [original, original], "x" * 513, original + " "]:
            data = {"identifier": f"{case.number}-A1"}
            if value is not None:
                data["token"] = value
            answer = client.post(path, data)
            assert "form is out of date" in content(answer) and token(answer) != original
    assert not Scan.objects.exists()


def test_partner_mismatch_reads_both_cases_and_keeps_the_source_until_reset(
    client, case, material, another_case, plain_assistant
):
    client.force_login(plain_assistant)
    path = url(case, "grossing", material.part)
    container = submit(client, path, client.get(path), material.part.label)
    assert "Scan a cassette" in content(container)
    partner = another_case.parts.get().label
    mismatch = submit(client, path, container, partner)
    assert sorted(reads(mismatch)) == sorted([str(case.pk), str(another_case.pk)])
    assert "Mismatch" in content(mismatch) and partner in content(mismatch)
    assert f"{case.number}-A1" in content(mismatch) and f"{case.number}-A2" in content(mismatch)
    unknown = submit(client, path, mismatch, "Unrecognized")
    assert reads(unknown) == [str(case.pk)]
    for _ in range(2):
        matched = submit(client, path, unknown, f"{case.number}-A1")
        assert "Match" in content(matched) and "Source verified" in content(matched)
    assert Scan.objects.filter(confirmed_id=container.context["page"].confirmed).count() == 3
    assert client.get(path).context["page"].confirmed is None


def test_no_child_and_empty_assembly_leave_navigation_without_a_scan(
    client, case, parts, supervisor
):
    client.force_login(supervisor)
    path = url(case, "grossing", parts[0])
    empty = submit(client, path, client.get(path), parts[0].label)
    assert "No cassettes recorded" in content(empty)
    assert "Check source again" in content(empty) and 'name="identifier"' not in content(empty)
    page = client.get(url(case, "assembly"))
    assert "No slides for review" in content(page) and "Start inventory" not in content(page)
    assert page["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY


@pytest.mark.parametrize("closed", ["cancelled", "signed_out"])
def test_closed_station_refuses_post_but_general_scan_can_still_open_the_record(
    client, drafted, signer, supervisor, renderer, closed
):
    case = drafted
    part = case.parts.first()
    path = url(case, "grossing", part)
    client.force_login(supervisor)
    page = client.get(path)
    if closed == "cancelled":
        issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    else:
        sign(signer, case)
    refused = submit(client, path, page, part.label)
    assert refused.status_code == 302 and refused.url == reverse("cases:detail", args=[case.pk])
    assert refused["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY and not Scan.objects.exists()
    if closed == "signed_out":
        assert [str(m) for m in get_messages(refused.wsgi_request)] == [
            f"{CLOSED_POST.format(status='Signed out')} Case {case.number}."
        ]
    lookup = reverse("stations:scan")
    result = submit(client, lookup, client.get(lookup), case.number)
    assert result.url == refused.url


def test_bench_link_queries_do_not_grow_per_block_or_slide(client, case, supervisor, material, he):
    client.force_login(supervisor)
    paths = [
        reverse(f"histology:{route}", args=[case.pk])
        for route in ("case", "slides", "staining-case")
    ]

    def budget(path):
        with CaptureQueriesContext(connection) as queries:
            links = content(client.get(path)).count('href="/scan/')
        return len(queries), links

    client.get(paths[0])  # set first-use preferences
    before = [budget(path) for path in paths]
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=material.part.pk,
        first_number=3,
        blocks=["Synthetic block"] * 10,
    )
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 10)],
        kind="initial",
        stain=he.pk,
    )
    for path, (limit, count) in zip(paths, before, strict=True):
        queries, links = budget(path)
        assert links == count + 10
        assert queries <= limit


@pytest.mark.parametrize("closed", ["Signed out", "Cancelled"])
@pytest.mark.parametrize("recorded", [True, False])
def test_a_redirect_after_closure_does_not_log_an_unseen_mismatch(
    client, drafted, another_case, supervisor, signer, renderer, monkeypatch, recorded, closed
):
    from stations import views

    client.force_login(supervisor)
    path = url(drafted, "grossing", drafted.parts.first())
    page = client.get(path)
    display = views._display

    def close_before_return(*args, **kwargs):
        response = display(*args, **kwargs)
        if closed == "Cancelled":
            issued.cancel_case(actor=supervisor, case_id=drafted.pk, reason="Synthetic duplicate.")
        else:
            sign(signer, drafted)
        return response

    monkeypatch.setattr(views, "_display", close_before_return)
    if recorded:
        response = submit(client, path, page, another_case.number)
        assert Scan.objects.get().outcome == "mismatch"
        message = CLOSED_PAGE
    else:
        response = client.post(path, {"token": "invalid", "identifier": another_case.number})
        assert not Scan.objects.exists()
        message = CLOSED_POST
    assert [str(m) for m in get_messages(response.wsgi_request)] == [
        f"{message.format(status=closed)} Case {drafted.number}."
    ]
    assert response.status_code == 302 and response.url == reverse(
        "cases:detail", args=[drafted.pk]
    )
    assert not reads(response)
    assert response["Permissions-Policy"] == DEFAULT_PERMISSIONS_POLICY


def test_cancelled_material_leads_to_the_case_only(client, case, material, supervisor):
    client.force_login(supervisor)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    path = reverse("stations:scan")
    for suffix in ["A1", "A1-1", "A-1"]:
        response = submit(client, path, client.get(path), f"{case.number}-{suffix}")
        assert response.status_code == 302 and response.url == reverse(
            "cases:detail", args=[case.pk]
        )
