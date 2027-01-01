"""The remote site a signer reviewed a report at: chosen at each signature, printed as a code on
the issue and on later issues that build on it, and listed with who used it. Synthetic data
only."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.tests.test_confirm_identity import code_for, with_authenticator
from catalog.services import create_remote_site, update_remote_site
from core.models import AuditEvent, SignOff
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import amendments, remote_sites, render, services
from reports.amendment_views import SITE_AGAIN
from reports.amendments import sign_amendment
from reports.models import RemoteSite, ReportVersion
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import saved
from reports.tests.conftest import PASSWORD, seen_by, sign, signed_in
from reports.tests.consultations import *  # noqa: F403 - consultation fixtures
from reports.tests.test_amendment_document import poppler
from reports.tests.test_consultation_amendment_site import cytology_ready as cytology_ready
from reports.tests.test_consultation_amendment_site import grouped as grouped
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_database import rolled_back as rolled_back
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_pages import seen_on, version_url
from reports.tests.test_review_round1_storage import migrate, restore_release

pytestmark = pytest.mark.django_db

LOCATION = "1 Invented Lane, Exampleton"
FIELD = 'name="remote_site"'


@pytest.fixture
def site(supervisor):
    return create_remote_site(actor=supervisor, code="RS-01", name="Home desk", location=LOCATION)


@pytest.fixture
def other_site(supervisor, site):
    return create_remote_site(
        actor=supervisor, code="RS-02", name="Second desk", location="2 Invented Lane"
    )


def nothing_signed():
    assert not ReportVersion.objects.exists() and not SignOff.objects.exists()
    assert not AuditEvent.objects.filter(object_type="reports.reportversion").exists()


def site_of(version):
    return ReportVersion.objects.get(pk=version.pk).remote_site_id


@pytest.fixture
def consulted(drafted, signer):
    """A case with one intraoperative consultation, reported and correlated."""
    arrived = receipt(signer, drafted)
    call = conversation(
        signer, drafted, occurred_at=arrived.received_at + timedelta(microseconds=1), read_back=True
    )
    correlation(signer, result(signer, arrived, preliminary="Example.", call_id=call.pk))
    return drafted


def retire(site, supervisor):
    return update_remote_site(
        actor=supervisor,
        site_id=site.pk,
        expected_revision=site.revision,
        reason="No longer used.",
        is_active=False,
    )


def sign_from(user, case, site, **changes):
    with signed_in(user):
        return services.sign_out(
            actor=user,
            case_id=case.pk,
            remote_site=site and site.pk,
            **{"password": PASSWORD, "otp": None, "seen": seen_by(user, case), **changes},
        )


def add(user, case, target, site=None):
    text = {"text": "Additional findings.", "results": "", "completion_id": None}
    seen = services.preview_addendum(user, case.pk, target.pk, **text).seen
    with signed_in(user):
        return services.sign_addendum(
            actor=user,
            case_id=case.pk,
            target_id=target.pk,
            **text,
            password=PASSWORD,
            otp=None,
            seen=seen,
            remote_site=site and site.pk,
        )


def amend(user, case, target, site=None, **changes):
    revision = saved(user, case, target, **changes).revision
    with signed_in(user):
        seen = amendments.preview_amendment(
            user, case.pk, target.pk, expected_revision=revision
        ).seen
        return sign_amendment(
            actor=user,
            case_id=case.pk,
            target_id=target.pk,
            expected_revision=revision,
            password=PASSWORD,
            otp=None,
            seen=seen,
            remote_site=site and site.pk,
        )


def document(version):
    return json.loads(ReportVersion.objects.get(pk=version.pk).content)


def listed(version):
    return [
        (entry["version"].rpartition("-")[2], entry["sequence"], entry["code"])
        for entry in document(version).get("remote_reviews", ())
    ]


def signed_event(version):
    return AuditEvent.objects.get(
        object_type="reports.reportversion", object_id=str(version.pk), after__has_key="number"
    )


# --- Each signature -----------------------------------------------------------------------------


def test_a_remote_signature_keeps_and_prints_the_code_only(renderer, signer, drafted, site):
    version = sign_from(signer, drafted, site)
    assert site_of(version) == site.pk
    assert listed(version) == [("R1", 1, "RS-01")]
    row = ReportVersion.objects.select_related("file").get()
    text = poppler(bytes(row.file.pdf), "-layout").decode()
    assert "Reviewed remotely" in text
    assert f"Remote site RS-01 ({version.number})" in text
    for private in (LOCATION, site.name):
        assert private not in text and private not in row.content
    assert signed_event(version).after["remote_site"] == "RS-01"
    assert LOCATION not in str(signed_event(version).after)


def test_a_signature_at_the_laboratory_adds_nothing(renderer, signer, drafted, site):
    version = sign(signer, drafted)
    row = ReportVersion.objects.select_related("file").get()
    assert row.remote_site_id is None
    assert "remote_reviews" not in json.loads(row.content)
    assert "remote_site" not in signed_event(version).after
    assert b"Reviewed remotely" not in poppler(bytes(row.file.pdf), "-layout")


def test_later_issues_list_the_remote_reviews_of_the_versions_they_build_on(
    synthetic_pdf, signer, drafted, site, other_site
):
    first = sign_from(signer, drafted, site)
    addendum = add(signer, drafted, first, other_site)
    assert listed(addendum) == [("R1", 1, "RS-01"), ("R2", 2, "RS-02")]
    amended = amend(signer, drafted, addendum)
    assert listed(amended) == [("R1", 1, "RS-01"), ("R2", 2, "RS-02")]
    assert site_of(amended) is None
    again = add(signer, drafted, amended, site)
    assert listed(again)[-1] == ("R4", 4, "RS-01") and len(listed(again)) == 3


def test_an_issue_signed_at_the_laboratory_does_not_claim_a_later_remote_review(
    synthetic_pdf, signer, drafted, site
):
    first = sign(signer, drafted)
    addendum = add(signer, drafted, first)
    assert listed(first) == listed(addendum) == []
    assert listed(amend(signer, drafted, addendum, site)) == [("R3", 3, "RS-01")]


def test_a_gynecologic_original_keeps_its_remote_site(synthetic_pdf, ready, direct, screener, site):
    with signed_in(screener):
        version = services.sign_gynecology(
            actor=screener,
            case_id=ready.pk,
            seen=preview_gynecology(screener, ready.pk).seen,
            password=PASSWORD,
            otp=None,
            remote_site=site.pk,
        )
    assert site_of(version) == site.pk
    assert listed(version) == [("R1", 1, "RS-01")]


@pytest.mark.parametrize("material", ["cytology_ready", "grouped", "consulted"])
def test_each_kind_of_reviewed_original_can_be_signed_remotely(
    request, synthetic_pdf, signer, site, material
):
    case = request.getfixturevalue(material)
    version = sign_from(signer, case, site)
    section = {"cytology_ready": "cytology", "grouped": "consultation"}.get(
        material, "intraoperative"
    )
    assert section in document(version)
    assert listed(version) == [("R1", 1, "RS-01")]
    assert listed(add(signer, case, version)) == [("R1", 1, "RS-01")]


def test_the_printed_fields_name_each_code(synthetic_pdf, signer, drafted, site, other_site):
    addendum = add(signer, drafted, sign_from(signer, drafted, site), other_site)
    content = document(addendum)
    assert [value for name, value in render.printed_fields(content) if name == "the remote site"]
    assert render.presentation(content)["remote_reviews"] == [
        f"Remote site RS-01 ({drafted.number}-R1)",
        f"Remote site RS-02 ({drafted.number}-R2)",
    ]


# --- Refusals -----------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["0", "-1", "x", "1" * 30, "²", True, 1.0])
def test_an_unknown_site_is_refused(synthetic_pdf, signer, drafted, site, value):
    with signed_in(signer), pytest.raises(ValidationError) as error:
        services.sign_out(
            actor=signer,
            case_id=drafted.pk,
            seen=seen_by(signer, drafted),
            password=PASSWORD,
            otp=None,
            remote_site=value,
        )
    assert error.value.message_dict == {"remote_site": [remote_sites.NOT_OFFERED]}
    nothing_signed()


def test_a_retired_site_is_refused_before_a_code_is_spent(
    synthetic_pdf, client, signer, drafted, site, supervisor
):
    secret = with_authenticator(signer)
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    seen = seen_on(client.get(url))
    retire(site, supervisor)
    data = {"seen": seen, "confirm_password": PASSWORD, "confirm_code": code_for(secret)}
    refused = client.post(url, {**data, "remote_site": site.pk})
    assert refused.status_code == 200
    body = refused.content.decode()
    assert remote_sites.NOT_OFFERED in body
    assert PASSWORD not in body
    nothing_signed()
    # The same code still signs: the refusal did not use it.
    assert client.post(url, data).status_code == 302
    assert ReportVersion.objects.get().remote_site_id is None


@pytest.mark.django_db(transaction=True)
def test_a_site_retired_during_the_signature_is_refused_when_it_is_written(
    synthetic_pdf, signer, drafted, site, supervisor, monkeypatch
):
    check = remote_sites.chosen

    def then_retired(value):
        found = check(value)
        retire(site, supervisor)
        return found

    monkeypatch.setattr(remote_sites, "chosen", then_retired)
    with pytest.raises(ValidationError) as error:
        sign_from(signer, drafted, site)
    assert error.value.message_dict == {"remote_site": [remote_sites.NOT_OFFERED]}
    nothing_signed()


@pytest.mark.django_db(transaction=True)
def test_a_retirement_waits_for_the_signature_that_uses_the_site(
    synthetic_pdf, signer, drafted, site, supervisor, monkeypatch
):
    held, release = Event(), Event()
    hold = remote_sites.hold

    def paused(site_id):
        code = hold(site_id)
        held.set()
        assert release.wait(20)
        return code

    monkeypatch.setattr(remote_sites, "hold", paused)

    def signature():
        try:
            return sign_from(signer, drafted, site).pk
        finally:
            connections.close_all()

    def retirement():
        try:
            return retire(site, supervisor).is_active
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        signing = pool.submit(signature)
        try:
            assert held.wait(20)
            retiring = pool.submit(retirement)
            with pytest.raises(TimeoutError):
                retiring.result(timeout=1)
        finally:
            release.set()
        assert signing.result(timeout=30) and retiring.result(timeout=30) is False
    assert ReportVersion.objects.get().remote_site_id == site.pk


# --- The database -------------------------------------------------------------------------------


def entry(case, code="RS-01", number="R1", sequence=1):
    return {"version": f"{case.number}-{number}", "sequence": sequence, "code": code}


def test_the_database_accepts_the_sites_own_entry(rolled_back, another_case, signer, site):
    version_id, _report = insert_version(
        another_case,
        signer,
        row={"remote_site_id": site.pk},
        document={"remote_reviews": [entry(another_case)]},
    )
    insert_file(version_id)
    assert ReportVersion.objects.get().remote_site_id == site.pk


def test_the_database_refuses_a_document_that_disagrees_with_the_site(
    another_case, signer, site, other_site, supervisor
):
    own = entry(another_case)
    wrong = [
        ({"remote_site_id": site.pk}, None),
        ({"remote_site_id": site.pk}, {"remote_reviews": []}),
        ({"remote_site_id": site.pk}, {"remote_reviews": None}),
        ({"remote_site_id": site.pk}, {"remote_reviews": [own, own]}),
        ({"remote_site_id": site.pk}, {"remote_reviews": [entry(another_case, "RS-02")]}),
        ({"remote_site_id": site.pk}, {"remote_reviews": [{**own, "location": LOCATION}]}),
        ({}, {"remote_reviews": [own]}),
        ({}, {"remote_reviews": []}),
    ]
    for row, content in wrong:
        with (
            pytest.raises(DatabaseError, match="those of the versions it builds on"),
            transaction.atomic(),
        ):
            insert_version(another_case, signer, row=row, document=content)
    retire(other_site, supervisor)
    with pytest.raises(DatabaseError, match="Choose an active remote site"), transaction.atomic():
        insert_version(
            another_case,
            signer,
            row={"remote_site_id": other_site.pk},
            document={"remote_reviews": [entry(another_case, "RS-02")]},
        )
    assert not ReportVersion.objects.exists()


@pytest.mark.parametrize("sign_later", [add, amend])
def test_the_database_refuses_a_later_issue_that_drops_a_remote_review(
    synthetic_pdf, signer, drafted, site, sign_later, monkeypatch
):
    first = sign_from(signer, drafted, site)
    monkeypatch.setattr("reports.content._remote_reviews", lambda *documents: {})
    with pytest.raises(ValidationError, match="the database refused it"):
        sign_later(signer, drafted, first)
    assert ReportVersion.objects.count() == 1


# --- The pages ----------------------------------------------------------------------------------


def test_the_choice_appears_only_when_a_site_is_offered(client, signer, drafted, supervisor):
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    assert FIELD not in client.get(url).content.decode()
    site = create_remote_site(actor=supervisor, code="RS-01", name="Home desk", location=LOCATION)
    body = client.get(url).content.decode()
    assert FIELD in body and "At the laboratory" in body and "RS-01 · Home desk" in body
    assert LOCATION not in body
    retire(site, supervisor)
    assert FIELD not in client.get(url).content.decode()


def test_signing_from_the_page_and_a_wrong_password_keeps_the_choice(
    synthetic_pdf, client, signer, drafted, site, other_site
):
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    data = {"seen": seen_on(client.get(url)), "remote_site": other_site.pk}
    refused = client.post(url, {**data, "confirm_password": "wrong-guess-729"})
    kept = re.search(r'<option value="(\d+)"\s+selected', refused.content.decode())
    assert kept and kept[1] == str(other_site.pk), refused.content.decode()[-1:]
    nothing_signed()
    data["seen"] = seen_on(refused)
    signed = client.post(url, {**data, "confirm_password": PASSWORD})
    assert signed.status_code == 302
    assert ReportVersion.objects.get().remote_site_id == other_site.pk


def addendum_posts(client, target, **extra):
    url = reverse("reports:add_addendum", args=[target.number])
    text = {"text": "Additional findings.", "results": "", **extra}
    return lambda step, **values: client.post(url, {"step": step, **text, **values})


def selected(response):
    found = re.search(r'<option value="(\d+)"\s+selected', response.content.decode())
    return found and int(found[1])


def test_the_addendum_page_signs_from_the_site(synthetic_pdf, client, signer, drafted, site):
    post = addendum_posts(client, sign(signer, drafted))
    client.force_login(signer)
    review = post("preview")
    assert FIELD in review.content.decode() and selected(review) is None
    choice = {"seen": seen_on(review), "remote_site": site.pk}
    wrong = post("confirm", **choice, confirm_password="wrong-guess-729")
    assert selected(wrong) == site.pk
    assert post("confirm", **choice, confirm_password=PASSWORD).status_code == 302
    assert site_of(ReportVersion.objects.get(kind="addendum")) == site.pk


def test_the_addendum_page_keeps_the_site_through_a_new_review(
    synthetic_pdf, client, signer, drafted, site, supervisor
):
    first = sign(signer, drafted)
    post = addendum_posts(client, first)
    client.force_login(signer)
    choice = {"seen": seen_on(post("preview")), "remote_site": site.pk}
    add(signer, drafted, first)  # A colleague's addendum makes the review out of date.
    for draft in (
        post("confirm", **choice, confirm_password=PASSWORD),
        post("confirm", **choice, edit="1"),
    ):
        assert f'<input type="hidden" name="remote_site" value="{site.pk}"' in (
            draft.content.decode()
        )
    assert ReportVersion.objects.count() == 2
    assert selected(post("preview", remote_site=site.pk)) == site.pk
    retire(site, supervisor)
    assert remote_sites.NOT_OFFERED in post("preview", remote_site=site.pk).content.decode()


def test_the_amendment_page_signs_from_the_site_or_asks_for_it_again(
    synthetic_pdf, client, signer, drafted, site
):
    first = sign(signer, drafted)
    revision = saved(signer, drafted, first).revision
    client.force_login(signer)
    url = reverse("reports:amend", args=[first.number])
    seen = amendments.preview_amendment(
        signer, drafted.pk, first.pk, expected_revision=revision
    ).seen
    data = {"step": "confirm", "revision": revision, "remote_site": site.pk}
    wrong = client.post(url, {**data, "seen": seen, "confirm_password": "wrong-guess-729"})
    assert selected(wrong) == site.pk
    signature = {**data, "confirm_password": PASSWORD}
    stale = client.post(url, {**signature, "seen": "0" * 64}).content.decode()
    assert SITE_AGAIN in stale
    here = client.post(url, {**signature, "seen": "0" * 64, "remote_site": ""}).content.decode()
    assert SITE_AGAIN not in here
    assert ReportVersion.objects.count() == 1
    assert client.post(url, {**signature, "seen": seen}).status_code == 302
    assert site_of(ReportVersion.objects.get(kind="amendment")) == site.pk


def test_the_gynecologic_page_signs_from_the_site(
    synthetic_pdf, client, ready, direct, screener, site
):
    client.force_login(screener)
    url = reverse("reports:gynecology-sign", args=[ready.pk])
    choice = {"seen": seen_on(client.get(url)), "remote_site": site.pk}
    wrong = client.post(url, {**choice, "confirm_password": "wrong-guess-729"})
    assert selected(wrong) == site.pk
    nothing_signed()
    again = {**choice, "seen": seen_on(wrong), "confirm_password": PASSWORD}
    assert client.post(url, again).status_code == 302
    assert site_of(ReportVersion.objects.get()) == site.pk


def test_the_version_page_shows_the_code_to_those_who_read_the_report(
    synthetic_pdf, client, make_user, signer, drafted, site
):
    version = sign_from(signer, drafted, site)
    client.force_login(make_user("remote-reader", "supervisor", grant=True))
    body = client.get(version_url(version.number)).content.decode()
    assert "Reviewed remotely" in body and f"Remote site RS-01 ({version.number})" in body
    assert LOCATION not in body


def test_the_list_names_who_signed_from_each_site(
    synthetic_pdf, client, signer, supervisor, drafted, site, other_site
):
    first = sign_from(signer, drafted, site)
    second = add(signer, drafted, first, site)
    (row,) = remote_sites.users([site.pk, other_site.pk])[site.pk]
    assert (row["versions"], row["first"], row["last"]) == (2, first.signed_at, second.signed_at)
    assert remote_sites.users([other_site.pk]) == {other_site.pk: []}
    client.force_login(supervisor)
    listing = client.get(reverse("catalog:remote-site-list")).content.decode()
    detail = client.get(reverse("catalog:remote-site-detail", args=[site.pk])).content.decode()
    for body in (listing, detail):
        assert row["name"] in body and LOCATION in body
        assert drafted.number not in body


def test_the_list_reads_its_users_once_for_a_page(client, supervisor, site):
    client.force_login(supervisor)
    url = reverse("catalog:remote-site-list")
    client.get(url)
    with CaptureQueriesContext(
        connection,
    ) as one:
        client.get(url)
    for index in range(2, 8):
        create_remote_site(
            actor=supervisor, code=f"RS-0{index}", name=f"Desk {index}", location=LOCATION
        )
    with CaptureQueriesContext(connection) as many:
        client.get(url)
    assert len(many) <= len(one)
    assert RemoteSite.objects.count() == 7


# --- The migration ------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_migration_keeps_signed_versions_and_is_not_reversed_once_a_site_exists(
    synthetic_pdf, signer, drafted, supervisor
):
    before = sign(signer, drafted)
    rows = ReportVersion.objects.order_by("pk").values("pk", "number", "content", "content_sha256")
    kept = list(rows)
    with restore_release():
        migrate(("reports", "0025_intraoperative_release"))
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('reports_remotesite')")
            assert cursor.fetchone() == (None,)
        migrate(("reports", "0026_remote_sites"))
        assert list(rows) == kept
        site = create_remote_site(
            actor=supervisor, code="RS-01", name="Home desk", location=LOCATION
        )
        # Export targets (outbound.0001) and reportable tumors (reportable.0001) are later: this
        # signature queues nothing for them, and the follow-up of a version (reports.0031) too.
        with (
            patch("outbound.outbox.record_messages"),
            patch("reportable.queue.record_version"),
            patch("reports.opening.record"),
        ):
            assert listed(add(signer, drafted, before, site)) == [("R2", 2, "RS-01")]
        with pytest.raises(DatabaseError, match="Refusing to unapply reports.0026"):
            migrate(("reports", "0025_intraoperative_release"))
        assert site_of(ReportVersion.objects.get(kind="addendum")) == site.pk
