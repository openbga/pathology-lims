"""The masked gynecologic review, its confirmation fields and the issued report."""

from datetime import date

import pytest
from django.urls import reverse

from accounts.models import KeptDraft, SignInEvent, SignInFactor
from accounts.tests.test_confirm_identity import code_for, with_authenticator, wrong_code
from core.models import AccessRecord, Lab
from core.signoffs import name_of
from cytology.gynecology import record_history
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, grant, ready_case, revise, screen
from cytology.tests.rescreen_helpers import complete_review
from cytology.tests.test_gynecology_history import form as history_form
from patients.services import create_patient
from reports import calls, rules, services
from reports.models import GynecologyRelease, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import PASSWORD, nothing_signed
from reports.tests.gynecology_helpers import supervise
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_document import poppler
from reports.tests.test_call_history import recording
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_pages import WRONG, html, no_patient_value, seen_on, version_url
from reports.tests.test_staff_signing_call_log import AFTER
from reports.tests.test_staff_signing_call_log import placement as placement
from signout.services import assign_case

pytestmark = pytest.mark.django_db

PRIVATE_HISTORY = "Synthetic history from a referring office."
PRIVATE_REASON = "Reviewed supplemental synthetic documents."
PRIVATE_CALL = "Synthetic call discussion about this case."


def review_url(case):
    return reverse("reports:gynecology-sign", args=[case.pk])


def screening_url(case):
    return reverse("cytology:gynecology", args=[case.pk])


def post(client, case, seen, password=PASSWORD, **extra):
    return client.post(
        review_url(case),
        {"seen": seen, "confirm_password": password, **extra},
    )


def reads(response):
    assert "no-store" in response["Cache-Control"]
    return list(
        AccessRecord.objects.filter(request_ref=response["X-Request-ID"])
        .order_by("pk")
        .values_list("account_id", "kind", "object_type", "object_id", "patient_at_read_id")
    )


def masked(response, actor, case):
    assert response.status_code == 200
    assert reads(response) == [(actor.pk, "record", "cases.case", str(case.pk), case.patient_id)]
    assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    body = html(response)
    assert no_patient_value(body)
    for private in (PRIVATE_HISTORY, PRIVATE_REASON, PASSWORD, WRONG, "data-vr-kept"):
        assert private not in body
    assert reverse("patients:reveal", args=[case.patient_id, "name"]) not in body
    assert reverse("cases:collection-age", args=[case.pk]) not in body
    assert "data-vr-forget-content" in body
    return body


@pytest.mark.parametrize(
    ("route", "command", "signed_label"),
    [
        ("direct", "Sign and release", "Released by"),
        ("confirmation", "Confirm and sign", "Confirmed by"),
    ],
)
def test_each_signer_reviews_and_can_open_the_issued_report_and_pdf(
    client,
    ready,
    supervisor,
    viewer_signer,
    make_user,
    identified,
    accessioner,
    renderer,
    route,
    command,
    signed_label,
):
    screener = make_user("screen-review", "cytotechnologist", grant=True)
    setup = history_form(accessioner, ready)
    record_history(**setup, treatment=PRIVATE_HISTORY, reason=PRIVATE_REASON)
    grant(supervisor, screener)
    interpretation, adequacy = choices(supervisor, allow_release=route == "direct")
    screen(screener, ready, interpretation, adequacy)
    complete_review(make_user, ready)
    if route == "direct":
        actor = screener
    else:
        actor = supervise(viewer_signer)
        assign(ready, supervisor, actor)
    client.force_login(actor)
    review = client.get(review_url(ready))
    shown = masked(review, actor, ready)
    for term in (command, "Screened by", name_of(screener), interpretation.wording, "A-1", "B-1"):
        assert term in shown
    assert shown.count(interpretation.wording) == 1
    assert f'href="{screening_url(ready)}"' in shown
    assert 'name="csrfmiddlewaretoken"' in shown
    assert 'name="confirm_code"' not in shown and signed_label not in shown
    token = seen_on(review)
    issue = post(client, ready, token, route="confirmation" if route == "direct" else "direct")
    original = ReportVersion.objects.get(report__case=ready)
    assert issue.url == version_url(original.number)
    assert reads(issue) == []
    assert GynecologyRelease.objects.get(case_id=ready.pk).route == route
    closed = client.get(screening_url(ready))
    assert closed.status_code == 200 and "Screening records are read-only" in html(closed)
    assert "Awaiting confirmation" not in html(closed) and "Awaiting release" not in html(closed)
    assert client.get(review_url(ready)).url == issue.url
    assert post(client, ready, token, password=WRONG).url == issue.url
    assert ReportVersion.objects.filter(report__case=ready).count() == 1

    signed = client.get(issue.url)
    download = client.get(reverse("reports:download", args=[original.number]))
    assert signed.status_code == download.status_code == 200
    assert reads(signed) == [
        (actor.pk, kind, "reports.reportversion", str(original.pk), ready.patient_id)
        for kind in ("record", "revealed")
    ]
    assert reads(download) == [
        (actor.pk, "file", "reports.reportversion", str(original.pk), ready.patient_id)
    ]
    pdf = poppler(download.content, "-layout").decode()
    for document in (html(signed), pdf):
        for term in (
            "Original release",
            "Screened by",
            signed_label,
            name_of(actor),
            name_of(screener),
        ):
            assert term in document
        assert document.count(interpretation.wording) == 1
        assert PRIVATE_HISTORY not in document and PRIVATE_REASON not in document
        assert ("Confirmed by" in document) == (route == "confirmation")
    assert not KeptDraft.objects.exists()


@pytest.mark.parametrize("route", ["direct", "confirmation"])
@pytest.mark.parametrize(
    ("birth_date", "expected"), [(date(1983, 4, 2), "41–42 years"), (None, "Unknown")]
)
def test_review_displays_only_the_masked_age_at_collection(
    client,
    accessioner,
    accession_args,
    screener,
    histotechnologist,
    he,
    lab,
    supervisor,
    female,
    viewer_signer,
    route,
    birth_date,
    expected,
    make_user,
):
    private_name = "Zzsyntheticcasefamily"
    patient = create_patient(
        actor=supervisor, family_name=private_name, sex=female, birth_date=birth_date
    )

    def args(**changes):
        return accession_args(patient=patient.pk, collected_on=date(2025, 8, 9), **changes)

    case = ready_case(accessioner, args, screener, histotechnologist, he, parts=1)
    grant(supervisor, screener)
    screen(screener, case, *choices(supervisor, allow_release=route == "direct"))
    complete_review(make_user, case)
    if route == "direct":
        actor = screener
    else:
        actor = supervise(viewer_signer)
        assign(case, supervisor, actor)
    client.force_login(actor)
    shown = masked(client.get(review_url(case)), actor, case)
    assert f"<dt>Age at collection</dt><dd>{expected}</dd>" in shown
    assert private_name not in shown and "1983-04-02" not in shown


@pytest.mark.confirmation
def test_factor_failure_wipes_the_posted_values_and_keeps_inline_field_errors(
    client,
    ready,
    direct,
    screener,
    synthetic_pdf,
):
    secret = with_authenticator(screener)
    client.force_login(screener)
    page = client.get(review_url(ready))
    assert 'name="confirm_code"' in masked(page, screener, ready)
    incorrect_code = wrong_code(secret)
    for password, field in ((WRONG, "confirm_password"), (PASSWORD, "confirm_code")):
        page = post(client, ready, seen_on(page), password=password, confirm_code=incorrect_code)
        masked(page, screener, ready)
        assert set(page.context["form"].errors) == {field}
        assert page.context["form"][field].value() is None
        assert page.context["form"].fields[field].widget.attrs["autofocus"] is True
        assert incorrect_code not in html(page)
        assert nothing_signed()
    failures = SignInEvent.objects.filter(
        user=screener, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED
    )
    assert set(failures.values_list("factor", flat=True)) == {
        SignInFactor.PASSWORD,
        SignInFactor.SECOND_FACTOR,
    }
    issue = post(client, ready, seen_on(page), confirm_code=code_for(secret))
    assert issue.url == version_url(f"{ready.number}-R1")
    restricted = client.get(issue.url)
    original = ReportVersion.objects.get(report__case=ready)
    assert restricted.status_code == 200
    assert original.number in html(restricted) and "Content not shown" in html(restricted)
    assert direct.interpretation.wording not in html(restricted)
    assert reverse("reports:download", args=[original.number]) not in html(restricted)
    assert reads(restricted) == [
        (screener.pk, "record", "reports.reportversion", str(original.pk), ready.patient_id)
    ]
    download = client.get(reverse("reports:download", args=[original.number]))
    assert download.status_code == 403 and reads(download) == []


def test_an_undone_catalog_change_replaces_the_stale_preview_and_claim(
    client,
    ready,
    direct,
    screener,
    supervisor,
    synthetic_pdf,
):
    client.force_login(screener)
    before = client.get(review_url(ready))
    shown = direct.interpretation
    shifted = revise(supervisor, shown, position=shown.position + 1)
    revise(supervisor, shifted, position=shown.position)
    stale = post(client, ready, seen_on(before))
    body = masked(stale, screener, ready)
    assert "Not signed" in body and "Read it again before signing" in body
    assert before.context["doc"] == stale.context["doc"]
    assert seen_on(stale) != seen_on(before)
    assert nothing_signed()
    assert post(client, ready, seen_on(stale)).url == version_url(f"{ready.number}-R1")


@pytest.mark.parametrize("lost", ["release authority", "assignment"])
def test_lost_route_refuses_before_factors_and_returns_to_screening(
    client,
    ready,
    screener,
    supervisor,
    signer,
    pathologist,
    monkeypatch,
    lost,
    make_user,
):
    screen(screener, ready, *choices(supervisor))
    complete_review(make_user, ready)
    if lost == "release authority":
        grant(supervisor, screener)
        actor = screener
    else:
        actor = supervise(signer)
        assignment = assign(ready, supervisor, actor)
    client.force_login(actor)
    shown = client.get(review_url(ready))
    masked(shown, actor, ready)
    if lost == "release authority":
        grant(supervisor, screener, False)
    else:
        assign_case(
            actor=supervisor,
            case_id=ready.pk,
            pathologist=pathologist.pk,
            seen=assignment.pk,
            reason="Move the synthetic assignment.",
        )

    def unexpected(*args, **kwargs):
        pytest.fail("A disallowed review tried to check signing factors.")

    monkeypatch.setattr(services, "_confirm_signer", unexpected)
    for answer in (post(client, ready, seen_on(shown)), client.get(review_url(ready))):
        assert answer.status_code == 403 and reads(answer) == []
        body = html(answer)
        assert "Return to Screening" in body and f'href="{screening_url(ready)}"' in body
        assert 'name="confirm_password"' not in body and "Example selection" not in body
    assert nothing_signed()


def test_wrong_role_cannot_see_call_copy_or_history_details(
    client,
    ready,
    direct,
    screener,
    supervisor,
    signer,
    accessioner,
    link,
    placement,
    billing,
    make_user,
    clinic,
    identified,
    monkeypatch,
):
    placement(AFTER)
    add(accessioner, ready, link)
    recipient = person(ready.client, "Example Conversation Liaison")
    calls.record_call(**recording(accessioner, ready, recipient, message=PRIVATE_CALL))
    assign(ready, supervisor, supervise(signer))

    def unexpected(*args, **kwargs):
        pytest.fail("A disallowed review tried to check signing factors.")

    monkeypatch.setattr(services, "_confirm_signer", unexpected)
    for reader in (screener, billing, make_user("example-portal-review", client=clinic)):
        client.force_login(reader)
        for answer in (client.get(review_url(ready)), post(client, ready, "unreviewed")):
            assert answer.status_code == 403 and reads(answer) == []
            body = html(answer)
            for private in (PRIVATE_CALL, "Zzrecipient", PRIVATE_HISTORY, "confirm_password"):
                assert private not in body
    client.force_login(signer)
    allowed = masked(client.get(review_url(ready)), signer, ready)
    assert "Confirm and sign" in allowed
    assert PRIVATE_CALL in allowed and "Zzrecipient" in allowed
    assert not ReportVersion.objects.exists()


def test_missing_lab_uses_normal_blockers_without_a_signature_form(client, ready, direct, screener):
    client.force_login(screener)
    Lab.objects.update(address_line1="", city="", region="", postal_code="", country="")
    missing = masked(client.get(review_url(ready)), screener, ready)
    assert rules.NO_ADDRESS in missing and ">Cancel</a>" in missing
    Lab.objects.all().delete()
    no_profile = masked(client.get(review_url(ready)), screener, ready)
    assert rules.NO_LABORATORY in no_profile and "Return to Screening" in no_profile
    for body in (missing, no_profile):
        assert "Cannot sign yet" in body and 'name="confirm_password"' not in body
    assert nothing_signed()
