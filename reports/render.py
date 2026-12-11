"""A report version's PDF, rendered from its frozen content and nothing else.

`render_html(content)` lays the signed document (reports.content) out as HTML with the template
reports/report.html: every value comes from the content, escaped by the template, and dates are
shown through reports.content.laboratory_display. Every page carries the laboratory, the case
number and the version number in its running header and "Page N of M" in its footer, and the
report ends with an end-of-report line. `render_pdf(content)` prints it through core.pdf, which
loads only the vendored fonts, fetches nothing from outside and fails (RenderError) rather than
print something else.
"""

from django.template.loader import render_to_string
from django.views.decorators.debug import sensitive_variables

from cases.models import case_label
from core.pdf import render_document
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


@sensitive_variables()
def render_pdf(content):
    """The PDF bytes of the signed document `content`. Raises core.pdf.RenderError when it cannot
    be printed as asked."""
    return render_document(render_html(content))
