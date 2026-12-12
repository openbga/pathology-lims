"""Only authorized readers can inspect a report. A reveal is a separate recorded decision."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from access_review import activity, selectors
from access_review.models import WorkspaceVisit
from cases.tests.conftest import PASSWORD
from core import access
from core.grids import GridRequest
from core.models import AccessKind, AccessRecord, RevealConfirmationRule

from .test_activity import DEFAULT, read

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse("access_review:" + name, args=args)


def main(response):
    """The page controls, separate from the help discussing every possible state."""
    return response.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]


def test_grant_is_explicit_and_for_staff_only(
    client, reviewer, viewer_accessioner, make_user, clinic, review_grant, patient
):
    portal = make_user("portal", client=clinic)
    nobody = make_user("unassigned")
    for account in (nobody, portal):
        account.user_permissions.add(review_grant)
    paths = [
        url("workspace"),
        url("person", reviewer.pk),
        url("patient", patient.pk),
        url("findings"),
        url("finding", 1),
        reverse("lookup", args=["review-person"]),
        reverse("lookup", args=["review-patient"]),
    ]
    assert client.get(paths[0]).status_code == 302
    for account in (reviewer, viewer_accessioner, nobody, portal):
        client.force_login(account)
        for path in paths:
            assert client.get(path).status_code == 403
        assert client.post(url("reveal", patient.pk)).status_code == 403
        assert client.post(paths[0]).status_code == 403
        with pytest.raises(PermissionDenied):
            selectors.selection(account, DEFAULT)
        with pytest.raises(PermissionDenied):
            activity.count(account, DEFAULT)
    assert not WorkspaceVisit.objects.exists()
    assert not AccessRecord.objects.exists()


@pytest.mark.parametrize("private_error", [False, True])
def test_malformed_list_link_checks_permission_and_uses_only_public_text(
    client, reader, reviewer, patient, monkeypatch, private_error
):
    def fail(*args):
        raise ValueError(f"Private parser detail for {patient.family_name}")

    if private_error:
        monkeypatch.setattr(GridRequest, "parse", fail)

    path = url("patient", patient.pk)
    params = {"per_page": "synthetic-invalid-input"}
    client.force_login(reader)
    response = client.get(path, params)
    assert response.status_code == 400
    assert response.content == (
        b"Invalid list link. Reopen Access review and choose 25, 50 or 100 rows per page."
    )
    client.force_login(reviewer)
    denied = client.get(path, params)
    assert denied.status_code == 403
    for result in (response, denied):
        assert patient.family_name.encode() not in result.content
        assert b"Private parser detail" not in result.content
        assert b"synthetic-invalid-input" not in result.content
    assert not WorkspaceVisit.objects.exists()
    assert not AccessRecord.objects.exists()


def test_person_report_includes_inactive_client_readers(client, reader, patient, make_user, clinic):
    portal = make_user("portal-archive", client=clinic, is_active=False)
    read(portal, patient)
    client.force_login(reader)
    for field, match in (("person", portal.username), ("patient", patient.number)):
        results = client.get(reverse("lookup", args=[f"review-{field}"])).json()["results"]
        assert match in [value["text"] for value in results]
        assert patient.family_name not in str(results)
    response = client.get(url("person", portal.pk))
    body = response.content.decode()
    assert response.status_code == 200
    assert "Client portal" in body and "Inactive or unavailable" in body
    assert patient.number in body and patient.given_names not in body
    note = AccessRecord.objects.get(account=reader)
    assert note.kind == AccessKind.ACCESS and note.object_id == str(portal.pk)
    assert note.object_type == "accounts.user"
    visit = WorkspaceVisit.objects.get()
    assert visit.account_id == reader.pk and visit.scope["person"] == portal.pk
    assert visit.rows == 1 and visit.request_ref == note.request_ref == response["X-Request-ID"]
    assert "no-store" in response["Cache-Control"]
    assert client.get(url("person", 999999)).status_code == 404
    assert client.get(url("patient", 999999)).status_code == 404


def test_account_no_longer_available_is_still_attributed(client, reader, patient):
    AccessRecord.objects.create(
        account_id=998877,
        capacity="client",
        kind="file",
        object_type="patients.patient",
        object_id=str(patient.pk),
    )
    client.force_login(reader)
    response = client.get(url("person", 998877))
    assert response.status_code == 200 and b"Account 998877" in response.content
    assert b"Downloaded a file" in response.content and b"Client portal" in response.content


def test_report_history_and_empty_dashboard(client, patient, reader):
    client.force_login(reader)
    response = client.get(url("patient", patient.pk), {"source": "change"})
    assert response.status_code == 200 and patient.number in response.content.decode()
    assert patient.family_name not in response.content.decode()
    assert b"Reveal the patient" not in response.content
    assert AccessRecord.objects.get().kind == AccessKind.HISTORY
    assert client.head(url("patient", patient.pk)).status_code == 200
    assert AccessRecord.objects.count() == WorkspaceVisit.objects.count() == 1
    response = client.get(url("workspace"), {"source": "emergency"})
    assert b"No matching activity" in main(response) and b"Sign findings" not in main(response)
    assert response.context["form"] is None and b'name="evidence"' not in main(response)
    assert client.get(url("findings")).status_code == 200
    assert b"No signed findings" in client.get(url("findings")).content


@pytest.mark.parametrize(
    "query",
    [
        "source=emergency&kind=file",
        "kind=invalid",
        "source=read&source=change",
        "record=1",
        "record_type=patients.patient&record=bad",
        "patient=wrong",
        "person=999999",
        "date_from=2026-02-03&date_to=2026-02-02",
        "other=a",
        "sort=other",
    ],
)
def test_bad_filters_never_broaden_selection(client, reader, patient, query):
    read(reader, patient)
    client.force_login(reader)
    response = client.get(f"{url('workspace')}?{query}")
    assert response.status_code == 200
    assert response.context["filter_form"].errors
    assert not response.context["page_obj"] and not response.context["form"]
    assert WorkspaceVisit.objects.get().scope == {"invalid": True}


def test_filter_by_record_and_person(client, reader, supervisor, patient):
    read(reader, patient, kind="revealed")
    read(supervisor, patient, kind="revealed")
    read(reader, patient)
    client.force_login(reader)
    response = client.get(
        url("workspace"),
        {
            "record_type": "patients.patient",
            "record": patient.pk,
            "person": reader.pk,
            "kind": "revealed",
            "patient": patient.pk,
        },
    )
    assert response.status_code == 200
    assert len(response.context["page_obj"]) == 1
    assert WorkspaceVisit.objects.get().scope["patient"] == patient.pk
    assert patient.family_name not in response.content.decode()
    assert "Sign findings" in response.content.decode()


@pytest.mark.confirmation
def test_name_requires_both_grants_confirmation_and_a_successful_read(
    client, reader, viewer, patient, review_grant
):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    reveal = url("reveal", patient.pk)
    page = url("patient", patient.pk)
    client.force_login(reader)
    assert client.post(reveal).status_code == 403
    client.force_login(viewer)
    assert client.get(reveal).status_code == 405
    ask = client.post(reveal)
    assert ask.status_code == 302 and ask["Location"].startswith("/account/confirm-reveal/")
    assert not AccessRecord.objects.exists()
    confirmed = client.post(
        "/account/confirm-reveal/", {"next": page, "confirm_password": PASSWORD}
    )
    assert confirmed.status_code == 302 and confirmed["Location"] == page
    response = client.post(reveal, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert patient.family_name in response.content.decode()
    assert "no-store" in response["Cache-Control"]
    note = AccessRecord.objects.get()
    assert note.account == viewer and note.kind == AccessKind.REVEALED
    assert note.object_id == str(patient.pk) and note.patient_at_read_id == patient.pk
    viewer.user_permissions.remove(review_grant)
    assert client.post(reveal).status_code == 403
    assert client.get(page).status_code == 403
    assert AccessRecord.objects.count() == 1


def test_a_failed_read_note_fails_closed(client, viewer, patient, settings, monkeypatch):
    settings.DEBUG = False
    client.force_login(viewer)
    client.raise_request_exception = False

    def fail(*args):
        raise RuntimeError("synthetic write failure")

    monkeypatch.setattr(access, "write", fail)
    for response in (
        client.post(url("reveal", patient.pk)),
        client.get(url("patient", patient.pk)),
        client.get(url("workspace")),
    ):
        assert response.status_code == 500
        assert patient.family_name not in response.content.decode()
        assert patient.number not in response.content.decode()
    assert not AccessRecord.objects.exists() and not WorkspaceVisit.objects.exists()


def test_activity_render_over_a_full_page_has_no_per_entry_queries(
    client, reader, patient, django_assert_max_num_queries
):
    AccessRecord.objects.bulk_create(
        [
            AccessRecord(
                account_id=37000 + i,
                capacity="client",
                kind="file",
                object_type="patients.patient",
                object_id=str(patient.pk),
            )
            for i in range(70)
        ]
    )
    client.force_login(reader)
    # First visit also records What's new. The next saves a changed page size. Both
    # independently fit the same budget, including their preference and access writes.
    with django_assert_max_num_queries(38):
        first = client.get(url("workspace"), {"source": "read"})
    assert len(first.context["page_obj"]) == 25 and first.context["page_obj"].has_next()
    with django_assert_max_num_queries(38):
        response = client.get(url("workspace"), {"per_page": 50, "source": "read"})
    page = response.context["page_obj"]
    assert len(page) == 50 and page.paginator.count == 70 and page.has_next()
    # With both preferences settled, compare requests differing only in read kind.
    read(reader, patient)
    with django_assert_max_num_queries(38) as single:
        one = client.get(url("workspace"), {"kind": "record"})
    with django_assert_max_num_queries(38) as full:
        many = client.get(url("workspace"), {"kind": "file"})
    assert len(one.context["page_obj"]) == 1 and len(many.context["page_obj"]) == 50
    assert len(full) == len(single)


def test_expired_direct_grant_and_a_group_grant(client, reader, patient, review_grant):
    from datetime import timedelta

    from django.utils import timezone

    from accounts.models import CapabilityEnd

    CapabilityEnd.objects.create(
        user=reader, permission=review_grant, ends_at=timezone.now() - timedelta(hours=1)
    )
    client.force_login(reader)
    assert client.get(url("patient", patient.pk)).status_code == 403
    assert not WorkspaceVisit.objects.exists()
    reader.groups.get().permissions.add(review_grant)
    assert client.get(url("patient", patient.pk)).status_code == 200
