"""The staff entry, review and signature for a supplement to an exact issued version."""

import json
import re

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.roles import SIGN_OUT_CAPABILITY
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from clients.services import update_client, update_site
from core.models import AccessCapacity, AccessKind, AccessRecord, RevealConfirmationRule
from core.patient_information import PatientInformationReporterFilter
from reports.models import ADDENDUM_RESULTS_MAX, ADDENDUM_TEXT_MAX, ReportVersion
from reports.selectors import case_versions, facts_by_pk, version_facts
from reports.services import ADDENDUM_CHANGED
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, grant_sign_out, sign

pytestmark = pytest.mark.django_db

TEXT = "Additional sections were examined.\nFindings from further work follow."
RESULTS = "Additional levels reviewed."


@pytest.fixture
def accession_args(accession_args, clinic_site):
    def build(**details):
        return accession_args(**({"site": clinic_site} | details))

    return build


@pytest.fixture
def original(synthetic_pdf, signer, drafted, identified):
    return sign(signer, drafted)


def start(number):
    return reverse("reports:add_addendum", args=[number])


def report(number):
    return reverse("reports:version", args=[number])


def preview(client, number, **extra):
    return client.post(
        start(number), {"step": "preview", "text": TEXT, "results": RESULTS, **extra}
    )


def claim(response):
    return re.search(rb'name="seen" value="([^"]+)"', response.content).group(1).decode()


def confirm(client, number, seen, **extra):
    return client.post(
        start(number),
        {
            "step": "confirm",
            "text": TEXT,
            "results": RESULTS,
            "seen": seen,
            "confirm_password": PASSWORD,
            **extra,
        },
    )


def test_preview_is_explicit_private_and_records_its_case_and_version_reads(
    client, signer, viewer_signer, drafted, identified, original
):
    client.force_login(viewer_signer)
    response = client.get(start(original.number), {"text": "Never show this query string."})
    assert response.status_code == 200
    assert b'name="seen"' not in response.content
    assert b'name="confirm_password"' not in response.content
    assert b"Never show this query string." not in response.content

    response = preview(client, original.number)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert len(claim(response)) == 64
    assert isinstance(
        response.wsgi_request.exception_reporter_filter, PatientInformationReporterFilter
    )
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    assert set(
        AccessRecord.objects.filter(request_ref=response.wsgi_request.request_id).values_list(
            "object_type", "object_id", "kind", "capacity", "patient_at_read_id"
        )
    ) == {
        (
            "cases.case",
            str(drafted.pk),
            AccessKind.RECORD,
            AccessCapacity.LABORATORY,
            identified.pk,
        ),
        (
            "reports.reportversion",
            str(original.pk),
            AccessKind.RECORD,
            AccessCapacity.LABORATORY,
            identified.pk,
        ),
    }
    body = response.content.decode()
    for value in (
        original.number,
        f"{drafted.number}-R2",
        RESULTS,
        signer.username,
        viewer_signer.username,
    ):
        assert value in body
    for value in (
        IDENTIFIER_VALUE,
        identified.family_name,
        identified.given_names,
        identified.number,
        PASSWORD,
    ):
        assert value not in body
    assert b'autocomplete="off"' in client.get(start(original.number)).content
    assert ReportVersion.objects.count() == 1


def test_validation_and_edit_return_to_entry_and_require_another_review(client, signer, original):
    client.force_login(signer)
    missing = preview(client, original.number, text="   ")
    assert missing.status_code == 200
    assert missing.context["form"].errors["text"]
    assert missing.context["form"]["results"].value() == RESULTS
    assert b'name="seen"' not in missing.content

    checked = preview(client, original.number)
    edited = confirm(client, original.number, claim(checked), edit="1")
    assert edited.status_code == 200
    assert b'name="seen"' not in edited.content
    assert edited.context["form"]["text"].value() == TEXT
    assert edited.context["form"]["results"].value() == RESULTS
    assert PASSWORD not in edited.content.decode()
    assert ReportVersion.objects.count() == 1

    bad = confirm(client, original.number, "", text=TEXT, results=RESULTS)
    assert bad.status_code == 200
    assert ADDENDUM_CHANGED in bad.content.decode()
    assert b'name="seen"' not in bad.content
    assert ReportVersion.objects.count() == 1


def test_wrong_factors_clear_both_fields_and_preserve_only_the_same_review(
    client, signer, original
):
    secret = with_authenticator(signer)
    client.force_login(signer)
    reviewed = preview(client, original.number)
    seen = claim(reviewed)
    assert b'name="confirm_code"' in reviewed.content
    bad_code = wrong_code(secret)
    refused = confirm(client, original.number, seen, confirm_code=bad_code)
    assert refused.status_code == 200
    assert refused.context["form"].errors["confirm_code"]
    assert refused.context["preview"].text == TEXT and claim(refused) == seen
    assert refused.context["form"]["confirm_password"].value() is None
    assert refused.context["form"]["confirm_code"].value() is None
    assert f'value="{bad_code}"'.encode() not in refused.content
    assert PASSWORD not in refused.content.decode()
    assert ReportVersion.objects.count() == 1

    issued = confirm(client, original.number, seen, confirm_code=code_for(secret))
    second = ReportVersion.objects.get(sequence=2)
    assert issued.status_code == 302 and issued["Location"] == report(second.number)
    assert second.supplements_id == original.pk


def test_changed_text_or_target_or_newer_version_needs_fresh_review(
    client, signer, drafted, original
):
    client.force_login(signer)
    reviewed = preview(client, original.number)
    seen = claim(reviewed)
    altered = confirm(client, original.number, seen, text="Edited after review.")
    assert altered.status_code == 200
    assert altered.context["form"]["text"].value() == "Edited after review."
    assert ADDENDUM_CHANGED in altered.content.decode()
    assert b'name="seen"' not in altered.content
    assert ReportVersion.objects.count() == 1

    second = addendum(signer, drafted, original)
    stale = confirm(client, original.number, seen)
    assert stale.status_code == 200
    assert stale.context["form"]["text"].value() == TEXT
    assert ADDENDUM_CHANGED in stale.content.decode()
    assert b'name="seen"' not in stale.content
    fresh = preview(client, original.number)
    wrong_target = confirm(client, second.number, claim(fresh))
    assert wrong_target.status_code == 200
    assert ADDENDUM_CHANGED in wrong_target.content.decode()
    assert b'name="seen"' not in wrong_target.content
    assert ReportVersion.objects.count() == 2

    reviewed_second = preview(client, second.number)
    issued = confirm(client, second.number, claim(reviewed_second))
    third = ReportVersion.objects.get(sequence=3)
    assert issued.status_code == 302 and issued["Location"] == report(third.number)
    assert third.supplements_id == second.pk


@pytest.mark.parametrize("lose", ["role", "capability"])
def test_a_revoked_signing_permission_hides_the_action_and_refuses_direct_posts(
    client, signer, original, lose
):
    client.force_login(signer)
    assert start(original.number) in client.get(report(original.number)).content.decode()
    seen = claim(preview(client, original.number))
    if lose == "role":
        signer.groups.remove(Group.objects.get(name="pathologist"))
    else:
        signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    for denied in (client.get(start(original.number)), confirm(client, original.number, seen)):
        assert denied.status_code == 403
        assert TEXT not in denied.content.decode()
    assert start(original.number) not in client.get(report(original.number)).content.decode()
    assert ReportVersion.objects.count() == 1


def test_unknown_version_and_disallowed_role(client, make_user, signer, original):
    number = f"{original.case_number}-R30"
    client.force_login(signer)
    assert client.get(start(number)).status_code == 404
    assert client.put(start(original.number)).status_code == 405
    supervisor = grant_sign_out(make_user("non-pathologist-with-grant", "supervisor"))
    client.force_login(supervisor)
    assert start(original.number) not in client.get(report(original.number)).content.decode()
    assert preview(client, original.number).status_code == 403


def test_version_links_keep_original_attribution_and_distinguish_latest_from_supplemented(
    client, signer, viewer_signer, drafted, original
):
    second = addendum(viewer_signer, drafted, original)
    third = addendum(viewer_signer, drafted, second)
    fourth = addendum(viewer_signer, drafted, original)
    reviewed = case_versions(signer, drafted.pk)
    assert [v.pk for v in reviewed] == [original.pk, second.pk, third.pk, fourth.pk]
    r1, r2, r3, r4 = reviewed
    assert r1.addenda_numbers == (second.number, fourth.number)
    assert r2.addenda_numbers == (third.number,) and r2.supplements_number == original.number
    assert r3.supplements_number == second.number and r4.supplements_number == original.number
    assert [v.number for v in reviewed if v.is_latest] == [fourth.number]
    assert all(not v.checksums_shown for v in reviewed)
    assert facts_by_pk(original.pk, signer).addenda_numbers == r1.addenda_numbers
    assert version_facts(signer, second.number).supplements_number == original.number

    client.force_login(signer)
    first = client.get(report(original.number))
    for n in (second.number, fourth.number):
        assert f'href="{report(n)}"' in first.content.decode()
    assert f'href="{report(third.number)}"' not in first.content.decode()
    assert "This version remains current for its findings." in first.content.decode()
    assert "Content not shown" in first.content.decode()

    review = client.get(reverse("signout:case", args=[drafted.pk]))
    assert review.context["signed_version"] == r1
    assert review.context["latest_version"] == r4
    case = review.content.decode()
    assert f"Signed out by {original.signer}" in case
    assert f"was signed by {fourth.signer}" in case
    assert f'href="{report(fourth.number)}"' in case
    assert "Original · Supplemented" in case
    assert "Addendum · Latest" in case


@pytest.mark.confirmation
def test_addendum_content_and_pdf_observe_the_existing_reveal_gate(
    client, signer, viewer_signer, drafted, original
):
    issued = addendum(signer, drafted, original, text=TEXT)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(viewer_signer)
    page = client.get(report(issued.number))
    assert page.status_code == 200 and b"Confirm it is you" in page.content
    assert TEXT.encode() not in page.content
    pdf = client.get(reverse("reports:download", args=[issued.number]))
    assert pdf.status_code == 302 and "confirm-reveal" in pdf["Location"]


def test_preview_names_the_frozen_ordering_destination_after_directory_edits(
    client, signer, original, supervisor, clinic, clinic_site
):
    update_client(
        actor=supervisor,
        client_id=clinic.pk,
        expected_revision=clinic.revision,
        reason="Synthetic organization rename.",
        name="Renamed Example Clinic",
    )
    update_site(
        actor=supervisor,
        site_id=clinic_site.pk,
        expected_revision=clinic_site.revision,
        reason="Synthetic site rename.",
        name="Renamed Example Site",
    )
    client.force_login(signer)
    response = preview(client, original.number)
    assert response.status_code == 200
    shown = response.context["preview"]
    assert shown.ordering_organization == clinic.name and shown.ordering_site == clinic_site.name
    body = response.content.decode()
    assert clinic.name in body and clinic_site.name in body
    assert "Renamed Example Clinic" not in body and "Renamed Example Site" not in body


@pytest.mark.parametrize("overflow", ["text", "results"])
def test_addendum_post_limits_count_normalized_multiline_characters(
    client, signer, original, overflow
):
    lines = "Further sections reviewed."
    tail = "Additional levels examined."
    normalized = {
        field: f"{lines}\n{tail}\n" + "a" * (limit - len(lines) - len(tail) - 2)
        for field, limit in (("text", ADDENDUM_TEXT_MAX), ("results", ADDENDUM_RESULTS_MAX))
    }
    posted = {
        field: f"{lines}\r\n{tail}\r{value.splitlines()[-1]}" for field, value in normalized.items()
    }
    over_limit = {**posted, overflow: posted[overflow] + "x"}

    client.force_login(signer)
    bad_preview = preview(client, original.number, **over_limit)
    assert bad_preview.context["form"].has_error(overflow, "max_length")
    assert bad_preview.context["preview"] is None

    review = preview(client, original.number, **posted)
    shown = review.context["preview"]
    assert {"text": shown.text, "results": shown.results} == normalized
    seen = claim(review)

    bad_confirm = confirm(client, original.number, seen, **over_limit)
    assert bad_confirm.context["form"].has_error(overflow)
    assert bad_confirm.context["preview"] is None
    assert ReportVersion.objects.count() == 1

    issued = confirm(client, original.number, seen, **posted)
    second = ReportVersion.objects.with_content().get(sequence=2)
    assert issued.status_code == 302 and issued["Location"] == report(second.number)
    saved = json.loads(second.content)["addition"]
    assert {"text": saved["text"], "results": saved["results"]} == normalized
