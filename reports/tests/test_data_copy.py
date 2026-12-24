"""A report version's machine-readable copy (reports.data_copy): it states what the PDF prints and
no more, it never changes once the version is signed, and the same people can download it as the
PDF. Synthetic data only."""

import json
from copy import deepcopy
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from clients.models import PortalAccess
from core.models import AccessRecord, RevealConfirmationRule
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from reports import content, data_copy, gynecology, marker_fields, services
from reports.models import ReportVersion
from reports.section_codes import save_section_codes
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import IDENTIFIER_VALUE, PASSWORD, sign, signed_in
from reports.tests.consultations import *  # noqa: F403 - consultation fixtures
from reports.tests.data_copies import check_copy
from reports.tests.test_amendment_document import amended, shared
from reports.tests.test_amendment_document import sign as signed_document
from reports.tests.test_call_log_document import (
    BEFORE,
    FIRST_MESSAGE,
    FIRST_TIME,
    RECIPIENT,
    SPEAKER,
    section,
)
from reports.tests.test_consultation_amendment_site import cytology_ready as cytology_ready
from reports.tests.test_consultation_amendment_site import grouped as grouped
from reports.tests.test_cytology_render import document as cytology_document
from reports.tests.test_cytology_render import proposal
from reports.tests.test_gynecology_document import preview, release, revision
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_intraoperative_documents import HISTORICAL, REPORTED, REVIEWED
from reports.tests.test_intraoperative_documents import document as intraoperative_document
from reports.tests.test_marker_documents import sample
from reports.tests.test_marker_issuance import VALUES
from reports.tests.test_readers import tamper
from reports.tests.test_referral_documents import (
    PLACES,
    SUMMARY,
    TEST,
    amended_document,
    original_document,
)
from reports.tests.test_remote_sites import add, amend, sign_from
from reports.tests.test_remote_sites import consulted as consulted
from reports.tests.test_remote_sites import site as site

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

DAMAGED = "content does not match the checksum"


@pytest.fixture
def holder(make_user):
    return make_user("data-holder", "supervisor", grant=True)


@pytest.fixture
def signed(signer, drafted, identified):
    return sign(signer, drafted)


@pytest.fixture
def reader(make_user, clinic):
    user = make_user("data-portal", client=clinic)
    PortalAccess.objects.create(user=user, client=clinic, whole_organization=True)
    return user


def url(version):
    return reverse("reports:download_data", args=[version.number])


def portal_url(version):
    return reverse("portal:download_data", args=[version.number])


def content_of(version):
    return json.loads(ReportVersion.objects.get(number=version.number).content)


def sections(copy):
    return {entry["section"]: entry for entry in copy["sections"]}


def corrected_sample():
    row = {**sample(), "narrative": "Corrected wording."}
    return {key: value for key, value in row.items() if key not in ("recorder", "recorded_at")}


def keep(supervisor, revision=0, **codes):
    return save_section_codes(
        actor=supervisor,
        expected_revision=revision,
        system="",
        codes=codes,
        reason="Codes for the synthetic receiver.",
    )


# --- The format ---------------------------------------------------------------------------------


def test_the_copy_of_an_original_report(signer, drafted, identified):
    version = sign(signer, drafted)
    copy = check_copy(content_of(version))
    assert list(copy) == [
        "format",
        "report",
        "laboratory",
        "patient",
        "case",
        "client",
        "clinician",
        "parts",
        "section_codes",
        "sections",
    ]
    assert copy["format"] == "pl.report-data/1"
    assert copy["report"]["number"] == version.number and copy["report"]["kind"] == "original"
    assert copy["report"]["findings_from"] is None and copy["report"]["remote_reviews"] == []
    assert copy["patient"]["identifier"]["value"] == IDENTIFIER_VALUE
    assert copy["section_codes"] is None
    found = sections(copy)
    assert found["diagnosis"] == {
        "section": "diagnosis",
        "code": None,
        "title": "Diagnosis",
        "entries": [
            {
                "parts": ["A"],
                "diagnosis": "Compound melanocytic nevus.",
                "comment": "Margins clear.",
            },
            {"parts": ["B"], "diagnosis": "Seborrheic keratosis.", "comment": None},
        ],
    }
    assert found["microscopic"]["entries"] == [
        {"parts": ["A"], "text": "Nests of bland melanocytes."}
    ]


def test_an_addendum_carries_its_text_and_who_signed_the_findings(signer, drafted, site):
    first = sign_from(signer, drafted, site)
    copy = check_copy(content_of(add(signer, drafted, first)))
    addendum = sections(copy)["addendum"]
    assert addendum["supplements"] == first.number and addendum["historical"] is False
    assert addendum["text"] == "Additional findings." and addendum["send_out"] is None
    assert copy["report"]["findings_from"]["number"] == first.number
    assert copy["report"]["remote_reviews"] == [{"version": first.number, "code": "RS-01"}]


def test_an_amendment_names_what_it_replaces_and_keeps_the_addendum(signer, drafted):
    first = sign(signer, drafted)
    second = add(signer, drafted, first)
    copy = check_copy(content_of(amend(signer, drafted, second)))
    found = sections(copy)
    assert found["amendment"]["replaces"] == second.number
    assert found["amendment"]["reason"] and found["amendment"]["changed_fields"]
    assert found["addendum"]["number"] == second.number


@pytest.mark.parametrize(
    ("material", "key"),
    [
        ("cytology_ready", "cytology"),
        ("grouped", "consultation"),
        ("consulted", "intraoperative"),
    ],
)
def test_the_copy_of_each_kind_of_material(request, signer, lab, material, key):
    case = request.getfixturevalue(material)
    copy = check_copy(content_of(sign(signer, case)))
    assert key in sections(copy)


def test_the_copy_of_a_gynecologic_report(ready, direct, screener):
    with signed_in(screener):
        version = services.sign_gynecology(
            actor=screener,
            case_id=ready.pk,
            seen=preview_gynecology(screener, ready.pk).seen,
            password=PASSWORD,
            otp=None,
        )
    found = sections(check_copy(content_of(version)))
    assert "diagnosis" not in found
    assert found["gynecologic_screening"]["release_route"] == "direct"


def test_a_withdrawn_send_out_summary_replaces_the_kept_one():
    document = amended_document()
    found = sections(check_copy(document))
    correction = found["send_out_correction"]
    assert correction["test"] == "Replacement example test"
    assert correction["summary"] == "Replacement local wording."
    assert correction["withdrawn"] is True
    assert correction["performing_laboratories"] == [
        {"name": "Replacement location", "address": "2 Example Way\nExampleland"}
    ]
    assert correction["correction"] == {
        "version": document["version"]["number"],
        "corrected_by": "Example Signer 3",
        "corrected_at": "2026-04-03T13:15:00.000000+00:00",
    }
    kept = found["addendum"]
    assert kept["historical"] is True and kept["text"] is None
    assert kept["send_out"] == {
        "test": TEST,
        "performing_laboratories": PLACES,
        "summary": SUMMARY,
    }
    assert found["amendment"]["replaces"] == f"{document['case']['number']}-R2"
    assert found["amendment"]["source"] == f"{document['case']['number']}-R1"


def test_a_marker_result_an_amendment_corrected_names_the_version_that_did():
    first = original_document()
    added = signed_document(
        content.addendum(first, sequence=2, text="Synthetic.", markers=[sample()])
    )
    corrected = {**shared(first), "amendment": {"markers": [corrected_sample()]}}
    document = amended(added, first, 3, corrected, ["Marker text"], "Example correction.")
    number = document["version"]["number"]
    assert sections(check_copy(added))["addendum"]["markers"][0]["superseded_by"] is None
    found = sections(check_copy(document))
    (old,), (new,) = found["addendum"]["markers"], found["marker_corrections"]["entries"]
    assert old["output"] == new["output"] and old["superseded_by"] == number
    assert old["correction"] is None and old["recorded_by"] == "Example Recorder"
    assert old["marker"] == {"code": "EX2", "name": "Example marker", "revision": 3}
    assert old["result"] == {"code": "EX3", "name": "Example choice", "revision": 4}
    assert (old["kind"], old["intensity"], old["intensity_unit"]) == (
        "ish",
        VALUES["intensity"],
        VALUES["intensity_unit"],
    )
    assert new["result_text"] == "Corrected wording." and new["superseded_by"] is None
    assert new["recorded_by"] is new["recorded_at"] is None
    assert new["correction"]["version"] == number
    assert new["correction"]["corrected_by"] == "Example Signer 3"

    # A later amendment of something else keeps the correction and its attribution.
    later = shared(document)
    later["case"]["clinical_history"] = "Example later history."
    assert marker_fields.apply(later, document, {}, None) == ({}, [])
    last = amended(document, document, 4, later, ["Clinical history"], "Example later correction.")
    kept = sections(check_copy(last))
    assert last["version"]["number"] != number
    assert kept["addendum"]["markers"] == [old]
    assert kept["marker_corrections"]["entries"] == [new]


@pytest.mark.parametrize("read_back", [True, False])
def test_a_printed_call_log_and_a_collection_time(read_back):
    document = original_document()
    document["case"]["collected_time"] = "07:05:00"
    document["call_log"] = section(BEFORE)
    document["call_log"]["entries"][0]["read_back"] = read_back
    copy = check_copy(document)
    assert copy["case"]["collected_time"] == "07:05"
    assert {key: sections(copy)["call_log"][key] for key in ("placement", "entries")} == {
        "placement": "before_signature",
        "entries": [
            {
                "occurred_at": FIRST_TIME,
                "method": "phone",
                "communicated_by": SPEAKER,
                "received_by": RECIPIENT,
                "read_back": read_back,
                "message": FIRST_MESSAGE,
            }
        ],
    }


def test_the_condition_and_disposition_of_a_part():
    document = original_document()
    decision = {
        "condition": "Example condition",
        "outcome": "Example decision",
        "disposition": "Example disposition",
    }
    document["parts"][0]["dispositions"] = [decision]
    assert sections(check_copy(document))["disposition"]["entries"] == [
        {
            "part": document["parts"][0]["designator"],
            "condition": "Example condition",
            "decision": "Example decision",
            "disposition": "Example disposition",
        }
    ]


def test_a_corrected_intraoperative_entry_keeps_each_person_apart():
    first = intraoperative_document()
    corrected = shared(first)
    entry = corrected["intraoperative"]["entries"][2]
    entry["preliminary"], entry["outcome"] = "Reworded observation.", "major"
    attribution = {
        "corrected_in": f"{first['case']['number']}-R2",
        "recorder": "Example Signer 2",
        "recorded_at": "2026-04-02T13:15:00.000000+00:00",
    }
    entry.update(attribution)
    document = {**first, "intraoperative": corrected["intraoperative"]}
    entries = sections(check_copy(document))["intraoperative"]["entries"]
    assert entries[2] == {
        "number": 4,
        "part": "B",
        "kind": "gross",
        "materials": [],
        "received_at": HISTORICAL,
        "preliminary_diagnosis": "Reworded observation.",
        "deferred": True,
        "reported_by": "Example Reporter",
        "reported_at": REPORTED,
        "correlation": "major",
        "reviewed_by": "Example Reviewer",
        "reviewed_at": REVIEWED,
        "correction": {
            "version": attribution["corrected_in"],
            "corrected_by": "Example Signer 2",
            "corrected_at": attribution["recorded_at"],
        },
    }
    assert entries[0]["correction"] is None and entries[0]["deferred"] is False
    assert entries[0]["materials"][0] == {"identifier": "A1", "status": "Withdrawn"}


def test_corrected_cytology_adequacy_and_gynecologic_interpretation():
    document = signed_document(proposal(cytology_document(), **{"adequacy:A": "Reworded."}))
    number = document["version"]["number"]
    correction = {
        "version": number,
        "corrected_by": "Example Signer 2",
        "corrected_at": "2026-04-02T13:15:00.000000+00:00",
    }
    cytology = sections(check_copy(document))["cytology"]
    assert cytology["original_review"]["version"] == f"{document['case']['number']}-R1"
    first, second = cytology["parts"]
    assert first["adequacy"] == {"wording": "Reworded.", "correction": correction}
    assert second["adequacy"] == {"wording": "Second synthetic assessment.", "correction": None}
    assert first["preparations"][1] == {
        "code": "A1",
        "kind": "Cell block",
        "slides": ["A1-1", "A1-3"],
    }

    source = release(preview("direct"))
    changed = deepcopy(content.shared_fields(source))
    changed["gynecology"]["interpretation"] = gynecology.choice(revision(59, "Reworded result."))
    changed["diagnoses"] = gynecology.diagnoses(changed["gynecology"])
    document = amended(source, source, 2, changed, ["Interpretation"], "Example amendment.")
    screening = sections(check_copy(document))["gynecologic_screening"]
    assert screening["interpretation"] == {
        "wording": "Reworded result.",
        "correction": {**correction, "version": document["version"]["number"]},
    }
    assert screening["screened_by"] == "Example Reader"
    assert screening["original_release"]["version"] == source["version"]["number"]
    assert [part["adequacy"]["correction"] for part in screening["parts"]] == [None, None]


# --- The codes ----------------------------------------------------------------------------------


def test_a_version_keeps_the_codes_in_force_when_it_was_signed(
    client, holder, signer, supervisor, drafted, identified
):
    client.force_login(holder)
    before = sign(signer, drafted)
    without = client.get(url(before)).content
    assert json.loads(without)["section_codes"] is None
    first = keep(supervisor, diagnosis="LAB-DX")
    assert client.get(url(before)).content == without
    after = add(signer, drafted, before)
    coded = client.get(url(after)).content
    copy = json.loads(coded)
    assert copy["section_codes"] == {"system": None, "revision": first.revision}
    assert sections(copy)["diagnosis"]["code"] == "LAB-DX"
    assert sections(copy)["addendum"]["code"] is None
    keep(supervisor, 1, diagnosis="LAB-OTHER")
    assert client.get(url(before)).content == without
    assert client.get(url(after)).content == coded


# --- Staff downloads ----------------------------------------------------------------------------


def test_a_holder_downloads_the_copy_and_the_read_is_recorded(client, holder, signed):
    client.force_login(holder)
    page = client.get(reverse("reports:version", args=[signed.number])).content.decode()
    assert url(signed) in page and f"{signed.number}.json" in page
    response = client.get(url(signed))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response["Content-Disposition"] == f'attachment; filename="{signed.number}.json"'
    assert response["Content-Length"] == str(len(response.content))
    assert "no-store" in response["Cache-Control"] and "private" in response["Cache-Control"]
    assert "sandbox" in response["Content-Security-Policy"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert json.loads(response.content) == data_copy.build(content_of(signed))
    record = AccessRecord.objects.get(kind="file")
    assert (record.account_id, record.object_type, record.object_id) == (
        holder.pk,
        "reports.reportversion",
        str(signed.pk),
    )
    assert client.post(url(signed)).status_code == 405


def test_staff_without_the_capability_portal_and_signed_out_accounts_get_no_copy(
    client, make_user, reader, signer, signed
):
    assert client.get(url(signed)).status_code == 302
    client.force_login(signer)
    assert client.get(url(signed)).status_code == 403
    page = client.get(reverse("reports:version", args=[signed.number])).content.decode()
    assert url(signed) not in page
    client.force_login(reader)
    assert client.get(url(signed)).status_code == 404
    assert not AccessRecord.objects.filter(kind="file").exists()


@pytest.mark.confirmation
def test_the_first_reveal_confirmation_comes_before_the_copy(client, holder, signed):
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    client.force_login(holder)
    response = client.get(url(signed))
    assert "Content-Disposition" not in response
    assert IDENTIFIER_VALUE.encode() not in response.content
    assert not AccessRecord.objects.filter(kind="file").exists()


def test_a_damaged_version_is_never_sent(client, holder, reader, signed):
    tamper("UPDATE reports_reportversion SET content = %s", ["{}"])
    for user, address in ((holder, url(signed)), (reader, portal_url(signed))):
        client.force_login(user)
        response = client.get(address)
        assert response.status_code == 500 and "Content-Disposition" not in response
        assert "no-store" in response["Cache-Control"]
    assert not AccessRecord.objects.filter(kind="file").exists()


# --- Portal downloads ---------------------------------------------------------------------------


def test_the_portal_downloads_the_same_copy_as_staff(client, holder, reader, signed, drafted):
    client.force_login(holder)
    staff = client.get(url(signed)).content
    client.force_login(reader)
    page = client.get(reverse("portal:case", args=[drafted.pk])).content.decode()
    assert portal_url(signed) in page
    response = client.get(portal_url(signed))
    assert response.status_code == 200 and response.content == staff
    assert response["Content-Disposition"] == f'attachment; filename="{signed.number}.json"'
    assert "no-store" in response["Cache-Control"]
    record = AccessRecord.objects.get(kind="file", account=reader)
    assert (record.capacity, record.object_id) == ("client", str(signed.pk))


def test_the_portal_checks_the_account_on_every_download(
    client, make_user, other_clinic, reader, holder, signed
):
    outsider = make_user("data-outsider", client=other_clinic)
    PortalAccess.objects.create(user=outsider, client=other_clinic, whole_organization=True)
    missing = reverse("portal:download_data", args=["S26-999999-R1"])
    client.force_login(outsider)
    assert client.get(portal_url(signed)).status_code == client.get(missing).status_code == 404
    client.force_login(reader)
    assert client.get(portal_url(signed)).status_code == 200
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    assert client.get(portal_url(signed)).status_code == 404
    grant.whole_organization, grant.ends_at = True, timezone.now() - timedelta(days=1)
    grant.save()
    assert client.get(portal_url(signed)).status_code == 404
    client.force_login(holder)
    assert client.get(portal_url(signed)).status_code != 200
    assert AccessRecord.objects.filter(kind="file").count() == 1
