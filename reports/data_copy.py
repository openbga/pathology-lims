"""A report version's machine-readable copy: the format `pl.report-data/1` (docs/report-data.md).

`build(content, codes)` states what the version's PDF prints and nothing more, from the same
frozen content (reports.content). Every value is read by name from a list written here, so a record
number, an account id or a later addition to the content stays out until someone adds it here. What
a section prints is decided once, by reports.render.presentation: a section the PDF leaves out is
left out. Text is given as it was typed: the PDF prints it in Unicode's composed form.

Removing or renaming a key, or changing what a value means, is a new format. Adding a key is not,
and readers ignore the keys they do not know.

The laboratory's own code for each section comes from the set of codes in force when the version
was signed (`codes_for`). That set never changes, so neither does the copy.

The copy holds the patient's identity. reports.selectors decides who reads it, and nothing here logs
it or keeps it in an error report.
"""

import json

from django.views.decorators.debug import sensitive_variables

from .content import laboratory_display
from .models import SectionCodes, VersionKind
from .render import presentation, replacements

FORMAT = "pl.report-data/1"
CONTENT_TYPE = "application/json"
# The sections in the order a copy lists them, by the key the format gives each. The keys never
# change. The names are the PDF's headings, as the setup page shows them.
SECTIONS = {
    "consultation": "Consultation on outside material",
    "amendment": "Amendment",
    "send_out_correction": "Corrected send-out summary",
    "addendum": "Addendum",
    "gynecologic_screening": "Gynecologic screening",
    "diagnosis": "Diagnosis",
    "clinical_results": "Clinical results",
    "call_log": "Call log",
    "intraoperative": "Intraoperative consultations",
    "markers": "Marker results",
    "microscopic": "Microscopic description",
    "cytology": "Cytology preparations",
    "gross": "Gross description",
    "disposition": "Specimen condition and disposition",
    "clinical_history": "Clinical history",
    "marker_corrections": "Corrected addendum marker results",
}


def codes_for(version_pk):
    """The set of section codes in force when version `version_pk` was signed, or None for none.

    A set applies to the versions signed after it was saved. Saving one holds the laboratory row,
    which every signature shares from before it takes its version's id (reports.content.
    hold_sources), so the two never overlap and the ids alone say which came first."""
    return SectionCodes.objects.filter(after_version__lt=version_pk).order_by("-revision").first()


def _pick(row, *keys):
    return {key: row[key] for key in keys}


@sensitive_variables()
def _signature(signature):
    return {
        "meaning": signature["meaning"],
        "signer": signature["signer"]["name"],
        "signed_at": signature["signed_at"],
    }


@sensitive_variables()
def _correction(row):
    """Who corrected a value in which version, or None for a value never corrected."""
    if "corrected_in" not in row:
        return None
    return {
        "version": row["corrected_in"],
        "corrected_by": row["recorder"],
        "corrected_at": row["recorded_at"],
    }


@sensitive_variables()
def _markers(rows, corrected=()):
    """`corrected`: an amendment's corrections of these results, which it prints on their own."""
    superseded = {row["output"]: row["corrected_in"] for row in corrected}
    return [
        {
            **_pick(row, "part", "output", "kind"),
            "marker": _pick(row, "code", "name", "revision"),
            "result": _pick(row["choice"], "code", "name", "revision") if row["choice"] else None,
            "result_text": row["narrative"] or None,
            "intensity": row["intensity"] or None,
            "intensity_unit": row["intensity_unit"] or None,
            "proportion": row["proportion"] or None,
            "proportion_unit": row["proportion_unit"] or None,
            # As the PDF: a corrected result names its corrector in place of its recorder.
            "recorded_by": None if "corrected_in" in row else row["recorder"],
            "recorded_at": None if "corrected_in" in row else row["recorded_at"],
            "correction": _correction(row),
            "superseded_by": superseded.get(row["output"]),
        }
        for row in rows
    ]


@sensitive_variables()
def _referral(referral, summary):
    return {
        "test": referral["test"],
        "performing_laboratories": [
            _pick(place, "name", "address") for place in referral["locations"]
        ],
        "summary": summary,
    }


@sensitive_variables()
def _consultation(section):
    return {
        "outside_case_number": section["reference"],
        "parts": [
            {
                "part": group["designator"],
                "items": [_pick(item, "identifier", "kind", "status") for item in group["items"]],
            }
            for group in section["parts"]
        ],
    }


@sensitive_variables()
def _addendum(number, addition, signature, *, replaced=False, corrected=()):
    """An addendum's own findings. An amendment that keeps it says whether it replaced the send-out
    summary, and which marker results it `corrected`."""
    referral = addition.get("referral")
    return {
        "number": number,
        "supplements": addition["target"],
        "historical": replaced,
        "text": None if referral else addition["text"],
        "send_out": _referral(referral, addition["text"]) if referral else None,
        "further_work_results": addition["results"] or None,
        "markers": _markers(addition.get("markers", ()), corrected),
        "signature": _signature(signature),
    }


@sensitive_variables()
def _amendment(amendment):
    return {
        "replaces": amendment["target"],
        "source": amendment["source"],
        "category": _pick(amendment["category"], "code", "name"),
        "reason": amendment["reason"],
        "changed_fields": list(amendment["changes"]),
    }


@sensitive_variables()
def _original_review(section):
    review = section["review"]
    return {
        "version": review["version"],
        "signer": review["signer"]["name"],
        "signed_at": review["signed_at"],
    }


@sensitive_variables()
def _choice(row):
    return {"wording": row["wording"], "correction": _correction(row)}


@sensitive_variables()
def _gynecology(section):
    return {
        "interpretation": _choice(section["interpretation"]),
        "parts": [
            {
                "part": part["designator"],
                "preparation": part["preparation"],
                "slides": [slide["code"] for slide in part["slides"]],
                "adequacy": _choice(part["adequacy"]),
            }
            for part in section["parts"]
        ],
        "screened_by": section["screener"]["name"],
        "screened_at": section["screened_at"],
        "release_route": section["route"],
        "original_release": _original_review(section),
    }


@sensitive_variables()
def _results(lines):
    return [
        {
            "name": line["name"],
            "value": line["value"] or None,
            "unit": line["unit"] or None,
            "not_given": line["not_given"] or None,
        }
        for line in lines
    ]


@sensitive_variables()
def _clinical(section):
    return {
        "specimens": [
            {
                "part": row["designator"],
                **_pick(row, "specimen_type", "rejected"),
                "tests": [
                    {
                        **_pick(test, "code", "name"),
                        "results": _results(test["fields"]),
                        "corrections": [
                            {"version": number or None, "replaced_results": _results(replaced)}
                            for number, replaced in replacements(test)
                        ],
                    }
                    for test in row["tests"]
                ],
            }
            for row in section["specimens"]
        ]
    }


@sensitive_variables()
def _cytology(section):
    return {
        "original_review": _original_review(section),
        "parts": [
            {
                "part": part["designator"],
                "preparations": [
                    {**_pick(item, "code", "kind"), "slides": list(item["slides"])}
                    for item in part["preparations"]
                ],
                "adequacy": {"wording": part["adequacy"], "correction": _correction(part)},
            }
            for part in section["parts"]
        ],
    }


@sensitive_variables()
def _intraoperative(section):
    return {
        "entries": [
            {
                "number": entry["number"],
                "part": entry["designator"],
                "kind": entry["kind"],
                "materials": [_pick(item, "identifier", "status") for item in entry["materials"]],
                "received_at": entry["received_at"],
                "preliminary_diagnosis": entry["preliminary"],
                "deferred": entry["deferred"],
                "reported_by": entry["speaker_name"],
                "reported_at": entry["reported_at"],
                "correlation": entry["outcome"],
                "reviewed_by": entry["reviewer"],
                "reviewed_at": entry["reviewed_at"],
                "correction": _correction(entry),
            }
            for entry in section["entries"]
        ]
    }


@sensitive_variables()
def _call_log(section):
    return {
        "placement": section["placement"],
        "entries": [
            {
                "occurred_at": entry["occurred_at"],
                "method": entry["method"],
                "communicated_by": entry["speaker_name"],
                "received_by": entry["recipient_name"],
                "read_back": entry["read_back"],
                "message": entry["message"],
            }
            for entry in section["entries"]
        ],
    }


@sensitive_variables()
def _sections(content):
    """{key: values} of each section the PDF prints, in SECTIONS' order. Not a generator: Django
    cannot tell that a failed generator's variables are sensitive."""
    shown = presentation(content)
    found = {}
    amendment = content.get("amendment")
    if "consultation" in content:
        found["consultation"] = _consultation(content["consultation"])
    if amendment:
        found["amendment"] = _amendment(amendment)
        if correction := amendment.get("referral"):
            found["send_out_correction"] = {
                **_referral(correction, correction["summary"]),
                "withdrawn": correction["withdrawn"],
                "correction": _correction(correction),
            }
        if kept := amendment["preserved"]:
            found["addendum"] = _addendum(
                kept["version"]["number"],
                kept,
                kept["signature"],
                replaced="referral" in amendment,
                corrected=amendment.get("markers", ()),
            )
    elif "addition" in content:
        found["addendum"] = _addendum(
            content["version"]["number"],
            content["addition"],
            content["signature"],
        )
    if "gynecology" in content:
        found["gynecologic_screening"] = _gynecology(content["gynecology"])
    elif "clinical" in content:
        found["clinical_results"] = _clinical(content["clinical"])
    else:
        found["diagnosis"] = {
            "entries": [
                {
                    "parts": list(entry["parts"]),
                    "diagnosis": entry["diagnosis"],
                    "comment": entry["comment"] or None,
                }
                for entry in content["diagnoses"]
            ]
        }
    if content.get("call_log"):
        found["call_log"] = _call_log(content["call_log"])
    if content.get("intraoperative"):
        found["intraoperative"] = _intraoperative(content["intraoperative"])
    if content.get("markers"):
        found["markers"] = {"entries": _markers(content["markers"])}
    if shown["microscopic"]:
        found["microscopic"] = {
            "entries": [
                {"parts": list(entry["parts"]), "text": entry["microscopic"]}
                for entry in shown["microscopic"]
            ]
        }
    if "cytology" in content:
        found["cytology"] = _cytology(content["cytology"])
    if shown["gross_parts"]:
        found["gross"] = {
            "entries": [
                {"part": part["designator"], "text": part["gross"] or None}
                for part in shown["gross_parts"]
            ]
        }
    if shown["affected_parts"]:
        found["disposition"] = {
            "entries": [
                {
                    "part": part["designator"],
                    "condition": decision["condition"],
                    "decision": decision["outcome"],
                    "disposition": decision["disposition"],
                }
                for part in shown["affected_parts"]
                for decision in part["dispositions"]
            ]
        }
    found["clinical_history"] = {"text": content["case"]["clinical_history"] or None}
    if amendment and amendment.get("markers"):
        found["marker_corrections"] = {"entries": _markers(amendment["markers"])}
    return found


@sensitive_variables()
def _report(content):
    version = content["version"]
    findings = None
    if version["kind"] == VersionKind.ADDENDUM:
        original = content["addition"]["original"]
        findings = {
            "number": original["version"]["number"],
            "kind": original["version"]["kind"],
            "signature": _signature(original["signature"]),
        }
    return {
        "number": version["number"],
        "kind": version["kind"],
        "signature": _signature(content["signature"]),
        "findings_from": findings,
        "remote_reviews": [
            _pick(entry, "version", "code") for entry in content.get("remote_reviews", ())
        ],
    }


@sensitive_variables()
def _patient(patient):
    identifier, age = patient["identifier"], patient["age"]
    return {
        "number": patient["number"],
        "family_name": patient["family_name"] or None,
        "given_names": patient["given_names"] or None,
        "identifier": {
            "scheme": identifier["scheme"],
            "issuer": identifier["issuer"] or None,
            "value": identifier["value"],
        }
        if identifier
        else None,
        "sex": patient["sex"] or None,
        "age_at_collection": _pick(age, "value", "unit", "estimated") if age else None,
        "demonstration": patient["demonstration"],
    }


@sensitive_variables()
def build(content, codes=None):
    """The copy of the signed document `content`, with the section codes of `codes` (a
    SectionCodes, or None for a laboratory that had set none)."""
    laboratory, case, client = content["laboratory"], content["case"], content["client"]
    own = codes.codes if codes is not None else {}
    return {
        "format": FORMAT,
        "report": _report(content),
        "laboratory": {"name": laboratory["name"], "address": list(laboratory["address"])},
        "patient": _patient(content["patient"]),
        "case": {
            **_pick(case, "number", "demonstration", "collected_on"),
            "collected_time": laboratory_display(case["collected_time"]) or None,
            "received_at": case["received_at"],
        },
        "client": {"name": client["name"], "site": client["site"] or None},
        "clinician": content["clinician"] or None,
        "parts": [
            {
                "part": part["designator"],
                "site": part["site"] or None,
                "laterality": part["laterality"] or None,
            }
            for part in content["parts"]
        ],
        "section_codes": {"system": codes.system or None, "revision": codes.revision}
        if codes is not None
        else None,
        "sections": [
            {"section": key, "code": own.get(key), "title": SECTIONS[key], **values}
            for key, values in _sections(content).items()
        ],
    }


@sensitive_variables()
def encode(copy):
    """The bytes of a copy: UTF-8 JSON, indented for reading, its keys in the documented order."""
    return (json.dumps(copy, indent=2, ensure_ascii=False) + "\n").encode()
