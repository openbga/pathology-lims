"""Staff send-out pages, with synthetic administrative values and real custody writes."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date
from cases.tests import issued
from core.models import AccessRecord
from custody.models import CustodyEvent
from custody.tests.helpers import edit, move
from histology.tests.test_staining_services import reject
from referrals import dispatch
from referrals.models import Dispatch, ReturnAttempt
from reports.tests.conftest import sign
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_dispatch import sending

pytestmark = pytest.mark.django_db


def url(action, case, entry=None, line=None):
    args = [case.pk]
    if entry is not None:
        args.append(entry.pk)
    if line is not None:
        args.append(line.pk)
    return reverse(f"referrals:dispatch-{action}", args=args)


def field_value(page, key):
    return page.context["form"][key].value()


def draft(page, outside, *items, **fields):
    return {
        "token": field_value(page, "token"),
        "laboratory_revision_id": outside.pk,
        "items": [f"{item._meta.model_name}:{item.pk}" for item in items],
        "test": "  Example study\n  02 / B  ",
        "sent_on": laboratory_date(timezone.now()).isoformat(),
        "carrier": "Synthetic transport",
        "tracking_number": "000028A",
    } | fields


def form_token(page):
    return {"token": field_value(page, "token")}


def is_blocked(page):
    assert page.status_code == 200 and page.context["no_submit"]
    assert page.context["stale"]


def test_review_edit_save_and_retry_preserve_exact_details_and_roster(
    client, supervisor, case, material, outside, another_case
):
    client.force_login(supervisor)
    case_url = reverse("cases:detail", args=[case.pk])
    address = url("create", case)
    panel = client.get(case_url)
    assert b"No send-outs recorded" in panel.content and address.encode() in panel.content
    assert AccessRecord.objects.filter(object_id=str(case.pk), kind="record").count() == 1

    page = client.get(address, headers={"X-VR-Form": "1"})
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert (
        b"Unsigned case" in page.content and outside.address.split(",")[0].encode() in page.content
    )
    post = draft(page, outside, material.block, material.direct)
    review = client.post(address, post)
    assert any(t.name == "referrals/dispatch_review.html" for t in review.templates)
    assert set(review.context["selection"]["items"]) == set(post["items"])
    assert {it.identifier for it in review.context["items"]} == {
        f"{case.number}-A1",
        f"{case.number}-A-1",
    }
    assert not Dispatch.objects.exists()
    confirmed = {"review": field_value(review, "review")}
    edit_form = client.post(address, confirmed | {"action": "edit"})
    assert field_value(edit_form, "test") == post["test"]
    assert field_value(edit_form, "token") == post["token"]
    assert set(field_value(edit_form, "items")) == set(post["items"])
    assert client.post(url("create", another_case), confirmed).status_code == 200
    assert not Dispatch.objects.exists()

    saved = client.post(address, confirmed | {"test": "Unsigned injected value"})
    entry = Dispatch.objects.get()
    assert saved.status_code == 302 and saved.url == url("detail", case, entry)
    assert client.post(address, confirmed).url == saved.url
    assert Dispatch.objects.count() == 1
    initial = entry.revisions.get()
    assert initial.test == post["test"] and initial.tracking_number == post["tracking_number"]
    assert (initial.actor_id, initial.patient_id, initial.target_id) == (
        supervisor.pk,
        case.patient_id,
        None,
    )
    assert {(line.kind, line.item_id) for line in entry.lines.all()} == {
        ("block", material.block.pk),
        ("slide", material.direct.pk),
    }
    detail = client.get(saved.url)
    assert (
        "2 sent · 2 still out".encode() in detail.content
        and b"No return attempts recorded" in detail.content
    )
    assert outside.name.encode() in detail.content
    assert str(supervisor).encode() in detail.content
    assert b"Unsigned case" in detail.content and b"Signed case" not in detail.content
    assert "2 sent · 2 still out".encode() in client.get(case_url).content
    assert (
        AccessRecord.objects.filter(
            object_id=str(case.pk), patient_at_read_id=case.patient_id, kind="history"
        ).count()
        == 4
    )


def test_send_validation_keeps_input_and_never_substitutes_stale_options(
    client,
    supervisor,
    case,
    material,
    outside,
):
    client.force_login(supervisor)
    address = url("create", case)
    current = client.get(address)
    post = draft(current, outside, material.direct)
    for values, field in (
        ({"items": ["block:99999999999"]}, "items"),
        ({"items": ["slide:" + str(material.direct.pk)] * 2}, "items"),
        ({"carrier": ""}, "carrier"),
        ({"laboratory_revision_id": 0}, "laboratory_revision_id"),
        ({"laboratory_revision_id": 2**63}, "laboratory_revision_id"),
        ({"laboratory_revision_id": 99999999999}, "laboratory_revision_id"),
    ):
        bad = client.post(address, post | values)
        assert bad.status_code == 200 and bad.context["form"].errors[field]
        assert field_value(bad, "test") == post["test"]
        assert field_value(bad, "token") == post["token"]
    future = str(laboratory_date(timezone.now()) + timedelta(days=1))
    preview = client.post(address, post | {"sent_on": future})
    bad = client.post(address, {"review": field_value(preview, "review")})
    assert bad.context["form"].errors["sent_on"]
    assert field_value(bad, "test") == post["test"]
    assert field_value(bad, "token") == post["token"]

    preview = client.post(address, post)
    edit(supervisor, outside.location_revision.location, name="Example revised outside")
    stale = client.post(address, {"review": field_value(preview, "review")})
    is_blocked(stale)
    assert field_value(stale, "test") == post["test"]
    assert field_value(stale, "token") == post["token"]
    assert b"No referral laboratories available" in stale.content
    assert b">Record send-out</button>" not in stale.content
    assert not Dispatch.objects.exists()


def test_compact_roster_lists_every_item_and_saves_the_complete_selection(
    client,
    settings,
    case,
    material,
    supervisor,
    outside,
):
    client.force_login(supervisor)
    settings.DATA_UPLOAD_MAX_NUMBER_FIELDS = 10
    address = url("create", case)
    first = client.get(address)
    assert first.context["form"].compact
    available = first.context["form"].available
    assert len(available) > 3
    assert all(item.identifier.encode() in first.content for item in available)
    data = draft(first, outside)
    del data["items"]
    data["identifiers"] = "\n".join(item.identifier for item in available)
    review = client.post(address, data)
    assert [row.key for row in review.context["items"]] == [item.key for item in available]
    edited = client.post(address, {"review": field_value(review, "review"), "action": "edit"})
    assert field_value(edited, "identifiers") == data["identifiers"]
    assert client.post(address, {"review": field_value(review, "review")}).status_code == 302
    assert Dispatch.objects.get().item_count == len(available)


def test_cancellation_partial_return_and_exact_mismatches(
    client,
    histotechnologist,
    supervisor,
    case,
    material,
    outside,
    inside,
    another_case,
    caplog,
):
    client.force_login(histotechnologist)
    entry = dispatch.send(
        **sending(histotechnologist, case, outside, material.block, material.slide)
    )
    screen = url("detail", case, entry)
    first, second = entry.lines.order_by("pk")
    canceled_at = url("cancel", case, entry)
    cancel = client.get(canceled_at)
    assert b"Outstanding items stay out" in cancel.content
    reason = "Synthetic cancellation example."
    assert client.post(canceled_at, form_token(cancel) | {"reason": reason}).url == screen
    cancelled = client.get(screen)
    assert (
        reason.encode() in cancelled.content
        and "2 sent · 2 still out".encode() in cancelled.content
    )
    assert (
        b"Report request cancelled" in cancelled.content
        and b"Material still out" in cancelled.content
    )

    address = url("return", case, entry, first)
    page = client.get(address)
    assert b"data-vr-kept-fields" not in page.content
    known = page.context["line"].identifier
    for text in (
        "",
        f"{another_case.number}-A1-SECRET",
        known.lower(),
        known + " ",
        "\N{FULLWIDTH LATIN CAPITAL LETTER X}" + known,
    ):
        attempt = client.post(
            address, form_token(page) | {"identifier": text, "location_revision_id": inside.pk}
        )
        assert b"Scan did not match" in attempt.content
        if text:
            assert text not in attempt.content.decode() and text not in caplog.text
        assert field_value(attempt, "token") != field_value(page, "token")
        assert attempt.context["form"]["identifier"].as_widget().find("value=") == -1
        assert CustodyEvent.objects.filter(action="returned").count() == 0
        page = attempt
    invalid = client.post(
        address,
        form_token(page)
        | {
            "identifier": "invalid-input-never-echoed",
            "location_revision_id": "x",
        },
    )
    assert invalid.context["form"].errors["location_revision_id"]
    assert (
        b"invalid-input-never-echoed" not in invalid.content and ReturnAttempt.objects.count() == 5
    )
    valid = form_token(page) | {"identifier": known, "location_revision_id": inside.pk}
    assert client.post(address, valid).url == screen
    assert client.post(address, valid).url == screen
    assert ReturnAttempt.objects.filter(outcome="matched").count() == 1
    assert CustodyEvent.objects.get(action="returned").received_by == histotechnologist
    assert not entry.lines.get(pk=second.pk).attempts.exists()
    after = client.get(screen)
    assert "2 sent · 1 still out".encode() in after.content
    assert (
        b"Did not match" in after.content
        and b"Returned" in after.content
        and str(inside).encode() in after.content
    )
    assert (
        "2 sent · 1 still out".encode()
        in client.get(reverse("cases:detail", args=[case.pk])).content
    )


def test_correction_and_void_have_distinct_history(
    client,
    supervisor,
    case,
    material,
    outside,
    inside,
):
    client.force_login(supervisor)
    move(supervisor, case, material.block, inside.location)
    entry = dispatch.send(**sending(supervisor, case, outside, material.block))
    address = url("correct", case, entry)
    correction = client.get(address)
    values = {
        name: field_value(correction, name)
        for name in ("token", "test", "sent_on", "carrier", "tracking_number")
    } | {"reason": "Corrected the example wording.", "test": "  Example corrected test  "}
    assert client.post(address, values).url == url("detail", case, entry)
    assert entry.revisions.get(sequence=2).test == values["test"]

    address = url("void", case, entry)
    review = client.get(address)
    assert b"Confirm that this dispatch was recorded in error" in review.content
    assert b"Use a reason" not in review.content
    void = form_token(review) | {"reason": "The example send was entered in error."}
    assert client.post(address, void).status_code == 302
    detail = client.get(url("detail", case, entry))
    assert (
        "1 on voided dispatch · 0 still out".encode() in detail.content
        and b"Dispatch voided" in detail.content
    )
    assert b"Send-out voided" in detail.content and void["reason"].encode() in detail.content
    history = detail.content.split(b'id="dispatch-history-heading"', 1)[1].split(b"</section>", 1)[
        0
    ]
    assert b"Report request cancelled" not in history
    correction_event = CustodyEvent.objects.get(action="corrected")
    assert correction_event.destination == inside
    assert correction_event.previous_id == entry.lines.get().sent_id


def test_fresh_roles_cross_case_scope_and_refused_return(
    client,
    supervisor,
    histotechnologist,
    billing,
    accessioner,
    case,
    material,
    outside,
    inside,
    make_user,
    clinic,
    another_case,
):
    client.force_login(histotechnologist)
    new = url("create", case)
    pending = draft(client.get(new), outside, material.direct)
    entry = dispatch.send(**sending(supervisor, case, outside, material.block))
    line = entry.lines.get()
    detail = url("detail", case, entry)
    scan_url = url("return", case, entry, line)
    pending_return = form_token(client.get(scan_url)) | {
        "identifier": f"{case.number}-A1",
        "location_revision_id": inside.pk,
    }
    assert client.get(url("detail", another_case, entry)).status_code == 404
    assert (
        client.get(scan_url.replace(f"/items/{line.pk}/", "/items/999999999999999/")).status_code
        == 404
    )

    for user, expected in (
        (billing, 200),
        (accessioner, 200),
        (make_user("roleless"), 403),
        (make_user("portal", client=clinic), 403),
    ):
        client.force_login(user)
        assert client.get(detail).status_code == expected
        assert client.get(new).status_code == 403
        assert client.post(scan_url, pending_return).status_code == 403
        assert client.get(url("void", case, entry)).status_code == 403
    client.force_login(histotechnologist)
    histotechnologist.groups.clear()
    assert client.post(new, pending).status_code == 403
    assert client.post(scan_url, pending_return).status_code == 403
    assert not ReturnAttempt.objects.exists()


def test_rejected_material_and_stale_returns_have_no_effect(
    client,
    supervisor,
    case,
    material,
    outside,
    inside,
):
    client.force_login(supervisor)
    reject(supervisor, case, material.slide)
    address = url("create", case)
    first = client.get(address)
    assert b"Unavailable blocks and slides" in first.content and b"Rejected" in first.content
    keys = {choice[0] for choice in first.context["form"].fields["items"].choices}
    assert f"slide:{material.slide.pk}" not in keys
    entry = dispatch.send(**sending(supervisor, case, outside, material.direct))
    line = entry.lines.get()
    address = url("return", case, entry, line)
    scan = client.get(address)
    edit(supervisor, inside.location, is_active=False)
    stale = client.post(
        address,
        form_token(scan)
        | {
            "identifier": "Discarded-test-input",
            "location_revision_id": inside.pk,
        },
    )
    is_blocked(stale)
    assert b"Discarded-test-input" not in stale.content
    assert not ReturnAttempt.objects.exists()
    fresh = client.get(address)
    assert b"No active internal locations" in fresh.content
    assert fresh.context["no_submit"]


def test_rendering_query_counts_do_not_grow_with_rows_or_attempts(
    client,
    supervisor,
    case,
    material,
    outside,
    inside,
):
    client.force_login(supervisor)
    first = dispatch.send(**sending(supervisor, case, outside, material.block))
    detail = url("detail", case, first)
    case_url = reverse("cases:detail", args=[case.pk])
    with CaptureQueriesContext(connection) as case_before:
        assert client.get(case_url).status_code == 200
    with CaptureQueriesContext(connection) as detail_before:
        assert client.get(detail).status_code == 200
    for item in (material.slide, material.direct, material.aside, material.uncut):
        dispatch.send(**sending(supervisor, case, outside, item))
    address = url("return", case, first, first.lines.get())
    for index in range(4):
        current = client.get(address)
        client.post(
            address,
            form_token(current)
            | {
                "identifier": f"Failed-example-{index}",
                "location_revision_id": inside.pk,
            },
        )
    with CaptureQueriesContext(connection) as case_after:
        rows = client.get(case_url)
    with CaptureQueriesContext(connection) as detail_after:
        history = client.get(detail)
    assert rows.content.count("1 sent · 1 still out".encode()) == 5
    assert history.content.count(b"Did not match") == 4
    assert len(case_after) <= len(case_before) + 1

    # Session, shell and preference queries can vary with the time since the last request.
    # Count the queries that read the send-out records in each complete rendered response.
    def referral_queries(readings):
        return [row for row in readings if 'FROM "referrals_' in row["sql"]]

    assert len(referral_queries(detail_after)) == len(referral_queries(detail_before))
    assert len(referral_queries(detail_after)) <= 7  # two for the report state and the stops


@pytest.mark.usefixtures("renderer")
def test_the_same_case_accepts_new_evidence_after_signing(
    client,
    slide_case,
    supervisor,
    signer,
    outside,
    inside,
):
    case, slide = slide_case
    client.force_login(supervisor)
    address = url("create", case)
    unsigned = client.post(address, draft(client.get(address), outside, slide))
    sign(signer, case)
    is_blocked(client.post(address, {"review": field_value(unsigned, "review")}))
    page = client.get(address)
    assert b"Signed case" in page.content
    signed = client.post(address, draft(page, outside, slide))
    result = client.post(address, {"review": field_value(signed, "review")})
    assert result.status_code == 302
    entry = Dispatch.objects.get()
    assert entry.revisions.get().target_id is not None
    line = entry.lines.get()
    scan_url = url("return", case, entry, line)
    scan = client.get(scan_url)
    returned = client.post(
        scan_url,
        form_token(scan)
        | {
            "identifier": scan.context["line"].identifier,
            "location_revision_id": inside.pk,
        },
    )
    assert returned.status_code == 302
    assert ReturnAttempt.objects.get().target_id == entry.revisions.get().target_id


def test_cancelled_case_preserves_history_and_refuses_previously_open_actions(
    client,
    case,
    material,
    supervisor,
    outside,
    inside,
):
    client.force_login(supervisor)
    entry = dispatch.send(**sending(supervisor, case, outside, material.direct))
    line = entry.lines.get()
    scan_url = url("return", case, entry, line)
    scan = client.get(scan_url)
    assert (
        client.post(
            scan_url,
            form_token(scan)
            | {
                "identifier": scan.context["line"].identifier,
                "location_revision_id": inside.pk,
            },
        ).status_code
        == 302
    )
    cancel = url("cancel", case, entry)
    confirm = client.get(cancel)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    assert client.get(url("create", case)).status_code == 404
    is_blocked(client.post(cancel, form_token(confirm) | {"reason": "Synthetic reason."}))
    detail = client.get(url("detail", case, entry))
    assert b"Returned" in detail.content and b"Case cancelled" in detail.content
    assert f'href="{url("create", case)}"'.encode() not in detail.content
    assert f'href="{cancel}"'.encode() not in detail.content
    assert entry.revisions.count() == 1


def test_textarea_transport_newlines_are_normalized_before_length_and_change_checks(
    client,
    case,
    material,
    supervisor,
    outside,
):
    client.force_login(supervisor)
    create = url("create", case)
    test = " " + "T" * 496 + "\n" + "B" * 499 + "\n "  # 999 characters
    assert len(test) == 999
    review = client.post(
        create,
        draft(client.get(create), outside, material.direct, test=test.replace("\n", "\r\n")),
    )
    assert review.context["selection"]["test"] == test
    assert client.post(create, {"review": field_value(review, "review")}).status_code == 302
    sent = Dispatch.objects.get()
    assert sent.revisions.get().test == test

    correct = url("correct", case, sent)
    page = client.get(correct)
    reason = "R" * 499 + "\n" + "S" * 499 + "\nZ"
    assert len(reason) == 1001
    reason = reason[1:]
    payload = {
        name: field_value(page, name) for name in ("token", "sent_on", "carrier", "tracking_number")
    } | {"test": test.replace("\n", "\r"), "reason": reason.replace("\n", "\r\n")}
    result = client.post(correct, payload)
    assert "Change at least one detail" in result.context["form"].non_field_errors()[0]
    assert sent.revisions.count() == 1

    result = client.post(correct, payload | {"tracking_number": "00078"})
    assert result.status_code == 302
    corrected = sent.revisions.get(sequence=2)
    assert corrected.test == test and corrected.reason == reason
