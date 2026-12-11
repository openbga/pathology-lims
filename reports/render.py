"""A report version's PDF, rendered from its frozen content and nothing else.

`render_html(content)` lays the signed document (reports.content) out as HTML with the template
reports/report.html: every value comes from the content, escaped by the template, and dates are
shown through reports.content.laboratory_display. Every page carries the laboratory, the case
number and the version number in its running header and "Page N of M" in its footer, and the
report ends with an end-of-report line; the signature and the end line are kept together, and
every value wraps rather than run beyond the paper. `render_pdf(content)` prints it through
core.pdf, which loads only the vendored fonts, fetches nothing from outside and fails
(RenderError) rather than print something else. A character no font can draw fails it as
`Unprintable`, which names the fields that hold one (`printed_fields`: "the patient's name", say),
never a value.
"""

from django.template.loader import render_to_string
from django.views.decorators.debug import sensitive_variables

from cases.models import case_label
from core.pdf import RenderError, UnprintableText, render_document
from patients.ages import Age

from .content import laboratory_display
from .models import VersionKind

TEMPLATE = "reports/report.html"


def _parts_heading(letters, by_letter):
    """The parts' letters and sources: A, B. Skin, left forearm (Left); Skin, right shoulder."""
    sources = []
    for letter in letters:
        part = by_letter[letter]
        side = f" ({part['laterality']})" if part["laterality"] else ""
        sources.append(f"{part['site']}{side}")
    return f"{', '.join(letters)}. {'; '.join(sources)}"


@sensitive_variables()
def presentation(content):
    """The template's context: the content's values as the report shows them. A body not yet
    signed (the sign page's preview) has no signer or signing time."""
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
    diagnoses = [
        {**entry, "heading": _parts_heading(entry["parts"], by_letter)}
        for entry in content["diagnoses"]
    ]
    return {
        "number": content["version"]["number"],
        "kind": VersionKind(content["version"]["kind"]).label,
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
        "clinical_history": case["clinical_history"],
        "diagnoses": diagnoses,
        "microscopic": [entry for entry in diagnoses if entry["microscopic"]],
        "parts": [
            {**part, "heading": _parts_heading([part["designator"]], by_letter)}
            for part in content["parts"]
        ],
        "signer": signature["signer"]["name"] if signature else "",
        "signed_at": laboratory_display(signature["signed_at"]) if signature else "",
    }


@sensitive_variables()
def render_html(content):
    """The signed document `content` (reports.content.signed) as the report's HTML."""
    return render_to_string(TEMPLATE, presentation(content))


class Unprintable(RenderError):
    """The report holds a character no font can draw. `fields` names where, in the report's
    order ("the patient's name"), never what; the message says neither."""

    def __init__(self, fields):
        self.fields = tuple(fields)
        super().__init__("The report holds a character no font of the renderer can draw.")


def _joined(*values):
    return " ".join(value for value in values if value)


def _parts_label(letters):
    return f"part {letters[0]}" if len(letters) == 1 else f"parts {', '.join(letters)}"


@sensitive_variables()
def printed_fields(content):
    """(label, text) of every value of `content` the report prints, in the report's order: the
    label names the field, never its value."""
    case, patient = content["case"], content["patient"]
    identifier = patient["identifier"] or {}
    signature = content.get("signature") or {}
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
    ]
    for entry in content["diagnoses"]:
        parts = _parts_label(entry["parts"])
        fields += [
            (f"the diagnosis of {parts}", entry["diagnosis"]),
            (f"the comment on {parts}", entry["comment"]),
            (f"the microscopic description of {parts}", entry["microscopic"]),
        ]
    for part in content["parts"]:
        label = _parts_label([part["designator"]])
        fields += [
            (f"{label}'s source", f"{part['site']} {part['laterality']}"),
            (f"{label}'s gross description", part["gross"]),
        ]
    fields.append(("the clinical history", case["clinical_history"]))
    if signature:
        fields.append(("the signer's name", signature["signer"]["name"]))
    return [(label, text or "") for label, text in fields]


@sensitive_variables()
def render_pdf(content):
    """The PDF bytes of the signed document `content`. Raises core.pdf.RenderError when it cannot
    be printed as asked: Unprintable, naming the fields, for a character no font can draw."""
    try:
        return render_document(render_html(content))
    except UnprintableText as exc:
        characters = {chr(point) for point in exc.codepoints}
        fields = [
            label for label, text in printed_fields(content) if not characters.isdisjoint(text)
        ]
        raise Unprintable(dict.fromkeys(fields)) from None
