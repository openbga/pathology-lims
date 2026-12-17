"""Review and submit a synthetic panel through the ordinary further-work pages."""

import pytest
from django.urls import reverse

from accounts.roles import SIGN_OUT_CAPABILITY
from catalog import services as catalog
from core.models import AccessKind, AccessRecord, AuditEvent
from further_work.models import Order, PanelOrder
from histology.microtomy import prepare_from_part
from histology.tests.test_staining_services import done
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import sign

from .test_domain_followup import issued as issued
from .test_domain_followup import synthetic_pdf as synthetic_pdf
from .test_pages import _token, _url
from .test_panels import new_panel, revise
from .test_panels import panel as panel

pytestmark = pytest.mark.django_db

REASON = "Group the synthetic requests from this source."


def _fields(response, slide, **overrides):
    fields = {"token": _token(response), "source": f"block:{slide.block_id}", "reason": REASON}
    return fields | overrides


def _assert_no_orders():
    assert not Order.objects.exists()
    assert not PanelOrder.objects.exists()
    assert not AuditEvent.objects.filter(action="further_work.ordered").exists()


def test_no_current_panel_keeps_individual_ordering_available(client, slide_case, signer):
    case, _ = slide_case
    client.force_login(signer)
    launch = client.get(_url("order", case.pk))
    assert launch.status_code == 200
    assert b"No marker panels are available." in launch.content
    assert b"Kind of work" in launch.content
    response = client.get(_url("order-panel", case.pk, 1))
    assert response.status_code == 200
    assert b"Panel unavailable" in response.content
    assert b'<form class="vr-form"' not in response.content
    _assert_no_orders()


def test_no_material_empty_state_and_a_direct_slide_source(
    client, assigned, signer, panel, histotechnologist, he
):
    part = assigned.parts.get(sequence=1)
    client.force_login(signer)
    url = _url("order-panel", assigned.pk, panel.pk)
    empty = client.get(url)
    assert empty.status_code == 200 and b"No available source" in empty.content
    assert b'<form class="vr-form"' not in empty.content

    (direct,) = prepare_from_part(
        actor=histotechnologist,
        case_id=assigned.pk,
        part_id=part.pk,
        first=1,
        count=1,
        kind="smear",
        stain=he.pk,
    )
    done(histotechnologist, assigned, direct)
    get = client.get(url)
    assert "(direct slide) · Part A, revision" in get.content.decode()
    post = client.post(url, _fields(get, direct, source=f"slide:{direct.pk}"))
    assert post.status_code == 302
    assert list(Order.objects.values_list("slide_id", "block_id")) == [(direct.pk, None)] * 2


def test_group_review_and_details_project_only_the_scoped_frozen_choices(
    client, slide_case, signer, panel, supervisor, punch
):
    case, slide = slide_case
    case_id = case.pk
    client.force_login(signer)
    url = _url("order-panel", case_id, panel.pk)
    assert url in client.get(_url("order", case_id)).content.decode()
    access_records = AccessRecord.objects.filter(
        kind=AccessKind.HISTORY, object_id=str(case_id), patient_at_read_id=case.patient_id
    )
    start = access_records.count()
    get = client.get(url)
    body = get.content.decode()
    assert get.status_code == 200 and access_records.count() == start + 1
    assert body.index("BETA") < body.index("ALPHA")
    assert "In situ hybridization" in body and "Immunohistochemistry" in body
    assert "Example GROUP (GROUP), revision 1" in body
    assert "Part A, revision" in body and f"{punch.name} ({punch.code}), revision" in body
    assert "data-vr-kept" not in body
    assert 'id="id_target_id"' not in body
    assert 'id="id_replaces_id"' not in body
    assert "no-store" in get["Cache-Control"]

    post = client.post(url, _fields(get, slide))
    first, second = Order.objects.order_by("sequence")
    assert post.status_code == 302 and post.url == _url("detail", case_id, first.pk)
    assert PanelOrder.objects.count() == 1
    assert (first.panel_position, second.panel_position) == (1, 2)
    assert AuditEvent.objects.filter(action="further_work.ordered", actor=signer).count() == 2
    assert access_records.count() == start + 1

    catalog.update_procedure(
        actor=supervisor,
        procedure_id=punch.pk,
        expected_revision=punch.revision,
        name="Revised synthetic procedure",
        reason="Clarify the example.",
    )
    for own, sibling in ((first, second), (second, first)):
        detail = client.get(_url("detail", case_id, own.pk))
        body = detail.content.decode()
        assert f"{punch.name} ({punch.code}), revision {punch.revision}" in body
        assert "Revised synthetic procedure" not in body
        assert "Example GROUP (GROUP), revision 1" in body
        assert f"{own.panel_position} of 2" in body
        assert _url("detail", case_id, sibling.pk) in body
        assert REASON in body
    assert access_records.count() == start + 3
    history = client.get(reverse("signout:case", args=[case_id])).content.decode()
    assert history.count("Panel Example GROUP (GROUP), revision 1") == 2
    assert "1 of 2" in history and "2 of 2" in history
    assert history.count(f"{case.number}-FWORK-1") >= 3
    assert REASON not in history
    assert client.get(_url("detail", case_id + 1, second.pk)).status_code == 404


def test_invalid_reviewed_input_is_kept_only_until_the_procedure_changes(
    client, slide_case, signer, panel, supervisor, punch
):
    case, slide = slide_case
    client.force_login(signer)
    url = _url("order-panel", case.pk, panel.pk)
    fields = _fields(client.get(url), slide, source="")
    invalid = client.post(url, fields)
    assert invalid.status_code == 200
    assert invalid.context["form"].has_error("source", "required")
    assert invalid.context["form"]["token"].value() == fields["token"]
    assert invalid.context["form"]["reason"].value() == REASON
    assert not invalid.context["stale"]
    _assert_no_orders()

    catalog.update_procedure(
        actor=supervisor,
        procedure_id=punch.pk,
        expected_revision=punch.revision,
        name="Revised synthetic procedure",
        reason="Clarify the example.",
    )
    for changes in ({}, {"source": f"block:{slide.block_id}"}):
        stale = client.post(url, fields | changes)
        assert stale.status_code == 200 and stale.context["stale"]
        assert stale.context["form"] is None
        assert b"Reload panel form" in stale.content
        assert (
            REASON.encode() not in stale.content and fields["token"].encode() not in stale.content
        )
    _assert_no_orders()


def test_wrong_panel_token_is_stale_and_exact_authorized_retry_survives_retirement(
    client, slide_case, signer, panel, supervisor, pathologist
):
    case, slide = slide_case
    case_id = case.pk
    client.force_login(signer)
    first_url = _url("order-panel", case_id, panel.pk)
    second_panel = new_panel(
        supervisor, "DIFFERENT", [member.stain_revision for member in panel.members.all()]
    )
    second_url = _url("order-panel", case_id, second_panel.pk)
    fields = _fields(client.get(first_url), slide)
    wrong_panel = client.post(second_url, fields)
    assert wrong_panel.context["stale"] and REASON.encode() not in wrong_panel.content
    individual_token = _token(client.get(_url("order", case_id)))
    assert client.post(second_url, fields | {"token": individual_token}).context["stale"]
    _assert_no_orders()

    original = client.post(first_url, fields)
    assert original.status_code == 302
    revise(supervisor, panel, is_active=False)
    assert b"Panel unavailable" in client.get(first_url).content
    repeated = client.post(first_url, fields)
    assert repeated.status_code == 302 and repeated.url == original.url
    changed = client.post(first_url, fields | {"reason": "This reason changes the request."})
    assert changed.status_code == 200 and changed.context["stale"]
    assert b"This reason changes" not in changed.content
    client.force_login(pathologist)
    assert client.post(first_url, fields).status_code == 403
    assert PanelOrder.objects.count() == 1
    assert AuditEvent.objects.filter(action="further_work.ordered").count() == 2


def test_sign_out_changes_the_review_and_target_authority_is_rechecked(
    client, slide_case, signer, panel, synthetic_pdf, histotechnologist
):
    case, slide = slide_case
    client.force_login(signer)
    url = _url("order-panel", case.pk, panel.pk)
    unsigned = _fields(client.get(url), slide)
    version = sign(signer, case)
    overtaken = client.post(url, unsigned)
    assert overtaken.context["stale"] and overtaken.context["form"] is None
    _assert_no_orders()

    signed = _fields(client.get(url), slide)
    missing = client.post(url, signed)
    assert missing.context["form"].has_error("target_id", "required")
    assert b"Choose a report version." in missing.content and REASON.encode() in missing.content
    assert not missing.context["stale"]
    invalid = client.post(url, signed | {"target_id": version.pk + 1})
    assert invalid.context["stale"] and REASON.encode() not in invalid.content
    _assert_no_orders()

    signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    assert client.post(url, signed | {"target_id": version.pk}).status_code == 403
    client.force_login(histotechnologist)
    assert client.get(url).status_code == 403
    _assert_no_orders()


def test_explicit_signed_target_commits_the_whole_panel_and_portal_cannot_read(
    client, issued, signer, panel, clinic, make_user
):
    case, slide, version = issued
    client.force_login(signer)
    url = _url("order-panel", case.pk, panel.pk)
    get = client.get(f"{url}?target={version.pk}")
    assert not get.context["form"]["target_id"].value()
    fields = _fields(get, slide, target_id=version.pk)
    post = client.post(url, fields)
    assert post.status_code == 302
    assert set(Order.objects.values_list("target_id", flat=True)) == {version.pk}
    assert Order.objects.count() == 2
    client.force_login(make_user("example-panel-portal", client=clinic))
    assert client.get(url).status_code == 403
    assert client.post(url, fields).status_code == 403
    assert client.get(post.url).status_code == 403
