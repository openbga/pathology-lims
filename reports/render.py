"""A report version's PDF, rendered from its frozen content and nothing else.

`render_html(content)` lays the signed document (reports.content) out as HTML with the template
reports/report.html: every value comes from the content, escaped by the template, and dates are
shown through reports.content.laboratory_display. Every page carries the laboratory, the case
number and the version number in its running header and "Page N of M" in its footer, and the
report ends with an end-of-report line; the signature and the end line are kept together, and
every value wraps rather than run beyond the paper. `render_pdf(content)` prints it through
core.pdf, which loads only the vendored fonts, fetches nothing from outside and fails
(RenderError) rather than print something else. It prints every value in Unicode's composed form
(NFC, `composed`): two spellings of one text (a letter's marks typed in another order, a letter
typed as its parts) print as the same characters, so the PDF's text reads them alike, and a letter
typed with a separate accent prints when the two form a single character; the frozen content keeps
what was typed. Before it renders, every value the report prints (`printed_fields`:
"the patient's name", say), in that form, is checked against what core.pdf prints; a character it
does not print fails it as `Unprintable`, which names the fields, never a value.
"""

import unicodedata
from datetime import datetime

from django.template.loader import render_to_string
from django.views.decorators.debug import sensitive_variables

from cases.models import case_label
from core.models import CallLogPlacement
from core.pdf import UnprintableText, check_printable, render_document
from intraoperative.models import Kind, Outcome
from patients.ages import Age

from .content import _offset_text, call_log_html_time, display_call_log, laboratory_display
from .models import VersionKind

TEMPLATE = "reports/report.html"


def _parts_heading(letters, by_letter, *, consultation=False, types=None):
    """The parts' letters and sources: A, B. Skin, left forearm (Left); Skin, right shoulder. On a
    clinical case `types` names each specimen's type: Specimen A · Serum."""
    sources = []
    for letter in letters:
        part = by_letter[letter]
        side = f" ({part['laterality']})" if part["laterality"] else ""
        source = f"{part['site']}{side}"
        if consultation or types:
            label = f"Specimen {letter} · {types[letter]}" if types else f"Part {letter}"
            source = label + (f" · {source.strip()}" if source.strip() else "")
        sources.append(source)
    if consultation or types:
        return "; ".join(sources)
    return f"{', '.join(letters)}. {'; '.join(sources)}"


def _clinical_lines(lines):
    """These lines of a result as they are shown, and about how many printed lines they take."""
    fields, printed = [], 0
    for line in lines:
        text = f"{line['name']}: {line['value']}{line['not_given']} {line['unit']}".expandtabs(8)
        rows = sum(1 + len(row) // 40 for row in text.splitlines())
        wide = rows > 1
        fields.append({**line, "wide": wide})
        printed += rows + wide
    return fields, printed


def _clinical_test(test):
    """A test of a clinical report as it is shown. A field too long for one printed line of the
    widest characters is `wide`: its value starts a line of its own, because text beside a label
    does not wrap before its first space and would run off the paper. The test is kept `together`
    when it surely fits on one page (about 50 lines); keeping a longer one whole would leave its
    heading alone on the page before. A corrected test also shows what each correction replaced,
    latest first. Every such line says so itself: it may be printed on a page of its own."""
    fields, lines = _clinical_lines(test["fields"])
    corrections = []
    for number, replaced in reversed(replacements(test)):
        old, printed = _clinical_lines(
            [{**line, "name": f"{line['name']}, replaced"} for line in replaced]
        )
        corrections.append({"corrected_in": number, "replaced": old, "together": printed <= 30})
    return {**test, "fields": fields, "together": lines <= 30, "corrections": corrections}


def replacements(test):
    """(the version that made it, the lines that read otherwise after it) for each correction of
    this test, oldest first. The version is empty in an amendment not signed yet."""
    corrections = test.get("corrections", [])
    after = [*(correction["replaced"] for correction in corrections[1:]), test["fields"]]
    return [
        (
            correction.get("corrected_in", ""),
            [
                earlier
                for earlier, now in zip(correction["replaced"], later, strict=True)
                if earlier != now
            ],
        )
        for correction, later in zip(corrections, after, strict=False)
    ]


def _signature(signature):
    return {
        "meaning": signature["meaning"],
        "signer": signature["signer"]["name"],
        "recorded_signed_at": signature["signed_at"],
        "signed_at": laboratory_display(signature["signed_at"]),
    }


def _joined(*values):
    return " ".join(value for value in values if value)


def _revision(entry):
    return f"{entry['name']} ({entry['code']}, revision {entry['revision']})"


def _recorded_time(recorded_at):
    at = datetime.fromisoformat(recorded_at)
    return {
        "recorded_at": recorded_at,
        "recorded_datetime": call_log_html_time(at),
        "recorded_display": f"{at:%Y-%m-%d %H:%M:%S.%f} (UTC+00:00)",
    }


@sensitive_variables()
def display_markers(rows):
    """The same frozen details for review, the signed document and the printing check.

    The projection records marker times in UTC. Keep the full recorded precision
    and never convert an old result using the laboratory's current time zone.
    """
    shown = []
    for row in rows:
        shown.append(
            {
                "heading": f"Part {row['part']} · {row['kind'].upper()} · Output {row['output']}",
                "marker": _revision(row),
                "choice": _revision(row["choice"]) if row["choice"] else "",
                "narrative": row["narrative"],
                "intensity": _joined(row["intensity"], row["intensity_unit"]),
                "proportion": _joined(row["proportion"], row["proportion_unit"]),
                "corrected_in": row.get("corrected_in", ""),
                "recorder": row["recorder"],
                **_recorded_time(row["recorded_at"]),
            }
        )
    return shown


def _intraoperative_time(value):
    at = datetime.fromisoformat(value)
    reading = at.replace(tzinfo=None).isoformat(sep=" ")
    return {
        "exact": value,
        "datetime": call_log_html_time(at),
        "label": f"{reading} (UTC{_offset_text(at.utcoffset())})",
    }


@sensitive_variables()
def display_intraoperative(section):
    """Present only the shared, report-facing facts, using their recorded offsets."""
    shown = []
    for entry in section["entries"] if section else ():
        row = {
            "heading": f"Consultation {entry['number']} · Part {entry['designator']}",
            "kind": Kind(entry["kind"]).label,
            "materials": [
                {"identifier": material["identifier"], "status": material["status"]}
                for material in entry["materials"]
            ],
            "received": _intraoperative_time(entry["received_at"]),
            "preliminary": entry["preliminary"],
            "deferred": entry["deferred"],
            "speaker": entry["speaker_name"],
            "reported": _intraoperative_time(entry["reported_at"]),
            "outcome": Outcome(entry["outcome"]).label,
            "reviewer": entry["reviewer"],
            "reviewed": _intraoperative_time(entry["reviewed_at"]),
        }
        if "corrected_in" in entry:
            row["correction"] = {
                "version": entry["corrected_in"],
                "recorder": entry["recorder"],
                "recorded": _intraoperative_time(entry["recorded_at"]),
            }
        shown.append(row)
    return shown


@sensitive_variables()
def _review(review):
    at = review["signed_at"]
    return {
        "version": review["version"],
        "signer": review["signer"]["name"],
        "signed_at": at,
        "signed_datetime": call_log_html_time(datetime.fromisoformat(at)),
        "signed_display": laboratory_display(at),
    }


@sensitive_variables()
def _cytology(section):
    """Only report-facing values. The initial review and each signed correction
    keep their own attribution, even on an issue signed by someone else."""
    parts = []
    for part in section["parts"]:
        row = {
            "designator": part["designator"],
            "preparations": [
                {
                    "code": item["code"],
                    "kind": item["kind"],
                    "slides": ", ".join(item["slides"]),
                }
                for item in part["preparations"]
            ],
            "adequacy": part["adequacy"],
        }
        if "corrected_in" in part:
            row.update(
                corrected_in=part["corrected_in"],
                recorder=part["recorder"],
                **_recorded_time(part["recorded_at"]),
            )
        parts.append(row)
    shown = {"parts": parts}
    if review := section.get("review"):
        shown["review"] = _review(review)
    return shown


@sensitive_variables()
def _choice(row):
    shown = {"wording": row["wording"]}
    if "corrected_in" in row:
        shown.update(
            corrected_in=row["corrected_in"],
            recorder=row["recorder"],
            **_recorded_time(row["recorded_at"]),
        )
    return shown


@sensitive_variables()
def _gynecology(section):
    """Only printable values. Keep the release route visible even before signature."""
    at = section["screened_at"]
    direct = section["route"] == "direct"
    return {
        "screener": section["screener"]["name"],
        "screened_at": at,
        "screened_datetime": call_log_html_time(datetime.fromisoformat(at)),
        "screened_display": laboratory_display(at),
        "route": "Direct release" if direct else "Pathologist confirmation",
        "signer_label": "Released by" if direct else "Confirmed by",
        "review": _review(section["review"]) if "review" in section else None,
        "interpretation": _choice(section["interpretation"]),
        "parts": [
            {
                "designator": part["designator"],
                "preparation": part["preparation"],
                "slides": ", ".join(slide["code"] for slide in part["slides"]),
                "adequacy": _choice(part["adequacy"]),
            }
            for part in section["parts"]
        ],
    }


@sensitive_variables()
def _referral(referral):
    return {
        "test": referral["test"],
        "locations": [
            {"name": place["name"], "address": place["address"]} for place in referral["locations"]
        ],
    }


@sensitive_variables()
def _corrected_referral(referral):
    return {
        **_referral(referral),
        "summary": referral["summary"],
        "withdrawn": referral["withdrawn"],
        "corrected_in": referral["corrected_in"],
        "recorder": referral["recorder"],
        **_recorded_time(referral["recorded_at"]),
    }


@sensitive_variables()
def _addition(addition, signature, heading):
    """An addition always carries its own signature, even when kept in an amendment."""
    return {
        "heading": heading,
        "target": addition["target"],
        "text": addition["text"],
        "results": addition["results"],
        "markers": display_markers(addition.get("markers", ())),
        **({"referral": _referral(addition["referral"])} if "referral" in addition else {}),
        **_signature(signature),
    }


@sensitive_variables()
def presentation(content, *, cytology_workflow=False):
    """The template's context: the content's values as the report shows them. A body not yet
    signed (the sign page's preview) has no signer or signing time. An incomplete
    cytology preview can lack the section, so the sign page supplies its route."""
    case, patient = content["case"], content["patient"]
    signature = content.get("signature")
    by_letter = {part["designator"]: part for part in content["parts"]}
    name = ", ".join(part for part in (patient["family_name"], patient["given_names"]) if part)
    identifier = patient["identifier"]
    if identifier:
        issuer = f" ({identifier['issuer']})" if identifier["issuer"] else ""
        identifier = f"{identifier['scheme']}{issuer}: {identifier['value']}"
    collected = laboratory_display(case["collected_on"])
    if case["collected_time"]:
        collected = f"{collected} {laboratory_display(case['collected_time'])}"
    client = content["client"]
    consultation = content.get("consultation")
    clinical = content.get("clinical")
    types = clinical and {row["designator"]: row["specimen_type"] for row in clinical["specimens"]}
    diagnoses = [
        {**entry, "heading": _parts_heading(entry["parts"], by_letter, consultation=consultation)}
        for entry in content["diagnoses"]
    ]
    parts = [
        {
            **part,
            "heading": _parts_heading(
                [part["designator"]], by_letter, consultation=consultation, types=types
            ),
        }
        for part in content["parts"]
    ]
    cytology_workflow = cytology_workflow or "cytology" in content or "gynecology" in content
    kind = VersionKind(content["version"]["kind"])
    shown = {
        "number": content["version"]["number"],
        "kind": kind.label,
        "laboratory": content["laboratory"],
        "demonstration": case["demonstration"] or patient["demonstration"],
        "case_label": case_label(case["number"], case["demonstration"]),
        "patient": patient,
        "patient_label": (name or "No name recorded")
        + (" (demonstration)" if patient["demonstration"] else ""),
        "identifier": identifier,
        "age": str(Age(**patient["age"])) if patient["age"] else "",
        "client": f"{client['name']}, {client['site']}" if client["site"] else client["name"],
        "clinician": content["clinician"],
        "collected": collected,
        "received": laboratory_display(case["received_at"]),
        "remote_reviews": [
            f"Remote site {entry['code']} ({entry['version']})"
            for entry in content.get("remote_reviews", ())
        ],
        "clinical_history": case["clinical_history"],
        "diagnoses": diagnoses,
        "markers": display_markers(content.get("markers", ())),
        "microscopic": [entry for entry in diagnoses if entry["microscopic"]],
        "parts": parts,
        "cytology_workflow": cytology_workflow,
        "consultation": consultation,
        "gross_parts": [
            part
            for part in parts
            if part["gross"]
            or not (cytology_workflow or consultation or clinical or part.get("rejected"))
        ],
        "affected_parts": [part for part in parts if part.get("dispositions")],
        "call_log": display_call_log(content.get("call_log")),
        **(_signature(signature) if signature else {"signer": "", "signed_at": ""}),
    }
    if clinical:
        shown["clinical"] = [
            {
                "heading": part["heading"],
                "rejected": row["rejected"],
                "tests": [_clinical_test(test) for test in row["tests"]],
            }
            for part, row in zip(parts, clinical["specimens"], strict=True)
        ]
    if section := content.get("intraoperative"):
        shown["intraoperative"] = display_intraoperative(section)
    for key, display in (("cytology", _cytology), ("gynecology", _gynecology)):
        if key in content:
            shown[key] = display(content[key])
            for part in shown[key]["parts"]:
                part["heading"] = _parts_heading(
                    [part["designator"]], by_letter, consultation=consultation
                )
    if kind == VersionKind.ADDENDUM:
        addition = content["addition"]
        original = addition["original"]
        amended = original["version"]["kind"] == VersionKind.AMENDMENT
        title = "Amended report" if amended else "Original report"
        shown["addition"] = _addition(addition, signature, f"Addendum to {addition['target']}")
        shown["addition"]["original"] = {
            "heading": f"{title} {original['version']['number']}",
            "amended": amended,
            **_signature(original["signature"]),
        }
    elif kind == VersionKind.AMENDMENT:
        amendment = content["amendment"]
        category = amendment["category"]
        shown["amendment"] = {
            "target": amendment["target"],
            "source": amendment["source"],
            "category": f"{category['name']} ({category['code']})",
            "reason": amendment["reason"],
            "changes": amendment["changes"],
            "markers": display_markers(amendment.get("markers", ())),
        }
        replacement = amendment.get("referral")
        if replacement:
            shown["amendment"]["referral"] = _corrected_referral(replacement)
        preserved = amendment["preserved"]
        if preserved:
            heading = "Historical addendum" if replacement else "Unchanged addendum"
            shown["addition"] = _addition(
                preserved, preserved["signature"], f"{heading} {preserved['version']['number']}"
            )
    # In the staff document, keep each signature below any sections it covers.
    placement = (shown["call_log"] or {}).get("placement")
    before_signature = placement == CallLogPlacement.BEFORE_SIGNATURE
    if addition := shown.get("addition"):
        addition["separate_signature"] = bool(addition["markers"]) or (
            kind == VersionKind.ADDENDUM and before_signature
        )
    shown["closing_signature"] = kind != VersionKind.ADDENDUM and (
        before_signature
        or bool(shown.get("amendment", {}).get("markers"))
        or bool(shown.get("amendment", {}).get("referral"))
    )
    return shown


@sensitive_variables()
def render_html(content):
    """The signed document `content` (reports.content.signed) as the report's HTML."""
    return render_to_string(TEMPLATE, presentation(content))


# A character no served face holds, named by the fields that hold one (core.pdf.check_printable).
Unprintable = UnprintableText


def _parts_label(letters):
    return f"part {letters[0]}" if len(letters) == 1 else f"parts {', '.join(letters)}"


def _signature_fields(label, signature):
    return [
        (f"the {label} signature meaning", signature["meaning"]),
        (f"the {label} signer's name", signature["signer"]["name"]),
    ]


@sensitive_variables()
def _intraoperative_fields(section):
    for row in display_intraoperative(section):
        yield "the intraoperative consultation heading", row["heading"]
        yield "the intraoperative consultation type", row["kind"]
        for item in row["materials"]:
            yield "the intraoperative material identifier", item["identifier"]
            yield "the intraoperative material status", item["status"]
        yield "the intraoperative receipt time", row["received"]["label"]
        yield "the preliminary diagnosis", row["preliminary"]
        yield "the preliminary reporter's name", row["speaker"]
        yield "the preliminary reporting time", row["reported"]["label"]
        yield "the intraoperative correlation", row["outcome"]
        if correction := row.get("correction"):
            yield "the correcting report number", correction["version"]
            yield "the correlation corrector's name", correction["recorder"]
            yield "the correlation correction time", correction["recorded"]["label"]
        yield "the intraoperative reviewer's name", row["reviewer"]
        yield "the intraoperative review time", row["reviewed"]["label"]


@sensitive_variables()
def _marker_fields(section):
    for row in display_markers(section.get("markers", ())):
        yield "the marker output", row["heading"]
        yield "the marker name or code", row["marker"]
        yield "the marker result from the list", row["choice"]
        yield "the marker result text", row["narrative"]
        yield "the marker intensity or unit", row["intensity"]
        yield "the marker proportion or unit", row["proportion"]
        yield "the correcting report number", row["corrected_in"]
        yield "the marker recorder's name", row["recorder"]
        yield "the marker recording time", row["recorded_display"]


@sensitive_variables()
def _choice_fields(label, row):
    yield label, row["wording"]
    if "corrected_in" in row:
        yield "the correcting report number", row["corrected_in"]
        yield "the corrector's name", row["recorder"]
        yield "the correction time", row["recorded_display"]


@sensitive_variables()
def _gynecology_fields(section):
    shown = _gynecology(section)
    yield from _choice_fields("the interpretation", shown["interpretation"])
    for part in shown["parts"]:
        yield "the cytology part", part["designator"]
        yield "the preparation", part["preparation"]
        yield "the checked slides", part["slides"]
        yield from _choice_fields(f"part {part['designator']}'s adequacy", part["adequacy"])
    yield "the screener's name", shown["screener"]
    yield "the screening time", shown["screened_display"]
    yield "the release route", shown["route"]
    if review := shown["review"]:
        yield "the original report number", review["version"]
        yield "the original signer's name", review["signer"]
        yield "the original signing time", review["signed_display"]


@sensitive_variables()
def _cytology_fields(section):
    shown = _cytology(section)
    if review := shown.get("review"):
        yield "the original cytology report number", review["version"]
        yield "the cytology reviewer's name", review["signer"]
        yield "the cytology review time", review["signed_display"]
    for part in shown["parts"]:
        yield "the cytology part", part["designator"]
        for item in part["preparations"]:
            yield "the preparation code", item["code"]
            yield "the preparation kind", item["kind"]
            yield "the checked slides", item["slides"]
        yield f"part {part['designator']}'s adequacy", part["adequacy"]
        if "corrected_in" in part:
            yield "the correcting report number", part["corrected_in"]
            yield "the adequacy corrector's name", part["recorder"]
            yield "the adequacy correction time", part["recorded_display"]


@sensitive_variables()
def _clinical_fields(section):
    for row in section["specimens"]:
        letter = row["designator"]
        yield f"specimen {letter}'s type", row["specimen_type"]
        for test in row["tests"]:
            yield f"a test on specimen {letter}", _joined(test["name"], test["code"])
            lines = [*test["fields"]]
            for number, replaced in replacements(test):
                yield "the correcting report number", number
                lines += replaced
            for line in lines:
                result = f"a result of {test['code']} on specimen {letter}"
                yield f"the name or unit of {result}", _joined(line["name"], line["unit"])
                yield result, line["value"]
                yield f"why {result} cannot be given", line["not_given"]


@sensitive_variables()
def _referral_fields(referral, summary):
    yield "the send-out test", referral["test"]
    for place in referral["locations"]:
        yield "the performing laboratory's name", place["name"]
        yield "the performing laboratory's address", place["address"]
    yield "the local send-out summary", summary


@sensitive_variables()
def _corrected_referral_fields(referral):
    shown = _corrected_referral(referral)
    return [
        *_referral_fields(shown, shown["summary"]),
        ("the correcting report number", shown["corrected_in"]),
        ("the send-out summary corrector's name", shown["recorder"]),
        ("the send-out summary correction time", shown["recorded_display"]),
    ]


@sensitive_variables()
def _addition_fields(number, addition, signature, *, before_signature=()):
    words = (
        list(_referral_fields(addition["referral"], addition["text"]))
        if "referral" in addition
        else [("the addendum text", addition["text"])]
    )
    return [
        ("the addendum number", number),
        ("the supplemented report number", addition["target"]),
        *words,
        ("the further-work results", addition["results"]),
        *_marker_fields(addition),
        *before_signature,
        *_signature_fields("addendum", signature),
    ]


@sensitive_variables()
def _call_log_fields(call_log):
    fields = []
    for entry in call_log.get("entries", ()):
        fields.extend(
            (
                ("the call log's time", entry["occurred_display"]),
                ("the call log's method", entry["method_label"]),
                ("the call log's speaker name", entry["speaker_name"]),
                ("the call log's recipient name", entry["recipient_name"]),
                ("the call log's read-back", entry["read_back_label"]),
                ("the call log's communicated text", entry["message"]),
            )
        )
    return fields


@sensitive_variables()
def printed_fields(content):
    """(label, text) of every value of `content` the report prints, in the report's order: the
    label names the field, never its value."""
    case, patient = content["case"], content["patient"]
    identifier = patient["identifier"] or {}
    signature = content.get("signature") or {}
    call_log = display_call_log(content.get("call_log")) or {}
    call_fields = _call_log_fields(call_log)
    before_signature = call_log.get("placement") == CallLogPlacement.BEFORE_SIGNATURE
    fields = [
        ("the laboratory's name", content["laboratory"]["name"]),
        ("the laboratory's address", " ".join(content["laboratory"]["address"])),
        ("the case number", case["number"]),
        ("the patient's name", _joined(patient["family_name"], patient["given_names"])),
        ("the patient number", patient["number"]),
        ("the patient's identifier", _joined(*identifier.values())),
        ("the patient's sex", patient["sex"]),
        ("the client", _joined(*content["client"].values())),
        ("the ordering clinician", content["clinician"] or ""),
        *(("the remote site", entry["code"]) for entry in content.get("remote_reviews", ())),
    ]
    if consultation := content.get("consultation"):
        fields.append(("the outside case number", consultation["reference"]))
        for group in consultation["parts"]:
            fields.append(("the consultation part", group["designator"]))
            for item in group["items"]:
                fields.extend(
                    [
                        ("the received item kind", item["kind"]),
                        ("the received item identifier", item["identifier"]),
                        ("the received item status", item["status"]),
                    ]
                )
    kind = content["version"]["kind"]
    if kind == VersionKind.ADDENDUM:
        addition = content["addition"]
        original = addition["original"]
        amended = original["version"]["kind"] == VersionKind.AMENDMENT
        fields += _addition_fields(
            content["version"]["number"],
            addition,
            signature,
            before_signature=call_fields if before_signature else (),
        )
        label = "the amended report number" if amended else "the original report number"
        fields.append((label, original["version"]["number"]))
    elif kind == VersionKind.AMENDMENT:
        amendment = content["amendment"]
        fields += [
            ("the amended report number", content["version"]["number"]),
            ("the replaced report number", amendment["target"]),
            ("the source report number", amendment["source"]),
            ("the amendment category", amendment["category"]["name"]),
            ("the amendment category code", amendment["category"]["code"]),
            ("the amendment reason", amendment["reason"]),
            ("the changed fields", " ".join(amendment["changes"])),
        ]
        if referral := amendment.get("referral"):
            fields += _corrected_referral_fields(referral)
        preserved = amendment["preserved"]
        if preserved:
            fields += _addition_fields(
                preserved["version"]["number"], preserved, preserved["signature"]
            )
    if "gynecology" in content:
        fields += _gynecology_fields(content["gynecology"])
    elif "clinical" in content:
        fields += _clinical_fields(content["clinical"])
    else:
        for entry in content["diagnoses"]:
            parts = _parts_label(entry["parts"])
            fields += [
                (f"the diagnosis of {parts}", entry["diagnosis"]),
                (f"the comment on {parts}", entry["comment"]),
            ]
    if call_log.get("placement") == CallLogPlacement.AFTER_DIAGNOSES:
        fields += call_fields
    fields += _intraoperative_fields(content.get("intraoperative"))
    fields += _marker_fields(content)
    for entry in content["diagnoses"]:
        parts = _parts_label(entry["parts"])
        fields.append((f"the microscopic description of {parts}", entry["microscopic"]))
    if "cytology" in content:
        fields += _cytology_fields(content["cytology"])
    for part in content["parts"]:
        label = _parts_label([part["designator"]])
        fields += [
            (f"{label}'s source", f"{part['site']} {part['laterality']}"),
            (f"{label}'s gross description", part["gross"]),
        ]
    for part in content["parts"]:
        label = _parts_label([part["designator"]])
        for decision in part.get("dispositions", ()):
            fields += [
                (f"{label}'s condition", decision["condition"]),
                (f"{label}'s decision", decision["outcome"]),
                (f"{label}'s disposition", decision["disposition"]),
            ]
    fields.append(("the clinical history", case["clinical_history"]))
    if kind == VersionKind.AMENDMENT:
        fields += _marker_fields(amendment)
    if before_signature and kind != VersionKind.ADDENDUM:
        fields += call_fields
    if kind == VersionKind.ADDENDUM:
        fields += _signature_fields("amendment" if amended else "original", original["signature"])
    elif kind == VersionKind.AMENDMENT:
        fields += _signature_fields("amendment", signature)
    elif signature:
        fields.append(("the signer's name", signature["signer"]["name"]))
    return [(label, text or "") for label, text in fields]


@sensitive_variables()
def composed(value):
    """`value`, a document or any part of it, with every text in Unicode's composed form (NFC)."""
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, dict):
        return {key: composed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [composed(item) for item in value]
    return value


@sensitive_variables()
def render_pdf(content):
    """The PDF bytes of the signed document `content`, every value in its composed form
    (`composed`). Every value it prints is checked first, in that form (core.pdf.check_printable):
    Unprintable names the fields that hold a character it does not print. Raises
    core.pdf.RenderError when it cannot be printed as asked."""
    printed = composed(content)
    check_printable(printed_fields(printed))
    return render_document(render_html(printed))
