"""Shared report and draft rendering from synthetic intraoperative records."""

from datetime import datetime, timedelta
from xml.etree import ElementTree

import pytest
from django.urls import reverse
from django.utils.html import escape

from accounts.confirmation import PASSWORD_FIELD
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord
from intraoperative import reporting
from intraoperative.models import Outcome
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import content, render
from reports.models import ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, sign
from reports.tests.test_addendum_document import UNSUPPORTED, render_page
from reports.tests.test_call_log_document import AFTER, BEFORE, FIRST_MESSAGE, poppler, section
from reports.tests.test_marker_documents import text_of
from reports.tests.test_render import content as original
from reports.tests.test_staff_signing_call_log import hidden
from signout.diagnosis import REVIEW_CHANGED as CYTOLOGY_REVIEW_CHANGED
from signout.models import Diagnosis

HEADING = 'id="report-intraoperative-heading"'
PRELIMINARY = "First  synthetic observation.\nSecond <example> line."
CORRECTED = "Revised synthetic wording.\nSecond revised line."
PRIVATE_CALL = "Protected synthetic call narrative."
PRIVATE_RECEIVER = "Hidden receipt operator."
RECEIVED = "2026-11-01T01:15:24.123456-04:00"
REPORTED = "2026-11-01T01:15:24.123457-05:00"
REVIEWED = "2026-11-01T07:00:02.654321+00:00"
HISTORICAL = "1970-01-02T11:15:30.234567-00:44:30"
CONVERSATION = 6148257
STEP = timedelta(microseconds=1)


def sample(number, part, kind, outcome, **changes):
    return {
        "number": number,
        "designator": part,
        "kind": kind,
        "materials": [],
        "received_at": RECEIVED,
        "reported_at": REPORTED,
        "preliminary": PRELIMINARY,
        "deferred": False,
        "speaker_name": "Example Reporter",
        "call_sequence": CONVERSATION,
        "outcome": outcome,
        "reviewer": "Example Reviewer",
        "reviewed_at": REVIEWED,
        **changes,
    }


def document():
    body = original(diagnoses=2)
    body["intraoperative"] = {
        "format": "pl.intraoperative/1",
        "entries": [
            sample(
                1,
                "A",
                "frozen",
                "agreement",
                materials=[
                    {"identifier": "A1", "status": "Withdrawn"},
                    {"identifier": "A1-1", "status": "Active"},
                ],
                receiving_name=PRIVATE_RECEIVER,
            ),
            sample(
                3,
                "A",
                "touch",
                "minor",
                materials=[{"identifier": "A-1", "status": "Rejected"}],
            ),
            sample(4, "B", "gross", "deferred", deferred=True, received_at=HISTORICAL),
            sample(
                5,
                "B",
                "frozen",
                "major",
                materials=[
                    {"identifier": "B1", "status": "Part rejected"},
                    {"identifier": "B1-1", "status": "Part rejected"},
                ],
            ),
        ],
    }
    return body


def consultation_markup(markup):
    assert markup.count(HEADING) == 1
    return markup.split(HEADING, 1)[1].split("</section>", 1)[0]


def correction_label(document, issue):
    stamp = document["signature"]["signed_at"]
    assert stamp == content.local_instant(issue.signed_at)
    assert document["intraoperative"]["entries"][0]["recorded_at"] == stamp
    moment = datetime.fromisoformat(stamp)
    assert moment == issue.signed_at and moment.utcoffset() != timedelta()
    reading = moment.replace(tzinfo=None).isoformat(sep=" ")
    return f"Corrected at {reading} (UTC{stamp[-6:]})"


@pytest.mark.parametrize("html", [render.render_html, render_page], ids=["print", "staff"])
def test_exact_consultation_projection_is_shared_and_old_documents_omit_it(html, settings):
    old = original()
    assert HEADING not in html(old)
    assert html(old) == html(old | {"intraoperative": None})
    assert render.printed_fields(old) == render.printed_fields(old | {"intraoperative": None})

    body = document()
    frozen = content.canonical(body)
    settings.TIME_ZONE = "Pacific/Auckland"
    markup = consultation_markup(html(body))
    text = text_of(markup)
    headings = [
        "Consultation 1 · Part A",
        "Consultation 3 · Part A",
        "Consultation 4 · Part B",
        "Consultation 5 · Part B",
    ]
    assert [text.index(heading) for heading in headings] == sorted(text.index(h) for h in headings)
    assert "Consultation 2" not in text
    for fact in (
        "Type Frozen section",
        "Type Touch preparation",
        "Type Gross only",
        "A1 · Withdrawn",
        "A1-1 · Active",
        "A-1 · Rejected",
        "B1 · Part rejected",
        "Material None recorded",
        "Preliminary deferral Yes",
        "Preliminary deferral No",
        "Reported by Example Reporter",
        "Reviewed by Example Reviewer",
        "Correlation Agreement",
        "Correlation Minor discrepancy",
        "Correlation Deferred",
        "Correlation Major discrepancy",
    ):
        assert fact in text
    assert escape(PRELIMINARY) in markup and "<example>" not in markup
    assert 'class="vr-verbatim"' in markup and "<a " not in markup
    for exact, clock, shown in (
        (RECEIVED, "2026-11-01T01:15:24.123-04:00", "2026-11-01 01:15:24.123456 (UTC-04:00)"),
        (REPORTED, "2026-11-01T01:15:24.123-05:00", "2026-11-01 01:15:24.123457 (UTC-05:00)"),
        (REVIEWED, "2026-11-01T07:00:02.654+00:00", "2026-11-01 07:00:02.654321 (UTC+00:00)"),
        (HISTORICAL, "1970-01-02T12:00:00.234+00:00", "1970-01-02 11:15:30.234567 (UTC-00:44:30)"),
    ):
        assert f'<time datetime="{clock}" data-vr-exact-instant="{exact}">{shown}</time>' in markup
    fields = render.printed_fields(body)
    assert ("the preliminary diagnosis", PRELIMINARY) in fields
    for secret in (PRIVATE_RECEIVER, str(CONVERSATION)):
        assert secret not in str((render.presentation(body), fields, markup))
    assert content.canonical(body) == frozen


def test_long_preliminary_wording_wraps_and_each_call_placement_is_independent(renderer):
    body = document()
    long_word = "Ж" * 2200
    body["intraoperative"]["entries"][0]["preliminary"] = (
        "E\u0301chantillon, Δείγμα, Образец.\n" * 60 + long_word + "\nLast preliminary line."
    )
    for placement in (AFTER, BEFORE, None):
        if placement is None:
            del body["call_log"]
        else:
            body["call_log"] = section(placement)
        pdf = render.render_pdf(body)
        text = poppler(pdf, "-layout").decode()
        assert "Last preliminary line." in text
        assert text.count("Échantillon, Δείγμα, Образец.") == 60
        pages = text.rstrip("\f").split("\f")
        body_lines = []
        for number, page in enumerate(pages, 1):
            header, *lines, footer = [line.strip() for line in page.splitlines() if line.strip()]
            assert "Case S26-000123 · Report S26-000123-R1" in header
            assert footer == f"Page {number} of {len(pages)}"
            body_lines.extend(lines)
        assert long_word in "".join(body_lines)
        assert text.count("Ж") == len(long_word)
        assert text.count("Intraoperative consultations") == 1
        assert "Consultation 3 · Part A" in text and "Consultation 2" not in text
        assert text.count("End of report") == 1
        assert f"{CONVERSATION}" not in text and PRIVATE_RECEIVER not in text
        if placement == AFTER:
            assert text.index("Diagnosis") < text.index("Call log")
            assert text.index("Call log") < text.index("Intraoperative consultations")
        elif placement == BEFORE:
            assert text.index("Intraoperative consultations") < text.index("Call log")
            assert text.index("Call log") < text.index("Signed out by")
        else:
            assert "Call log" not in text and FIRST_MESSAGE not in text
        if placement is not None:
            assert text.count("Call log") == text.count(FIRST_MESSAGE) == 1

    bounds = ElementTree.fromstring(poppler(pdf, "-bbox"))
    margin = 16 * 72 / 25.4
    pages = bounds.findall(".//{*}page")
    assert len(pages) >= 3
    for page in pages:
        width = float(page.get("width"))
        for word in page.findall(".//{*}word"):
            assert margin - 0.5 <= float(word.get("xMin")) <= float(word.get("xMax"))
            assert float(word.get("xMax")) <= width - margin + 0.5


@pytest.mark.parametrize(
    ("field", "label"),
    [
        ("preliminary", "the preliminary diagnosis"),
        ("speaker_name", "the preliminary reporter's name"),
        ("reviewer", "the intraoperative reviewer's name"),
        ("recorder", "the correlation corrector's name"),
    ],
)
def test_unprintable_consultation_text_names_its_field_without_echoing(field, label, monkeypatch):
    def never_render(html):
        pytest.fail("An unsupported character reached the report renderer.")

    monkeypatch.setattr(render, "render_document", never_render)
    body = document()
    entry = body["intraoperative"]["entries"][0]
    entry.update(corrected_in="S26-000123-R2", recorder="Example Corrector", recorded_at=REVIEWED)
    entry[field] = f"Private {UNSUPPORTED} example"
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(body)
    assert refused.value.fields == (label,)
    assert "Private" not in str(refused.value)


@pytest.mark.django_db
def test_signed_and_amended_pdfs_keep_original_attribution_and_version_bytes(
    renderer, client, drafted, signer, viewer_signer, accessioner, make_user, other_clinic, settings
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    signer.first_name, signer.last_name = "Jordan", "Reviewer"
    signer.save(update_fields=["first_name", "last_name"])
    arrived = receipt(accessioner, drafted, received_at=drafted.received_at + STEP)
    call = conversation(
        signer,
        drafted,
        occurred_at=arrived.received_at + STEP,
        message=PRIVATE_CALL,
        read_back=True,
    )
    reported = result(signer, arrived, call_id=call.pk, preliminary=PRELIMINARY, deferred=True)
    correlation(signer, reported, outcome=Outcome.DEFERRED)
    first = sign(signer, drafted)
    first_body = version_content(viewer_signer, first.number)
    first_pdf = version_pdf(viewer_signer, first.number)[1]
    first_entry = first_body["intraoperative"]["entries"][0]
    first_display = render.presentation(first_body)["intraoperative"][0]
    assert first_entry["received_at"].endswith("+05:45")
    assert first_entry["received_at"] != first_entry["reported_at"]

    settings.TIME_ZONE = "America/New_York"
    signer.last_name = "Corrector"
    signer.save(update_fields=["last_name"])
    corrected = amendment(
        signer,
        drafted,
        first,
        values=(
            ("intraoperative:1:preliminary", CORRECTED),
            ("intraoperative:1:deferred", "no"),
            ("intraoperative:1:outcome", "minor"),
        ),
    )
    corrected_body = version_content(viewer_signer, corrected.number)
    corrected_pdf = version_pdf(viewer_signer, corrected.number)[1]
    correction_clock = correction_label(corrected_body, corrected)
    settings.TIME_ZONE = "Pacific/Auckland"
    later = addendum(signer, drafted, corrected)
    settings.TIME_ZONE = "Asia/Kathmandu"
    unrelated = amendment(signer, drafted, later, values=(("diagnosis:B", "Another example."),))
    settings.TIME_ZONE = "UTC"
    for version in (first, corrected, later, unrelated):
        body = version_content(viewer_signer, version.number)
        current = body["intraoperative"]["entries"][0]
        if version != first:
            assert body["intraoperative"] == corrected_body["intraoperative"]
        for key in ("received_at", "reported_at", "reviewed_at", "reviewer", "speaker_name"):
            assert current[key] == first_entry[key]
        pdf = version_pdf(viewer_signer, version.number)[1]
        printed = " ".join(poppler(pdf, "-layout").decode().split())
        client.force_login(viewer_signer)
        staff = client.get(reverse("reports:version", args=[version.number]))
        assert staff.status_code == 200 and "no-store" in staff["Cache-Control"]
        shown = text_of(consultation_markup(staff.content.decode()))
        for text in (shown, printed):
            assert "Reported by Jordan Reviewer" in text
            assert first_display["received"]["label"] in text
            assert first_display["reported"]["label"] in text
            assert first_display["reviewed"]["label"] in text
            for private in (PRIVATE_CALL, call.recipient_name, accessioner.username, "Call log"):
                assert private not in text
            assert ("First synthetic observation." in text) is (version == first)
            assert ("Revised synthetic wording." in text) is (version != first)
            if version == first:
                assert "Preliminary deferral Yes" in text and "Correlation Deferred" in text
                assert "Reviewed by Jordan Reviewer" in text and "Corrected in" not in text
            else:
                assert "Preliminary deferral No" in text and "Correlation Minor discrepancy" in text
                assert "Original reviewer Jordan Reviewer" in text
                assert f"Corrected in {corrected.number}" in text
                assert "Corrected by Jordan Corrector" in text
                assert correction_clock in text

    assert version_content(viewer_signer, first.number) == first_body
    assert version_pdf(viewer_signer, first.number)[1] == first_pdf
    assert version_content(viewer_signer, corrected.number) == corrected_body
    assert version_pdf(viewer_signer, corrected.number)[1] == corrected_pdf
    client.force_login(signer)
    metadata = client.get(reverse("reports:version", args=[corrected.number]))
    assert metadata.status_code == 200 and HEADING not in metadata.content.decode()

    reader = make_user("consultation-portal", client=drafted.client)
    PortalAccess.objects.create(user=reader, client=drafted.client, whole_organization=True)
    client.force_login(reader)
    url = reverse("portal:download", args=[first.number])
    downloaded = client.get(url)
    assert downloaded.status_code == 200 and downloaded.content == first_pdf
    assert "no-store" in downloaded["Cache-Control"]
    unrelated = make_user("consultation-other-portal", client=other_clinic)
    PortalAccess.objects.create(user=unrelated, client=other_clinic, whole_organization=True)
    client.force_login(unrelated)
    assert client.get(url).status_code == 404


@pytest.mark.django_db
def test_the_separate_preview_and_sign_review_keep_existing_permissions_and_actions(
    renderer, client, drafted, signer, viewer_signer, accessioner, make_user, identified
):
    preview = reverse("signout:preview", args=[drafted.pk])
    sign_url = reverse("reports:sign", args=[drafted.pk])
    history = reverse("intraoperative:history", args=[drafted.pk])
    client.force_login(signer)
    for url in (preview, sign_url):
        response = client.get(url)
        assert response.status_code == 200
        assert HEADING not in response.content.decode() and history not in response.content.decode()

    pending = receipt(accessioner, drafted)
    response = client.get(sign_url)
    assert response.status_code == 200
    assert f'href="{history}">Intraoperative consultations</a>' in response.content.decode()
    assert HEADING not in response.content.decode() and "seen" not in hidden(response)

    call = conversation(
        signer, drafted, occurred_at=pending.received_at + STEP, message=PRIVATE_CALL
    )
    correlation(signer, result(signer, pending, call_id=call.pk, preliminary=PRELIMINARY))
    assistant = make_user("consultation-assistant", "pathologists_assistant")
    sections = {}
    for reader in (assistant, signer, viewer_signer):
        client.force_login(reader)
        for url in (preview, sign_url):
            response = client.get(url)
            assert response.status_code == 200 and "no-store" in response["Cache-Control"]
            markup = response.content.decode()
            assert f'href="{history}">Intraoperative consultations</a>' in markup
            assert "data-vr-forget-content" in markup and "data-vr-kept" not in markup
            assert identified.family_name not in markup and IDENTIFIER_VALUE not in markup
            reveal = reverse("patients:reveal", args=[drafted.patient_id, "name"])
            assert (reveal in markup) is (reader == viewer_signer)
            projection = consultation_markup(markup)
            assert escape(PRELIMINARY) in projection and "Laboratory staff member" in projection
            for private in (
                PRIVATE_CALL,
                call.recipient_name,
                signer.username,
                accessioner.username,
            ):
                assert private not in projection
            sections[reader.pk, url] = projection
            assert AccessRecord.objects.filter(
                request_ref=response["X-Request-ID"],
                account=reader,
                object_type="cases.case",
                object_id=str(drafted.pk),
                patient_at_read_id=drafted.patient_id,
                kind=AccessKind.RECORD,
            ).exists()
    assert len(set(sections.values())) == 1

    billing = make_user("consultation-billing", "billing")
    client.force_login(billing)
    for url in (preview, sign_url):
        denied = client.get(url)
        assert denied.status_code == 403 and escape(PRELIMINARY) not in denied.content.decode()

    client.force_login(signer)
    draft = client.get(preview)
    assert f'href="{reverse("signout:case", args=[drafted.pk])}">Back to the case</a>' in (
        draft.content.decode()
    )
    ready = client.get(sign_url)
    controls = hidden(ready)
    assert set(controls) == {"csrfmiddlewaretoken", "seen"}
    assert set(ready.context["form"].fields) == {"seen", PASSWORD_FIELD}
    assert PRELIMINARY not in str(controls)
    signed = client.post(sign_url, {"seen": controls["seen"], PASSWORD_FIELD: PASSWORD})
    issue = ReportVersion.objects.get(report__case=drafted)
    assert signed.status_code == 302 and signed.url == reverse(
        "reports:version", args=[issue.number]
    )
    assert client.get(history).status_code == 200


@pytest.mark.django_db
def test_an_unnamed_corrector_uses_public_fallback_in_the_consultation_section(
    renderer, drafted, signer, viewer_signer, settings
):
    settings.TIME_ZONE = "America/New_York"
    signer.first_name, signer.last_name = "Jordan", "Reviewer"
    signer.save(update_fields=["first_name", "last_name"])
    arrived = receipt(signer, drafted)
    correlation(signer, result(signer, arrived))
    first = sign(signer, drafted)

    signer.first_name = signer.last_name = ""
    signer.save(update_fields=["first_name", "last_name"])
    settings.TIME_ZONE = "Asia/Kathmandu"
    corrected = amendment(signer, drafted, first, values=(("intraoperative:1:outcome", "minor"),))
    document = version_content(viewer_signer, corrected.number)
    correction_clock = correction_label(document, corrected)
    assert correction_clock.endswith("(UTC+05:45)")
    settings.TIME_ZONE = "Pacific/Auckland"
    html = text_of(consultation_markup(render_page(document)))
    printed = " ".join(
        poppler(version_pdf(viewer_signer, corrected.number)[1], "-layout").decode().split()
    )
    for shown in (html, printed):
        assert "Corrected by Laboratory staff member" in shown
        assert correction_clock in shown
        assert f"Corrected by {signer.username}" not in shown
        assert "Original reviewer Jordan Reviewer" in shown


@pytest.mark.django_db
def test_stale_intraoperative_diagnosis_claim_keeps_typing_and_names_consultation_review(
    client, drafted, signer, accessioner
):
    draft = Diagnosis.objects.filter(case=drafted).order_by("pk").first()
    original = draft.text
    arrived = receipt(accessioner, drafted)
    client.force_login(signer)
    url = reverse("signout:diagnosis-edit", args=[drafted.pk, draft.pk])
    form = client.get(url).context["form"]
    posted = {
        "revision": form["revision"].value(),
        "patient_context": form["patient_context"].value(),
        "review": form["review"].value(),
        "parts": form["parts"].value(),
        "text": "Typed synthetic diagnosis.",
        "microscopic": form["microscopic"].value(),
        "comment": form["comment"].value(),
    }

    correlation(signer, result(signer, arrived))
    response = client.post(url, posted)
    assert response.status_code == 200
    redrawn = response.context["form"]
    assert reporting.REVIEW_CHANGED in redrawn.non_field_errors()
    assert CYTOLOGY_REVIEW_CHANGED not in redrawn.non_field_errors()
    assert redrawn["text"].value() == posted["text"]
    assert redrawn["review"].value() != posted["review"]
    draft.refresh_from_db()
    assert draft.text == original

    response = client.post(url, posted | {"review": redrawn["review"].value()})
    assert response.status_code == 302
    draft.refresh_from_db()
    assert draft.text == posted["text"]
