"""Signed text: the diagnosis and text of one signed report version to a call
(read_report_version).

A signed version names the patient, so it reaches only a connection the person approved for case
work, clinical text and patient identity, through a registered assistant the laboratory switched
all three on for (assistants.registry), and only an account that may read a version's content in
the application (reports.selectors.may_read_content: a laboratory role and "Can view patient
information", within its end date), checked as the account is held for the call. Emergency access
never applies, as it never opens a version's content.

Each call reads the version as its page reads it for that reader (reports.views.version):
reports.selectors.readable_version, then version_content, which refuses content that no longer
matches its checksum. The laboratory's confirmation before the first reveal of a session
(core.reveal_confirmation) is the one the person gave when approving the connection. The read is
recorded before the answer is built, in the call's transaction, marked with the assistant's
connection (core.access.record_assistant_read): a read of the version and the reveal of its
content, as the page records them. The call's own record names no value
(assistants.models.Activity).

The answer is the version's signed narrative, with the values the page shows
(reports.render.presentation): each diagnosis with its microscopic description and comment, the
clinical history, each part's gross description, and an addendum's or amendment's own text, each
with the signature that covers it: an addendum's findings are those of the version it supplements,
signed by that version's signer (`findings_signature`), and its own text by its own signer. It
never carries the patient's names, identifier or age (patient identity: read_case_patient,
read_collection_age), nor the report's header facts (client, clinician, collection and receipt,
which open_case shows, and any remote site), which the version's page shows. The narrative sections
it does not send are named in the answer (`not_sent`).

Not here: a list of versions or several in one answer (open_case lists a case's versions), the PDF,
and the sections named in `not_sent`.
"""

import logging

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied

from core.access import record_assistant_read
from core.models import AccessKind
from core.patient_information import may_view

from .models import Disclosure
from .schema import NESTED_LIMIT, Field, Refusal, Result, Tool

CASE = Disclosure.CASE_WORK
TEXT = Disclosure.CLINICAL_TEXT
VERSION = {
    "type": "string",
    "maxLength": 30,
    # A version's number (reports.urls.VERSION), in either letter case.
    "pattern": "^[A-Za-z]{1,3}[0-9]{2}-[0-9]{6,}-[Rr][1-9][0-9]{0,5}$",
    "description": "A signed report version's number exactly, such as S26-000123-R1, as "
    "open_case lists it.",
}
NOT_FOUND = (
    "No signed report version has this number. Check the number, or list a case's report "
    "versions with open_case."
)
DAMAGED = (
    "This report version could not be read: its stored content does not match its checksum. "
    "Tell your administrator."
)
TOO_LARGE = (
    f"This report version has more than {NESTED_LIMIT} diagnoses or parts. Open it in the "
    "application."
)
# The sections of a version this look-up does not send, by the page's headings.
CONSULTATION = "Consultation on outside material"
REFERRAL = "Send-out summary details"
MARKERS = "Marker results"
INTRAOPERATIVE = "Intraoperative consultations"
CYTOLOGY = "Cytology preparations"
GYNECOLOGY = "Gynecologic screening"
CLINICAL = "Clinical results"
CALL_LOG = "Call log"
DISPOSITION = "Specimen condition and disposition"
logger = logging.getLogger(__name__)


def _not_sent(content, shown):
    addition = content.get("addition") or {}
    amendment = content.get("amendment") or {}
    preserved = amendment.get("preserved") or {}
    present = (
        (CONSULTATION, shown.get("consultation")),
        (REFERRAL, "referral" in addition or "referral" in amendment or "referral" in preserved),
        (
            MARKERS,
            content.get("markers")
            or addition.get("markers")
            or amendment.get("markers")
            or preserved.get("markers"),
        ),
        (INTRAOPERATIVE, shown.get("intraoperative")),
        (CYTOLOGY, "cytology" in content),
        (GYNECOLOGY, "gynecology" in content),
        (CLINICAL, "clinical" in content),
        (CALL_LOG, shown.get("call_log")),
        (DISPOSITION, shown.get("affected_parts")),
    )
    return [label for label, here in present if here]


def _read(context, arguments):
    from cases.selectors import readable_cases
    from reports.models import ReportVersion
    from reports.render import presentation
    from reports.selectors import Damaged, readable_version, version_content

    user = context.user  # as held for the call (assistants.authorization.authorize_call)
    if not may_view(user):
        raise PermissionDenied
    number = arguments["version_number"].upper()
    try:
        # As the version's page reads it: who may read the content, then the checked content.
        facts = readable_version(user, number)
        content = version_content(user, number)
        # The closed case keeps its original patient, including after a patient merge
        # (reports.views._patient_id).
        patient_id = readable_cases(user).values_list("patient_id", flat=True).get(pk=facts.case_pk)
    except ObjectDoesNotExist:
        raise Refusal(NOT_FOUND) from None
    except Damaged:
        # A fixed message, as the page logs it: never the version or its content.
        logger.error("Report version content does not match its checksum.")
        raise Refusal(DAMAGED) from None
    shown = presentation(content)
    if max(len(shown["diagnoses"]), len(shown["gross_parts"])) > NESTED_LIMIT:
        raise Refusal(TOO_LARGE)
    # Recorded before the answer is built, in the call's transaction (the module's docstring).
    for kind in (AccessKind.RECORD, AccessKind.REVEALED):
        record_assistant_read(
            kind,
            target=ReportVersion(pk=facts.pk),
            account=user,
            connection_id=context.connection_id,
            patient_id=patient_id,
        )
    addition = shown.get("addition")
    amendment = shown.get("amendment")
    # Who signed the findings (diagnoses, descriptions, history): for an addendum, the version it
    # supplements (the page's "Original report" or "Amended report" signature); otherwise this one.
    source = content["addition"]["original"] if facts.kind == "addendum" else content
    findings = {
        "version": source["version"]["number"],
        "signed_by": source["signature"]["signer"]["name"],
        "signed_at": source["signature"]["signed_at"],
    }
    return Result(
        {
            "number": facts.number,
            "case_number": facts.case_number,
            "demonstration": shown["demonstration"],
            "kind": shown["kind"],
            "signed_by": facts.signer,
            "signed_at": facts.recorded_signed_at,
            "latest": facts.is_latest,
            "replaced_by": facts.replaced_by_number,
            "findings_signature": [findings],
            "diagnoses": [
                {
                    "parts": entry["heading"],
                    "diagnosis": entry["diagnosis"],
                    "microscopic": entry["microscopic"],
                    "comment": entry["comment"],
                }
                for entry in shown["diagnoses"]
            ],
            "clinical_history": shown["clinical_history"],
            "gross_descriptions": [
                {"part": part["heading"], "description": part["gross"]}
                for part in shown["gross_parts"]
            ],
            "addendum": (
                [
                    {
                        "heading": addition["heading"],
                        "text": addition["text"],
                        "results": addition["results"],
                        "signed_by": addition["signer"],
                        "signed_at": addition["recorded_signed_at"],
                    }
                ]
                if addition
                else []
            ),
            "amendment": (
                [
                    {
                        "replaces": amendment["target"],
                        "category": amendment["category"],
                        "reason": amendment["reason"],
                        "changed_fields": "; ".join(amendment["changes"]),
                    }
                ]
                if amendment
                else []
            ),
            "not_sent": _not_sent(content, shown),
            "url": context.url("reports:version", facts.number),
        }
    )


TOOLS = (
    Tool(
        "read_report_version",
        "Read a signed report version",
        "Read one signed report version by its number, as open_case lists it: who signed it and"
        " when, who signed the findings it carries (for an addendum, the version it "
        "supplements), each diagnosis with the parts it covers, its microscopic description and"
        " comment, the clinical history, each part's gross description, and an addendum's or "
        "amendment's own text with its signer. Narrative sections it does not send are named in"
        " not_sent. Never the patient's names, identifier or age. One version at a time, never "
        "in a list. Only for an account that holds Can view patient information. Patient "
        "information; reading it is recorded as a read of the version and a reveal of its "
        "content.",
        {"version_number": VERSION},
        {
            "number": Field("Report version", CASE),
            "case_number": Field("Case number", CASE),
            "demonstration": Field("Demonstration record", CASE, "boolean"),
            "kind": Field("Kind", CASE),
            "signed_by": Field("Signed by", CASE),
            "signed_at": Field("Signed", CASE),
            "latest": Field("Latest", CASE, "boolean"),
            "replaced_by": Field("Replaced by", CASE, nullable=True),
            "findings_signature": Field(
                "Signature of the findings",
                CASE,
                "rows",
                fields={
                    "version": Field("Report version", CASE),
                    "signed_by": Field("Signed by", CASE),
                    "signed_at": Field("Signed", CASE),
                },
            ),
            "diagnoses": Field(
                "Diagnoses",
                TEXT,
                "rows",
                fields={
                    "parts": Field("Parts", TEXT),
                    "diagnosis": Field("Diagnosis", TEXT),
                    "microscopic": Field("Microscopic description", TEXT),
                    "comment": Field("Comment", TEXT),
                },
            ),
            "clinical_history": Field("Clinical history", TEXT),
            "gross_descriptions": Field(
                "Gross descriptions",
                TEXT,
                "rows",
                fields={
                    "part": Field("Part", TEXT),
                    "description": Field("Gross description", TEXT),
                },
            ),
            "addendum": Field(
                "Addendum",
                TEXT,
                "rows",
                fields={
                    "heading": Field("Heading", TEXT),
                    "text": Field("Text", TEXT),
                    "results": Field("Further-work results", TEXT),
                    "signed_by": Field("Signed by", TEXT),
                    "signed_at": Field("Signed", TEXT),
                },
            ),
            "amendment": Field(
                "Amendment",
                TEXT,
                "rows",
                fields={
                    "replaces": Field("Replaces", TEXT),
                    "category": Field("Category", TEXT),
                    "reason": Field("Reason", TEXT),
                    "changed_fields": Field("Changed fields", TEXT),
                },
            ),
            "not_sent": Field("Sections not sent", CASE, many=True),
            "url": Field("Page in the application", CASE),
        },
        _read,
        required=("version_number",),
        case_work=True,
        clinical_text=True,
        patient_identity=True,
        allowed=may_view,
    ),
)
