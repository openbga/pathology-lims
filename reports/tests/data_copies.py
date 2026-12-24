"""Compares a report version's data copy with the document its PDF is printed from."""

import json
import re
from html import unescape

from reports import data_copy, render

# What the PDF prints in its own words. The copy gives the format's fixed value for it.
WORDED = (
    "the call log's method",
    "the call log's read-back",
    "the release route",
    "the intraoperative consultation type",
    "the intraoperative correlation",
)
PRINTED_WORDS = {"Part", "Output", "Consultation", "revision", ""}
# The copy's keys whose value the PDF words its own way, or that only the copy has.
FIXED_VALUES = {"format", "section", "title", "kind", "correlation", "method", "placement"}
FIXED_VALUES |= {"release_route", "section_codes", "unit"}
# The records' own keys, and what the copy must never name.
PRIVATE = re.compile(r"(^|_)(id|pk|sha256|sequence|account|username|location|call|slide_id)$")


def leaves(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item, path)
    else:
        yield path, value


def _plain(text):
    return " ".join(text.split())


def _tokens(text):
    return {token.strip("(),:·") for token in text.split()} - PRINTED_WORDS


def check_copy(content, codes=None):
    """The copy of `content`, after checking that it states what the PDF prints and no more."""
    content = render.composed(content)
    copy = data_copy.build(content, codes)
    assert json.loads(data_copy.encode(copy)) == copy
    assert list(dict.fromkeys(entry["section"] for entry in copy["sections"])) == [
        key for key in data_copy.SECTIONS if key in {e["section"] for e in copy["sections"]}
    ]
    found = list(leaves(copy))
    # No more than the PDF.
    html = render.render_html(content)
    printed = _plain(unescape(re.sub(r"<[^>]+>", " ", html.partition("</style>")[2])))
    for path, value in found:
        assert not any(PRIVATE.search(key) for key in path), path
        own_code = len(path) == 2 and path[0] == "sections" and path[1] == "code"
        if FIXED_VALUES & set(path) or own_code or value is None or isinstance(value, bool):
            continue
        # The PDF prints instants in words of its own; their day is enough here.
        value = value[:10] if str(path[-1]).endswith("_at") else str(value)
        assert _plain(value) in printed, f"{'.'.join(path)} is not in the PDF"
    # No less than the PDF.
    stated = [str(value) for _path, value in found]
    words = {word for value in stated for word in _tokens(value)}
    lowered = {word.lower() for word in words}
    for label, text in render.printed_fields(content):
        if label in WORDED or label.endswith(" time"):
            continue
        missing = _tokens(text) - words
        if label == "the marker output":
            missing = {word for word in missing if word.lower() not in lowered}
        assert not missing, f"{label} is not in the copy"
    return copy
