"""The emergency access journey through its pages: start on a case with a reason and Confirm it is
you, reveal the case's patient information (each reveal an access record marked with the use), end
it, and the review by an administrator. Synthetic data only."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from cases.models import Part
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency.models import EmergencyReview, EmergencyUse, EmergencyUseEnd
from emergency.services import STARTED

from .conftest import REASONS, name_reveal, shown

PASSWORD = "test-password-729!"
EXPLANATION = "The ward called about an urgent finding; the usual holder is away."


def start_data(**changes):
    data = {
        "reason": REASONS[0],
        "explanation": EXPLANATION,
        "settings_revision": "1",
        "confirm_password": PASSWORD,
    }
    data.update(changes)
    return data


def started(client, case):
    response = client.post(reverse("emergency:start", args=[case.pk]), start_data())
    assert response.status_code == 302, response.content.decode()[:2000]
    return EmergencyUse.objects.get()


def test_the_whole_journey(client, user_with_emergency, reviewer, lab_settings, a_case):
    detail = reverse("cases:detail", args=[a_case.pk])
    name = name_reveal(a_case)
    client.force_login(user_with_emergency)
    page = client.get(detail).content.decode()
    assert "Use emergency access" in page and name not in page
    assert client.post(name).status_code == 403

    form = client.get(reverse("emergency:start", args=[a_case.pk])).content.decode()
    assert "30 minutes" in form and REASONS[0] in form

    use = started(client, a_case)
    assert use.reason == REASONS[0] and use.explanation == EXPLANATION and use.minutes == 30
    assert use.ends_at - use.started_at == timedelta(minutes=30)
    event = AuditEvent.objects.get(action=STARTED)
    assert event.reason == EXPLANATION and "Qqcasegiven" not in str(event.after)

    page = client.get(detail).content.decode()
    assert "End emergency access" in page and name in page
    revealed = client.post(name, HTTP_HX_REQUEST="true")
    assert revealed.status_code == 200 and "Qqcasegiven" in revealed.content.decode()
    assert "no-store" in revealed["Cache-Control"]
    part = Part.objects.get(case_id=a_case.pk)
    label = client.post(reverse("cases:container-label", args=[a_case.pk, part.pk]))
    assert "Invented Label Identity" in label.content.decode()
    marked = AccessRecord.objects.filter(emergency_use_id=use.pk)
    assert sorted(marked.values_list("object_type", flat=True)) == [
        "cases.part",
        "patients.patient",
    ]
    assert set(marked.values_list("kind", flat=True)) == {AccessKind.REVEALED}

    # The patient's own page stays closed.
    from cases.models import Case

    patient_id = Case.objects.get(pk=a_case.pk).patient_id
    patient_reveal = reverse("patients:reveal", args=[patient_id, "name"])
    assert client.post(patient_reveal).status_code == 403

    # The reviewer cannot review it while it is in force.
    client.force_login(reviewer)
    use_page = reverse("emergency:use", args=[use.pk])
    assert "still in force" in client.get(use_page).content.decode()

    client.force_login(user_with_emergency)
    response = client.post(reverse("emergency:end", args=[use.pk]))
    assert response.status_code == 302 and EmergencyUseEnd.objects.filter(use=use).exists()
    assert client.post(name).status_code == 403
    assert "Use emergency access" in client.get(detail).content.decode()

    client.force_login(reviewer)
    listed = client.get(reverse("emergency:list") + "?status=awaiting").content.decode()
    assert use.number in listed
    page = client.get(use_page).content.decode()
    assert "Record review" in page and "A container label" in page
    response = client.post(
        use_page,
        {
            "outcome": "appropriate",
            "note": "Asked the ward; it held.",
            "shown": shown(use, reviewer),
        },
    )
    assert response.status_code == 302
    assert EmergencyReview.objects.get(use=use).reviewed_by_id == reviewer.pk
    assert (
        use.number
        not in client.get(reverse("emergency:list") + "?status=awaiting").content.decode()
    )


@pytest.mark.confirmation
def test_starting_needs_the_password(client, user_with_emergency, lab_settings, a_case):
    client.force_login(user_with_emergency)
    response = client.post(
        reverse("emergency:start", args=[a_case.pk]), start_data(confirm_password="wrong")
    )
    assert response.status_code == 200 and not EmergencyUse.objects.exists()


def test_no_time_limit_means_it_cannot_be_started(client, user_with_emergency, a_case):
    client.force_login(user_with_emergency)
    page = client.get(reverse("emergency:start", args=[a_case.pk])).content.decode()
    assert "cannot be started" in page
    client.post(reverse("emergency:start", args=[a_case.pk]), start_data(settings_revision="0"))
    assert not EmergencyUse.objects.exists()


def test_settings_changed_since_the_page_was_drawn(
    client, user_with_emergency, lab_settings, a_case
):
    client.force_login(user_with_emergency)
    lab_settings.minutes = 60
    lab_settings.revision = 2
    lab_settings.save()
    response = client.post(reverse("emergency:start", args=[a_case.pk]), start_data())
    assert response.status_code == 200 and not EmergencyUse.objects.exists()
    assert "changed its emergency access settings" in response.content.decode()
    assert EXPLANATION in response.content.decode()
    assert 'name="settings_revision" value="2"' in response.content.decode()


@pytest.mark.parametrize("who", ["holder", "no-capability", "portal"])
def test_who_may_not_start(client, make_user, grant_emergency, clinic, lab_settings, a_case, who):
    if who == "holder":
        user = grant_emergency(make_user("both", "histotechnologist", grant=True))
        expected = {200}
    elif who == "no-capability":
        user = make_user("plain", "histotechnologist")
        expected = {403}
    else:
        user = make_user("portal", client=clinic)
        expected = {403, 404}
    client.force_login(user)
    response = client.post(reverse("emergency:start", args=[a_case.pk]), start_data())
    assert response.status_code in expected
    assert not EmergencyUse.objects.exists()


def test_a_use_after_its_time_limit_gives_nothing(
    client, user_with_emergency, lab_settings, a_case
):
    client.force_login(user_with_emergency)
    use = started(client, a_case)
    EmergencyUse.objects.filter(pk=use.pk)  # immutable: make another, already over
    past = timezone.now() - timedelta(hours=2)
    over = EmergencyUse.objects.create(
        user=user_with_emergency,
        user_name="x",
        user_username="x",
        user_roles="Histotechnologist",
        case_id=a_case.pk,
        reason=REASONS[0],
        explanation=EXPLANATION,
        minutes=30,
        started_at=past,
        ends_at=past + timedelta(minutes=30),
    )
    client.post(reverse("emergency:end", args=[use.pk]))
    assert client.post(name_reveal(a_case)).status_code == 403
    assert not AccessRecord.objects.filter(emergency_use_id=over.pk).exists()


def test_removing_the_capability_stops_the_use(client, user_with_emergency, lab_settings, a_case):
    from .conftest import emergency_permission

    client.force_login(user_with_emergency)
    started(client, a_case)
    name = name_reveal(a_case)
    assert client.post(name).status_code == 200
    user_with_emergency.user_permissions.remove(emergency_permission())
    assert client.post(name).status_code == 403


def test_the_requisition_file_during_a_use(
    client, user_with_emergency, accessioner, lab_settings, accession_args
):
    from attachments.inspection import inspect_bytes
    from attachments.models import Attachment
    from cases.services import accession_case

    scan = b"Invented scanned requisition."
    case = accession_case(
        actor=accessioner, files=[inspect_bytes("req.txt", scan)], **accession_args()
    )
    file = reverse("attachments:download", args=[Attachment.objects.get().pk])
    client.force_login(user_with_emergency)
    assert client.get(file).status_code == 404
    use = started(client, case)
    response = client.get(file)
    assert response.content == scan
    assert AccessRecord.objects.get(kind=AccessKind.FILE).emergency_use_id == use.pk
