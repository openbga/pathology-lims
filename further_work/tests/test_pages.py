"""Use real storage and locked services through the order and action pages."""

import pytest
from django.urls import reverse

from core.models import AccessKind, AccessRecord, AuditEvent
from further_work import services
from further_work.models import EventKind, Kind, Order
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import grant_sign_out, sign
from signout.services import assign_case

from .test_domain import action, placement
from .test_domain_followup import controlled_order
from .test_domain_followup import issued as issued
from .test_domain_followup import synthetic_pdf as synthetic_pdf

pytestmark = pytest.mark.django_db


def _url(route, *ids):
    return reverse(f"further_work:{route}", args=ids)


def _token(response):
    return response.context["form"].initial["token"]


def _order_fields(case, slide, token, **values):
    return {
        "token": token,
        "source": f"block:{slide.block_id}",
        "kind": Kind.LEVEL,
        "revision_id": slide.stain_revision_id,
        "reason": "Review requested one additional output.",
    } | values


def _submit(client, kind, order, **fields):
    url = _url(kind, order.case_id, order.pk)
    get = client.get(url)
    assert get.status_code == 200
    return client.post(url, {"token": _token(get), **fields})


def test_place_from_review_and_read_populated_history(
    client, slide_case, signer, histotechnologist
):
    case, slide = slide_case
    client.force_login(signer)
    order_url = _url("order", case.pk)
    review = client.get(reverse("signout:case", args=[case.pk]))
    assert order_url in review.content.decode()
    draft = client.get(reverse("signout:diagnosis-edit", args=[case.pk, case.diagnoses.get().pk]))
    assert order_url in draft.content.decode()
    get = client.get(order_url)
    assert get.status_code == 200
    assert f"{case.number}-A1" in get.content.decode()
    assert AccessRecord.objects.filter(
        kind=AccessKind.HISTORY, object_id=str(case.pk), patient_at_read_id=case.patient_id
    ).exists()
    fields = _order_fields(case, slide, _token(get), kind=Kind.UNSTAINED, revision_id="")
    post = client.post(order_url, fields)
    assert post.status_code == 302
    order = Order.objects.get()
    detail_url = _url("detail", case.pk, order.pk)
    assert post.url == detail_url
    client.force_login(histotechnologist)
    assert _submit(client, "produce", order).url == detail_url
    detail = client.get(detail_url)
    assert detail.status_code == 200
    body = detail.content.decode()
    assert "Output recorded" in body and "Order completed" in body
    assert histotechnologist.get_username() in body
    assert f"{case.number}-A1-2" in body
    assert order.events.filter(kind=EventKind.COMPLETED).count() == 1
    assert AuditEvent.objects.filter(
        action="further_work.completed", actor=histotechnologist
    ).exists()
    assert client.get(_url("detail", case.pk + 1, order.pk)).status_code == 404


def test_bad_input_preserves_original_claim_and_stale_forms_do_not_overwrite(
    client, slide_case, signer, histotechnologist
):
    case, slide = slide_case
    client.force_login(signer)
    order_url = _url("order", case.pk)
    reviewed = _token(client.get(order_url))
    fields = _order_fields(case, slide, reviewed)
    invalid = client.post(order_url, fields | {"revision_id": ""})
    assert invalid.status_code == 200
    assert "Choose a stain for this kind of work." in invalid.content.decode()
    assert invalid.context["form"]["token"].value() == reviewed
    assert fields["reason"] in invalid.content.decode()

    order = services.place(**placement(case, slide, signer))
    stale = client.post(order_url, fields)
    assert stale.status_code == 200
    assert "Reload order form" in stale.content.decode()
    assert fields["reason"] not in stale.content.decode()
    assert Order.objects.count() == 1

    cancel = _url("cancel", case.pk, order.pk)
    cancel_token = _token(client.get(cancel))
    services.produce(**action(histotechnologist, order, "produce"))
    stale = client.post(cancel, {"token": cancel_token, "reason": "This stale text is dropped."})
    assert stale.status_code == 200
    assert "Review the order again" in stale.content.decode()
    assert "This stale text is dropped" not in stale.content.decode()
    assert not order.events.filter(kind=EventKind.CANCELLED).exists()
    assert _submit(client, "cancel", order, reason="Duplicate request.").status_code == 302
    assert order.events.get(kind=EventKind.CANCELLED).reason == "Duplicate request."


def test_denial_after_role_loss_and_portal_denial(
    client, slide_case, signer, pathologist, histotechnologist, make_user, clinic
):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    order_url = _url("order", case.pk)
    detail_url = _url("detail", case.pk, order.pk)
    cancel_url = _url("cancel", case.pk, order.pk)
    client.force_login(pathologist)
    assert client.get(order_url).status_code == 403
    assert client.get(detail_url).status_code == 200
    client.force_login(histotechnologist)
    assert client.get(cancel_url).status_code == 403
    produce_url = _url("produce", case.pk, order.pk)
    token = _token(client.get(produce_url))
    histotechnologist.groups.clear()
    assert client.post(produce_url, {"token": token}).status_code == 403
    assert not order.events.exists()
    client.force_login(make_user("example-portal", client=clinic))
    assert client.get(detail_url).status_code == 403


def test_signed_order_requires_report_version_and_keeps_the_reviewed_input(client, issued, signer):
    case, slide, version = issued
    client.force_login(signer)
    order_url = _url("order", case.pk)
    get = client.get(order_url)
    assert get.context["form"].fields["target_id"].required
    fields = _order_fields(case, slide, _token(get), target_id="")

    refused = client.post(order_url, fields)
    assert refused.status_code == 200
    form = refused.context["form"]
    assert form.has_error("target_id", "required")
    assert 'id="id_target_id_error"><li>Choose a report version.</li>' in refused.content.decode()
    assert not refused.context["stale"]
    for name in ("token", "source", "kind", "revision_id", "reason"):
        assert str(form[name].value()) == str(fields[name])
    assert not Order.objects.exists()
    assert not AuditEvent.objects.filter(action="further_work.ordered").exists()

    assert client.post(order_url, fields | {"target_id": version.pk}).status_code == 302
    assert Order.objects.get().target_id == version.pk


def test_unsigned_order_form_overtaken_by_first_sign_out_requires_fresh_review(
    client, slide_case, signer, synthetic_pdf
):
    case, slide = slide_case
    client.force_login(signer)
    order_url = _url("order", case.pk)
    get = client.get(order_url)
    assert not get.context["form"].fields["target_id"].required
    fields = _order_fields(case, slide, _token(get))

    signed = sign(signer, case)
    for changes in ({}, {"target_id": signed.pk}):
        stale = client.post(order_url, fields | changes)
        assert stale.status_code == 200
        assert stale.context["stale"]
        body = stale.content.decode()
        assert "Reload order form" in body
        assert "Choose a report version." not in body
        assert fields["reason"] not in body
        assert fields["token"] not in body
    assert not Order.objects.exists()
    assert not AuditEvent.objects.filter(action="further_work.ordered").exists()


def test_signed_order_preselects_exact_target_and_links_only_reportable_completion(
    client, issued, signer, pathologist, histotechnologist
):
    case, slide, version = issued
    order_url = _url("order", case.pk)
    client.force_login(pathologist)
    assert client.get(order_url).status_code == 403
    client.force_login(grant_sign_out(pathologist))
    get = client.get(f"{order_url}?target={version.pk}")
    assert get.status_code == 200
    assert get.context["form"]["target_id"].value() == version.pk
    assert client.get(f"{order_url}?target=0").context["form"]["target_id"].value() is None
    post = client.post(
        order_url,
        _order_fields(
            case, slide, _token(get), target_id=version.pk, kind=Kind.UNSTAINED, revision_id=""
        ),
    )
    assert post.status_code == 302
    order = Order.objects.get(target=version)
    assert order.ordered_by == pathologist and order.assignment_id is None
    client.force_login(histotechnologist)
    assert _submit(client, "produce", order).status_code == 302
    completion = order.events.get(kind=EventKind.COMPLETED)
    review = client.get(reverse("signout:case", args=[case.pk]))
    assert [row.pk for row in review.context["further_work_awaiting"]] == [order.pk]
    assert not review.context["further_work_history"]
    assert not client.get(post.url).context["addendum_url"]
    client.force_login(signer)
    detail = client.get(post.url)
    assert detail.context["addendum_url"] == (
        reverse("reports:add_addendum", args=[version.number]) + f"?completion={completion.pk}"
    )
    assert f"{case.number}-FWORK-1-1" in detail.content.decode()
    assert _submit(client, "invalidate", order, reason="Review a fresh output.").status_code == 302
    assert not client.get(post.url).context["addendum_url"]


def test_signed_run_redraw_never_echoes_identifier_and_requires_exact_match(
    client, issued, signer, supervisor, histotechnologist
):
    case, _, _ = issued
    order = controlled_order(issued, signer, supervisor)
    client.force_login(histotechnologist)
    assert _submit(client, "produce", order).status_code == 302
    assert (
        _submit(client, "start", order, stainer="Example instrument", fluorescent="no").status_code
        == 302
    )
    scan_url = _url("scan", case.pk, order.pk)
    token = _token(client.get(scan_url))
    raw = "Z" * 129
    refused = client.post(scan_url, {"token": token, "identifier": raw})
    assert refused.status_code == 200
    assert raw not in refused.content.decode()
    assert not order.events.filter(kind=EventKind.SCANNED).exists()

    assert (
        client.post(scan_url, {"token": token, "identifier": "EXAMPLE-MISMATCH"}).status_code == 302
    )
    detail = client.get(_url("detail", case.pk, order.pk))
    assert "Did not match" in detail.content.decode()
    assert "EXAMPLE-MISMATCH" not in detail.content.decode()
    assert _submit(client, "scan", order, identifier=f"{case.number}-FWORK-1-1").status_code == 302
    assert (
        _submit(
            client, "end", order, control_reference="EXAMPLE-CONTROL", reaction="acceptable"
        ).status_code
        == 302
    )
    assert _submit(client, "check", order).status_code == 302
    assert order.events.get(kind=EventKind.COMPLETED).output_number == 1


def test_reassignment_revokes_the_prior_pathologists_reviewed_cancel_and_order(
    client, slide_case, signer, supervisor, pathologist
):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    client.force_login(signer)
    cancel_url = _url("cancel", case.pk, order.pk)
    order_url = _url("order", case.pk)
    to_cancel = {"token": _token(client.get(cancel_url)), "reason": "Example cancellation."}
    to_order = _order_fields(case, slide, _token(client.get(order_url)))
    assign_case(
        actor=supervisor,
        case_id=case.pk,
        pathologist=pathologist.pk,
        seen=order.assignment_id,
        reason="Example assignment changed.",
    )
    assert client.post(cancel_url, to_cancel).status_code == 403
    assert client.post(order_url, to_order).status_code == 403
    assert not order.events.exists()
    assert Order.objects.count() == 1
    client.force_login(pathologist)
    assert (
        _submit(client, "cancel", order, reason="Example cancellation by new owner.").status_code
        == 302
    )
    assert order.events.get().actor == pathologist
    order.refresh_from_db()
    assert order.ordered_by == signer
