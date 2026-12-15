"""Staff consultation pages use the same snapshots and gates as the write services."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse

from cases.days import laboratory_zone
from cases.tests.test_correction_services import move
from cases.tests.test_correction_services import other_patient as other_patient
from core.models import AccessKind, AccessRecord
from histology.microtomy import prepare_from_part
from intraoperative.models import Correlation, Entry, Kind, Outcome, Receipt, Result
from intraoperative.tests.factories import conversation, receipt, result
from intraoperative.tests.test_material import corrected
from signout.diagnosis import save_diagnosis

pytestmark = pytest.mark.django_db

WORDING = "Synthetic preliminary wording for review."
REASON = "Correction of the synthetic receipt."
CALL_WORDING = "Synthetic communication details for authorized readers."


def _url(action, case, entry=None):
    params = [case.pk]
    if entry is not None:
        params.append(getattr(entry, "entry_id", entry))
    return reverse(f"intraoperative:{action}", args=params)


def _seen(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    return response.context["form"]["seen"].value()


def _receipt_fields(case, part, user, kind):
    received = (case.received_at + timedelta(seconds=1)).astimezone(laboratory_zone())
    return {
        "part_id": part.pk,
        "kind": kind,
        "received_at": received.strftime("%Y-%m-%dT%H:%M:%S"),
        "received_by_id": user.pk,
    }


@pytest.mark.parametrize("kind", Kind.values)
def test_receipt_result_and_owning_material(
    client, slide_case, accessioner, signer, histotechnologist, he, kind
):
    case, block_slide = slide_case
    part = case.parts.get()
    if kind == Kind.FROZEN:
        materials = {"block_ids": [block_slide.block_id], "slide_ids": [block_slide.pk]}
    elif kind == Kind.TOUCH:
        (touch,) = prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=part.pk,
            first=1,
            count=1,
            kind="touch",
            stain=he.pk,
        )
        materials = {"slide_ids": [touch.pk]}
    else:
        materials = {}
    client.force_login(accessioner)
    detail = client.get(reverse("cases:detail", args=[case.pk]))
    receive = _url("receive", case)
    assert receive in detail.content.decode()
    fields = _receipt_fields(case, part, histotechnologist, kind)

    for number in (1, 2):
        saved = client.post(receive, {"seen": _seen(client, receive), **fields})
        entry = Entry.objects.get(case=case, number=number)
        assert saved["Location"] == f"{_url('history', case)}#consultation-{entry.pk}"
        assert entry.receipts.get().received_by == histotechnologist
        assert entry.receipts.get().recorded_by == accessioner
    entry = Entry.objects.get(case=case, number=1)
    received = entry.receipts.get()
    history = client.get(_url("history", case))
    assert f'id="consultation-{entry.pk}"' in history.content.decode()
    assert Kind(kind).label in history.content.decode()
    assert "Consultation 2" in history.content.decode()

    report = _url("result", case, received)
    assert client.get(report).status_code == 403
    client.force_login(signer)
    assert b"No eligible communication" in client.get(report).content
    call = conversation(
        signer, case, occurred_at=received.received_at, read_back=kind == Kind.TOUCH
    )
    prepared = client.get(report)
    if kind == Kind.FROZEN:
        assert b"at least one eligible slide from each block" in prepared.content
    elif kind == Kind.TOUCH:
        assert b"at least one eligible direct slide" in prepared.content
    assert reverse("reports:call_record", args=[case.pk]) in prepared.content.decode()
    assert ("Read back Yes" if call.read_back else "Read back No") in prepared.content.decode()

    values = {
        "seen": _seen(client, report),
        "preliminary": WORDING,
        "deferred": "no",
        "call_id": call.pk,
        **materials,
    }
    saved = client.post(report, values)
    assert saved.status_code == 302, saved.context and saved.context["form"].errors
    linked = Result.objects.get(entry=entry)
    assert linked.call_id == call.pk
    assert linked.materials.count() == sum(len(ids) for ids in materials.values())

    if kind == Kind.FROZEN:
        for page in (
            "cases:detail",
            "histology:case",
            "histology:slides",
            "histology:staining-case",
            "signout:case",
        ):
            response = client.get(reverse(page, args=[case.pk]))
            assert (
                b"Frozen</span>" in response.content or b"Frozen block</span>" in response.content
            ), page
        corrected(accessioner, received, received_by_id=accessioner.pk)
        slides = client.get(reverse("histology:slides", args=[case.pk]))
        assert b"Frozen</span>" not in slides.content
        history = client.get(_url("history", case))
        assert b"Result needs confirmation" in history.content
        assert b"Revisions of consultation 1" in history.content


def test_draft_and_call_grants_and_historical_patient_access(
    client, drafted, signer, supervisor, assistant, accessioner, billing, other_patient, make_user
):
    received = receipt(accessioner, drafted)
    call = conversation(signer, drafted, message=CALL_WORDING)
    result(signer, received, call_id=call.pk, preliminary=WORDING)
    url = _url("history", drafted)
    for staff, preliminary, communication in (
        (signer, True, True),
        (assistant, True, False),
        (accessioner, False, False),
        (billing, False, False),
    ):
        client.force_login(staff)
        page = client.get(url)
        assert page.status_code == 200
        assert (WORDING.encode() in page.content) is preliminary
        assert (CALL_WORDING.encode() in page.content) is communication
        assert AccessRecord.objects.filter(
            account=staff,
            kind=AccessKind.HISTORY,
            object_type="cases.case",
            object_id=str(drafted.pk),
            patient_at_read_id=drafted.patient_id,
        ).exists()

    original_patient = drafted.patient
    move(supervisor, drafted, original_patient, other_patient)
    client.force_login(signer)
    assert b"Earlier case context" in client.get(url).content
    assert AccessRecord.objects.filter(
        account=signer,
        kind=AccessKind.HISTORY,
        object_type="intraoperative.entry",
        object_id=str(received.entry_id),
        patient_at_read_id=original_patient.pk,
    ).exists()
    client.force_login(make_user("portal-example", client=drafted.client))
    assert client.get(url).status_code == 403


def test_grouped_comparison_rejects_lost_eligibility(client, assigned, signer, accessioner):
    parts = list(assigned.parts.values_list("pk", flat=True))
    draft = save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=parts,
        text="Grouped synthetic diagnosis.",
        microscopic="Synthetic microscopic description.",
        comment="Synthetic review comment.",
    )
    received = receipt(signer, assigned)
    reported = result(signer, received, preliminary=WORDING)
    client.force_login(signer)
    review_url = _url("correlate", assigned, received)
    current = client.get(review_url)
    for text in (WORDING, draft.text, draft.microscopic, draft.comment, "A, B"):
        assert text.encode() in current.content
    assert not current.context["form"]["outcome"].value()
    data = {"outcome": Outcome.MINOR, "seen": current.context["form"]["seen"].value()}
    fresh = client.post(review_url, data)
    assert fresh.status_code == 302
    correlation = Correlation.objects.get(entry=reported.entry)
    assert correlation.outcome == Outcome.MINOR
    assert correlation.diagnosis_revision.parts == "A, B"

    data["seen"] = _seen(client, review_url)
    changed = client.get(_url("correct", assigned, received))
    original_time = received.received_at.astimezone(laboratory_zone()).strftime("%Y-%m-%dT%H:%M:%S")
    assert (
        client.post(
            _url("correct", assigned, received),
            {
                "seen": changed.context["form"]["seen"].value(),
                "reason": REASON,
                "kind": Kind.GROSS,
                "received_at": original_time,
                "received_by_id": accessioner.pk,
            },
        ).status_code
        == 302
    )
    # The receipt correction removes the old evidence, including the selected communication.
    history_url = _url("history", assigned)
    anchor = f"{history_url}#consultation-{received.entry_id}"
    stale = client.post(
        review_url,
        {**data, "outcome": Outcome.MAJOR, "reason": REASON},
        headers={"X-VR-Form": "1", "HX-Current-URL": f"http://testserver{anchor}"},
    )
    assert stale.status_code == 204
    assert stale["HX-Redirect"] == anchor and stale["HX-Refresh"] == "true"
    history = client.get(history_url)
    assert b"This action is no longer available" in history.content
    assert b"Result needs confirmation" in history.content

    native = client.post(
        review_url, {**data, "outcome": Outcome.MAJOR, "reason": REASON}, follow=True
    )
    assert native.redirect_chain == [(anchor, 302)]
    assert b"This action is no longer available" in native.content
    assert Correlation.objects.filter(entry=reported.entry).count() == 1


def test_repeated_laboratory_time_uses_explicit_occurrence(
    client, settings, accessioner, accession_args
):
    from histology.tests.helpers import accession_case

    settings.TIME_ZONE = "America/New_York"
    zone = ZoneInfo(settings.TIME_ZONE)
    annual = datetime(2024, 11, 3, 0, 30, tzinfo=zone)
    case = accession_case(
        actor=accessioner,
        **accession_args(received_at=annual, collected_on=annual.date()),
    )
    client.force_login(accessioner)
    url = _url("receive", case)
    data = {
        **_receipt_fields(case, case.parts.get(), accessioner, Kind.GROSS),
        "seen": _seen(client, url),
        "received_at": "2024-11-03T01:30:00",
    }
    response = client.post(url, data)
    assert "occurrence" in response.context["form"].errors
    assert response.context["form"]["received_at"].value() == data["received_at"]
    assert b"First (UTC-0400)" in response.content and b"Second (UTC-0500)" in response.content
    assert client.post(url, {**data, "occurrence": "second"}).status_code == 302
    assert Receipt.objects.get(entry__case=case).received_at.astimezone(zone).fold == 1


def _receiver_options(response):
    field = response.context["form"]["received_by_id"]
    widget = field.field.widget
    _, options, _ = widget.optgroups(field.html_name, widget.format_value(field.value()))[0]
    return {str(option["value"]): option["selected"] for option in options}


def test_native_receiver_pages_preserve_selection_and_validate_the_roster(
    client, assigned, signer, make_user
):
    first = make_user("a-native-receiver", "billing")
    for number in range(21):
        make_user(f"native-receiver-{number:02}", "histotechnologist")
    later = make_user("zz-native-receiver", "histotechnologist")
    inactive = make_user("zz-inactive-receiver", "histotechnologist", is_active=False)
    roleless = make_user("zz-not-staff")
    client.force_login(signer)
    url = _url("receive", assigned)
    shown = client.get(url)
    options = _receiver_options(shown)
    assert len(options) == 21
    assert options[""] and not options[str(first.pk)]
    assert str(later.pk) not in options
    assert b'data-vr-lookup="/lookups/role-holders/"' in shown.content

    fields = _receipt_fields(assigned, assigned.parts.order_by("pk").first(), first, Kind.GROSS)
    data = {"seen": shown.context["form"]["seen"].value(), **fields}
    next_page = client.post(url, {**data, "receiver_page": 2})
    options = _receiver_options(next_page)
    assert len(options) <= 22
    assert options[str(first.pk)] and not options[str(later.pk)]
    assert str(inactive.pk) not in options and str(roleless.pk) not in options
    assert not next_page.context["form"].errors

    back = client.post(
        url,
        {**data, "receiver_page": 1, "receiver_choice_page": 2, "received_by_id": later.pk},
    )
    assert _receiver_options(back)[str(later.pk)]
    assert back.context["form"]["received_at"].value() == fields["received_at"]
    assert not Entry.objects.filter(case=assigned).exists()

    retained = client.post(url, {**data, "received_by_id": later.pk, "kind": ""})
    assert retained.context["form"].errors.keys() == {"kind"}
    assert _receiver_options(retained)[str(later.pk)]
    for forbidden in (inactive, roleless):
        rejected = client.post(
            url, {**data, "received_by_id": forbidden.pk, "receiver_choice_page": 2}
        )
        assert rejected.context["form"].errors.keys() == {"received_by_id"}
        assert str(forbidden.pk) not in _receiver_options(rejected)
        assert rejected.context["form"]["received_at"].value() == fields["received_at"]
    assert not Entry.objects.filter(case=assigned).exists()

    assert client.post(url, {**data, "received_by_id": later.pk}).status_code == 302
    received = Receipt.objects.get(entry__case=assigned)
    assert received.received_by == later
    assert received.recorded_by == signer


@pytest.mark.parametrize("change", ["inactive", "roleless", "renamed"])
def test_correction_keeps_only_its_recorded_receiver(
    client, assigned, accessioner, make_user, change
):
    original = make_user("original-receiver", "billing", first_name="Initial Name")
    replacement = make_user("new-receiver", "billing", first_name="Other Staff")
    saved = receipt(accessioner, assigned, received_by_id=original.pk)
    other = receipt(accessioner, assigned)
    client.force_login(accessioner)
    url = _url("correct", assigned, saved)
    fields = _receipt_fields(assigned, saved.entry.part, original, Kind.TOUCH)
    fields.pop("part_id")
    fields["reason"] = REASON
    old = _seen(client, url)
    original.first_name = "Changed Name"
    original.is_active = change != "inactive"
    original.save(update_fields=["first_name", "is_active"])
    if change == "roleless":
        original.groups.clear()

    stale = client.post(url, {**fields, "seen": old})
    assert b"This consultation or case changed" in stale.content
    assert "seen" not in stale.context["form"].fields
    assert saved.entry.receipts.count() == 1
    shown = client.get(url)
    assert _receiver_options(shown)[str(original.pk)]
    assert b"Initial Name (recorded receiver)" in shown.content
    assert b"Changed Name" not in shown.content
    data = {**fields, "seen": shown.context["form"]["seen"].value()}
    invalid = client.post(url, {**data, "kind": ""})
    assert invalid.context["form"].errors.keys() == {"kind"}
    assert _receiver_options(invalid)[str(original.pk)]
    assert invalid.context["form"]["reason"].value() == REASON
    assert b"Changed Name" not in invalid.content
    assert client.post(url, data).status_code == 302
    revised = saved.entry.receipts.get(revision=2)
    assert revised.kind == Kind.TOUCH and revised.reason == REASON
    assert revised.received_by_id == original.pk
    assert revised.received_by_name == saved.received_by_name == "Initial Name"

    change_person = {**data, "received_by_id": replacement.pk, "seen": _seen(client, url)}
    assert client.post(url, change_person).status_code == 302
    latest = saved.entry.receipts.get(revision=3)
    assert latest.received_by_id == replacement.pk and latest.received_by_name == "Other Staff"
    for action in (url, _url("correct", assigned, other), _url("receive", assigned)):
        page = client.get(action)
        assert b"Initial Name (recorded receiver)" not in page.content
        if change == "renamed":
            assert b"Changed Name (original-receiver)" in page.content
            continue
        assert str(original.pk) not in _receiver_options(page)
        refused = client.post(
            action, {**fields, "part_id": saved.entry.part_id, "seen": _seen(client, action)}
        )
        assert refused.context["form"].errors.keys() == {"received_by_id"}
    assert assigned.intraoperative_entries.count() == 2
    assert saved.entry.receipts.count() == 3 and other.entry.receipts.count() == 1


def test_correction_preserves_inactive_receiver_when_only_type_changes(
    client, assigned, accessioner, billing
):
    saved = receipt(accessioner, assigned, received_by_id=billing.pk)
    billing.is_active = False
    billing.save(update_fields=["is_active"])
    client.force_login(accessioner)
    url = _url("correct", assigned, saved)
    data = {
        "kind": Kind.FROZEN,
        "received_at": saved.received_at.astimezone(laboratory_zone()).strftime(
            "%Y-%m-%dT%H:%M:%S"
        ),
        "received_by_id": billing.pk,
        "reason": REASON,
        "seen": _seen(client, url),
    }
    response = client.post(url, data)
    assert response.status_code == 302, response.context["form"].errors
    corrected = saved.entry.receipts.get(revision=2)
    assert corrected.received_by_id == billing.pk and corrected.kind == Kind.FROZEN
    assert corrected.received_at == saved.received_at


def test_correction_requires_a_receiver_and_rechecks_a_new_choice(
    client, assigned, accessioner, billing
):
    saved = receipt(accessioner, assigned)
    client.force_login(accessioner)
    url = _url("correct", assigned, saved)
    fields = _receipt_fields(assigned, saved.entry.part, billing, Kind.GROSS)
    fields.pop("part_id")
    fields.update(seen=_seen(client, url), reason=REASON)
    missing = client.post(url, {**fields, "received_by_id": ""})
    assert missing.context["form"].errors.keys() == {"received_by_id"}
    assert _receiver_options(missing)[""]
    assert not _receiver_options(missing)[str(accessioner.pk)]

    billing.groups.clear()
    stale = client.post(url, fields)
    assert b"This consultation or case changed" in stale.content
    assert "seen" not in stale.context["form"].fields
    assert str(billing.pk) not in _receiver_options(stale)
    refused = client.post(url, {**fields, "seen": _seen(client, url)})
    assert refused.context["form"].errors.keys() == {"received_by_id"}
    assert saved.entry.receipts.count() == 1


def test_replacement_search_leaves_the_recorded_option_alone(client, assigned, signer, make_user):
    saved = make_user("roster-original", "billing")
    eligible = [make_user(f"roster-{i:02}", "billing") for i in range(21)]
    make_user("roster-former", "billing", is_active=False)
    make_user("roster-no-role")
    url = reverse("lookup", args=["consultation-replacements"])
    query = {"recorded": saved.pk, "q": "roster"}
    client.force_login(signer)
    first = client.post(url, query)
    assert "no-store" in first["Cache-Control"]
    assert first.json()["more"]
    last = client.post(url, {**query, "page": 2})
    assert not last.json()["more"]
    results = first.json()["results"] + last.json()["results"]
    assert [option["value"] for option in results] == [str(user.pk) for user in eligible]
    assert client.post(url, {"q": "roster"}).json()["results"] == []
    assert client.get(url, query).status_code == 405
    client.force_login(make_user("portal-receiver", client=assigned.client))
    assert client.post(url, query).status_code == 403
