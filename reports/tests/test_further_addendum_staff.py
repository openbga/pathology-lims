"""Staff order links, addendum review and authorized delivery of a synthetic result."""

import pytest
from django.test.html import parse_html
from django.urls import reverse

from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from clients.tests.test_portal_cases import detail, pdf, reads
from core.models import AccessCapacity, AccessKind, AccessRecord
from further_work import services as work
from further_work.models import Order
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from reports.models import ADDENDUM_RESULTS_MAX, ReportFile, ReportVersion
from reports.services import ADDENDUM_CHANGED
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, sign
from reports.tests.further_addenda import REASON, RESULTS, TEXT, complete, issue, request_for, step
from reports.tests.test_addendum_staff import claim, report, start
from reports.tests.test_copy_notices import reader
from reports.tests.test_further_addendum import linked as linked

pytestmark = pytest.mark.django_db


def linked_url(target, selected):
    return reverse("reports:add_addendum", args=[target.number], query={"completion": selected.pk})


def elements(node, tag):
    for child in node:
        if isinstance(child, str):
            continue
        if child.name == tag:
            yield child
        yield from elements(child, tag)


def review(client, url, **fields):
    return client.post(url, {"step": "preview", "text": TEXT, "results": RESULTS, **fields})


def confirm(client, url, seen, **fields):
    return client.post(
        url,
        {
            "step": "confirm",
            "text": TEXT,
            "results": RESULTS,
            "seen": seen,
            "confirm_password": PASSWORD,
            **fields,
        },
    )


def test_link_is_kept_on_error_edit_and_fresh_confirmation(
    client, signer, histotechnologist, slide_case, identified, synthetic_pdf
):
    case, _ = slide_case
    first = sign(signer, case)
    selected = complete(signer, histotechnologist, case, first)
    secret = with_authenticator(signer)
    client.force_login(signer)
    url = linked_url(first, selected)
    order = reverse("further_work:detail", args=[case.pk, selected.order_id])
    entry = client.get(url)
    assert entry.status_code == 200
    assert f'href="{order}"' in entry.content.decode()
    assert selected.output.encode() in entry.content
    assert entry.context["form"].fields["results"].required
    assert not client.get(start(first.number)).context["form"].fields["results"].required
    limit = ADDENDUM_RESULTS_MAX - len(selected.prefix)
    assert f'maxlength="{limit}"' in entry.content.decode()
    for value in (" \u00a0", "x" * (limit + 1)):
        response = review(client, url, results=value)
        assert response.context["form"].has_error("results")
        assert response.context["form"]["text"].value() == TEXT
        assert response.context["preview"] is None
        assert f'action="{url}"' in response.content.decode()
        assert f'maxlength="{limit}"' in response.content.decode()

    reviewed = review(client, url)
    seen = claim(reviewed)
    edited = confirm(client, url, seen, edit="1")
    assert edited.context["form"]["results"].value() == RESULTS
    assert b'name="seen"' not in edited.content
    reviewed = review(client, url)
    seen = claim(reviewed)
    refused = confirm(client, url, seen, confirm_code=wrong_code(secret))
    assert refused.context["form"].has_error("confirm_code")
    assert refused.context["form"]["confirm_password"].value() is None
    assert refused.context["form"]["confirm_code"].value() is None
    assert claim(refused) == seen
    for response in (entry, reviewed, edited, refused):
        assert "no-store" in response["Cache-Control"]
        assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
        body = response.content.decode()
        assert f'action="{url}"' in body and "data-vr-forget-content" in body
        for private in (PASSWORD, identified.family_name, IDENTIFIER_VALUE, REASON):
            assert private not in body
        assert (
            AccessRecord.objects.filter(
                request_ref=response.wsgi_request.request_id,
                object_type="cases.case",
                object_id=str(case.pk),
                kind=AccessKind.HISTORY,
                capacity=AccessCapacity.LABORATORY,
                patient_at_read_id=case.patient_id,
            ).count()
            == 1
        )
    assert reviewed.context["preview"].results == selected.prefix + RESULTS
    assert reviewed.context["form"]["results"].value() == RESULTS
    assert not ReportVersion.objects.filter(further_completion__isnull=False).exists()
    issued = confirm(client, url, seen, confirm_code=code_for(secret))
    made = ReportVersion.objects.get(further_completion_id=selected.pk)
    assert issued.status_code == 302 and issued["Location"] == report(made.number)
    assert b"Completion unavailable" in client.get(url).content


def test_forged_or_lost_selection_never_issues_and_withdrawal_hides_the_form(
    linked, client, signer, histotechnologist, drafted
):
    case, first, selected = linked
    other = sign(signer, drafted)
    next_work = complete(signer, histotechnologist, case, first)
    client.force_login(signer)
    url = linked_url(first, selected)
    seen = claim(review(client, url))
    for suffix in ("", "+1", "0", "-3", str(2**63), "9" * 60, "1&completion=2"):
        assert client.get(f"{start(first.number)}?completion={suffix}").status_code == 404
    for wrong in (linked_url(other, selected), linked_url(addendum(signer, case, first), selected)):
        assert client.get(wrong).status_code == 404
        assert confirm(client, wrong, seen).status_code == 404
    seen = claim(review(client, url))
    for wrong in (start(first.number), linked_url(first, next_work)):
        refused = confirm(client, wrong, seen)
        assert ADDENDUM_CHANGED in refused.content.decode()
        assert refused.context["preview"] is None
    order = Order.objects.get(pk=selected.order_id)
    work.invalidate(**step(signer, order, "invalidate"), reason="Synthetic withdrawal.")
    refused = confirm(client, url, seen)
    assert b"Completion unavailable" in refused.content
    assert (
        b'name="confirm_password"' not in refused.content
        and RESULTS.encode() not in refused.content
    )
    assert not ReportVersion.objects.filter(further_completion__isnull=False).exists()


def test_replaced_target_requires_a_new_review_and_replacements_keep_staff_links(
    linked, client, signer, viewer_signer, histotechnologist
):
    case, original, selected = linked
    client.force_login(signer)
    old_url = linked_url(original, selected)
    seen = claim(review(client, old_url))
    replacement = amendment(viewer_signer, case, original)
    blocked = confirm(client, old_url, seen)
    fresh_url = linked_url(replacement, selected)
    assert f'href="{fresh_url}"' in blocked.content.decode()
    assert b'name="confirm_password"' not in blocked.content
    assert not ReportVersion.objects.filter(further_completion__isnull=False).exists()
    fresh = review(client, fresh_url)
    assert b"Version on the order" in fresh.content
    assert fresh.context["preview"].target_number == replacement.number
    issued = confirm(client, fresh_url, claim(fresh))
    added = ReportVersion.objects.get(further_completion_id=selected.pk)
    assert issued.status_code == 302 and added.supplements_id == replacement.pk
    corrected = amendment(viewer_signer, case, added, values=(("site:A", "Synthetic correction"),))
    unrelated = addendum(signer, case, corrected)
    order = reverse("further_work:detail", args=[case.pk, selected.order_id])
    for version in (original, replacement, added, corrected):
        staff = client.get(report(version.number))
        body = staff.content.decode()
        new_order = reverse("further_work:order", args=[case.pk], query={"target": version.pk})
        assert f'href="{order}"' in body
        assert (f'href="{new_order}"' in body) == (version in (replacement, corrected))
        assert bool(staff.context["reported"]) == (version in (added, corrected))
        assert bool(staff.context["requested"]) == (version in (original, replacement))
        # Help includes both labels even on versions that have no linked order.
        (main,) = elements(parse_html(body), "main")
        terms = list(elements(main, "dt"))
        assert any("Results from order" in term for term in terms) == (
            version in (added, corrected)
        )
        assert any("Further-work orders" in term for term in terms) == (
            version in (original, replacement)
        )
        assert RESULTS not in body and REASON not in body
        assert (
            AccessRecord.objects.filter(
                request_ref=staff.wsgi_request.request_id,
                object_type="cases.case",
                object_id=str(case.pk),
                kind=AccessKind.HISTORY,
                patient_at_read_id=case.patient_id,
            ).count()
            == 1
        )
    assert order not in client.get(report(unrelated.number)).content.decode()
    client.force_login(histotechnologist)
    facts = client.get(report(corrected.number))
    assert order.encode() in facts.content
    assert reverse("further_work:order", args=[case.pk]).encode() not in facts.content
    assert client.get(fresh_url).status_code == 403


def test_portal_receives_only_the_frozen_pdf_and_a_case_number_notice(
    linked,
    signer,
    client,
    clinic,
    other_clinic,
    locmem,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    case, target, selected = linked
    account = reader(clinic, "signed-result")
    with django_capture_on_commit_callbacks(execute=True):
        issued = issue(signer, case, target, selected.pk)
    notice = Notice.objects.get(object_id=issued.pk, recipient=account)
    assert notice.data == {} and notice.reference == case.number
    (message,) = mailoutbox
    assert "Addendum ready" in message.subject and case.number in message.body
    assert not message.attachments
    client.force_login(account)
    page = client.get(detail(case))
    assert page.status_code == 200 and pdf(issued).encode() in page.content
    for private in (selected.number, REASON, TEXT, RESULTS):
        assert private not in page.content.decode() + message.subject + message.body
    assert client.get(report(issued.number)).status_code == 404
    assert client.get(linked_url(target, selected)).status_code == 403
    available = client.get(pdf(issued))
    assert available.status_code == 200
    assert bytes(ReportFile.objects.with_pdf().get(version_id=issued.pk).pdf) == available.content
    assert (
        reads(account)
        .filter(kind=AccessKind.FILE, object_type="reports.reportversion", object_id=str(issued.pk))
        .exists()
    )
    client.force_login(reader(other_clinic, "unrelated"))
    assert client.get(pdf(issued)).status_code == 404


def test_open_order_blocks_sign_out_and_cancellation_stales_the_page(
    client, signer, slide_case, synthetic_pdf
):
    case, _ = slide_case
    client.force_login(signer)
    url = reverse("reports:sign", args=[case.pk])
    seen = client.get(url).context["preview"].seen
    order = work.place(**request_for(signer, case))
    blocked = client.get(url)
    assert b"Further work is open" in blocked.content
    assert b'name="confirm_password"' not in blocked.content
    work.cancel(**step(signer, order, "cancel"), reason="Synthetic cancellation.")
    stale = client.post(url, {"seen": seen, "confirm_password": PASSWORD})
    assert b"further work changed" in stale.content
    assert not ReportVersion.objects.exists()
