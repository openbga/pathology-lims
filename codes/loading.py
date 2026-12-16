"""Reading a laboratory's concept file: CSV in UTF-8, one concept per row.

The first row names the columns. Two are required, `code` and `display` (in any order, any letter
case); other columns are ignored. A file is read whole and refused whole: every row must give a
code and a display within their limits, and no code may appear twice. The refusal names the rows
(counted as lines of the file, the header being line 1), up to ERRORS_SHOWN of them.

The file is the complete list of the version it carries: codes.services.load_concepts retires the
concepts it leaves out.
"""

import csv
import hashlib
import io
import unicodedata
from dataclasses import dataclass

from django.core.exceptions import ValidationError

from .models import CODE_MAX, DISPLAY_MAX

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 100_000
ERRORS_SHOWN = 20
REQUIRED = ("code", "display")


@dataclass(frozen=True)
class ReadFile:
    name: str
    sha256: str
    concepts: dict  # code: display, in the file's order


def has_control(value):
    """Whether `value` holds a control character or a line or paragraph separator (Unicode
    categories Cc, Zl and Zp), which a code or a display text on one line never needs."""
    return any(unicodedata.category(char) in ("Cc", "Zl", "Zp") for char in value)


def read_concepts(uploaded):
    """The concepts of `uploaded` (a Django UploadedFile) as a ReadFile, or a ValidationError
    naming what to correct."""
    if uploaded.size > MAX_BYTES:
        raise ValidationError(
            f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB. Split the code system's "
            "concepts into a smaller file or ask the system administrator."
        )
    digest = hashlib.sha256()
    chunks = []
    for chunk in uploaded.chunks():
        digest.update(chunk)
        chunks.append(chunk)
    raw = b"".join(chunks)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError("Save the file as CSV in UTF-8 and load it again.") from None
    if "\x00" in text:
        raise ValidationError("The file holds a null character. Save it as CSV in UTF-8.")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = next(reader, None)
        if header is None:
            raise ValidationError("The file is empty. Its first row names the columns.")
        columns = [name.strip().lower() for name in header]
        missing = [name for name in REQUIRED if name not in columns]
        if missing:
            raise ValidationError(
                "The first row must name the columns code and display. Missing: "
                f"{', '.join(missing)}."
            )
        twice = [name for name in REQUIRED if columns.count(name) > 1]
        if twice:
            raise ValidationError(f"The first row names {', '.join(twice)} more than once.")
        at_code, at_display = columns.index("code"), columns.index("display")
        concepts, lines, errors, rows = {}, {}, [], 0
        for row in reader:
            line = reader.line_num
            if not any(cell.strip() for cell in row):
                continue
            rows += 1
            if rows > MAX_ROWS:
                break  # refused below; the rest of the file is not read
            code = row[at_code].strip() if at_code < len(row) else ""
            display = row[at_display].strip() if at_display < len(row) else ""
            problem = None
            if not code:
                problem = "no code"
            elif len(code) > CODE_MAX:
                problem = f"a code longer than {CODE_MAX} characters"
            elif has_control(code):
                problem = "a control character in the code"
            elif not display:
                problem = "no display text"
            elif len(display) > DISPLAY_MAX:
                problem = f"display text longer than {DISPLAY_MAX} characters"
            elif has_control(display):
                problem = "a control character in the display text"
            elif code in concepts:
                problem = f"code {code} again (first on line {lines[code]})"
            if problem:
                errors.append(f"Line {line}: {problem}.")
                continue
            concepts[code] = display
            lines[code] = line
    except csv.Error as exc:
        raise ValidationError(f"The file is not readable as CSV: {exc}.") from None
    if errors:
        shown = errors[:ERRORS_SHOWN]
        more = len(errors) - len(shown)
        if more:
            shown.append(f"And {more} more line{'s' if more != 1 else ''}.")
        raise ValidationError(["Correct these lines and load the file again.", *shown])
    if rows > MAX_ROWS:
        raise ValidationError(
            f"The file has more than {MAX_ROWS:,} concepts. Split it into smaller files."
        )
    if not concepts:
        raise ValidationError("The file has no concepts below its first row.")
    return ReadFile(name=uploaded.name or "", sha256=digest.hexdigest(), concepts=concepts)
