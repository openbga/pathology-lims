"""CSV files as this app reads and writes them: UTF-8, the first row naming the columns.

A cell that a spreadsheet would run as a formula is written with "Text " before it
(core.spreadsheets, as in every CSV download) and read back without it, so an exported file
imports as the records it came from. Files are read whole and refused whole.
"""

import csv
import io

from django.core.exceptions import ValidationError

from core.spreadsheets import original_text, spreadsheet_text

MAX_BYTES = 1024 * 1024
# A new clinician with two identifiers and two organizations takes about 60 queries, and a request
# ends after 60 seconds (Dockerfile, gunicorn). 200 of them take about 10 seconds on an idle
# machine, which leaves room for a slow one. As many identifiers and account codes spread over
# fewer rows take about as long.
MAX_ROWS = 200
MAX_VALUES = 800
DELIMITERS = ",;\t"  # spreadsheets write the list separator of their own regional settings
MANY = ";"  # between the values of one cell that holds several


def read_cell(raw):
    """A cell as the person or the export meant it: trimmed, one kind of line ending, and without
    the marker that keeps a spreadsheet from running it."""
    return original_text(raw.replace("\r\n", "\n").replace("\r", "\n")).strip()


def split_values(text):
    """The values of a cell that holds several. One that contains the separator is quoted."""
    try:
        rows = list(csv.reader([text], delimiter=MANY, skipinitialspace=True, strict=True))
    except csv.Error:
        raise ValidationError(f'Separate values with "{MANY}".') from None
    return [value.strip() for row in rows for value in row if value.strip()]


def join_values(values):
    if not values:
        return ""
    out = io.StringIO()
    csv.writer(out, delimiter=MANY, lineterminator="").writerow(values)
    return out.getvalue()


def _header(names, columns, keys):
    problems = []
    unknown = [name or "(blank)" for name in names if name not in columns]
    twice = sorted({name for name in names if name and names.count(name) > 1})
    missing = [name for name in keys if name not in names]
    if unknown:
        problems.append(
            f"Unknown columns: {', '.join(unknown)}. This file takes: {', '.join(columns)}."
        )
    if twice:
        problems.append(f"The first row names these columns more than once: {', '.join(twice)}.")
    if missing:
        problems.append(f"The first row must name the column {', '.join(missing)}.")
    if problems:
        raise ValidationError(problems)


def read(text, *, columns, keys):
    """[(line, {column: cell} or None)] of a decoded file; None for a row with another number of
    cells than the first. Raises ValidationError for a file that cannot be read as these columns."""
    if "\x00" in text:
        raise ValidationError("The file holds a null character. Save it as CSV in UTF-8.")
    first = text.split("\n", 1)[0]
    delimiter = max(DELIMITERS, key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    rows = []
    try:
        header = next(reader, None)
        if not header:
            raise ValidationError("The file is empty. Its first row names the columns.")
        names = [name.strip().lower() for name in header]
        _header(names, columns, keys)
        line = reader.line_num + 1
        for raw in reader:
            start, line = line, reader.line_num + 1
            if not any(cell.strip() for cell in raw):
                continue
            if len(rows) == MAX_ROWS:
                raise ValidationError(
                    f"The file has more than {MAX_ROWS:,} rows. Split it into smaller files."
                )
            cells = None
            if len(raw) == len(names):
                cells = {name: read_cell(cell) for name, cell in zip(names, raw, strict=True)}
            rows.append((start, cells))
    except csv.Error as exc:
        raise ValidationError(
            f"The file is not readable as CSV near line {reader.line_num}: {exc}."
        ) from None
    if not rows:
        raise ValidationError("The file has no rows below its first row.")
    return rows


def write(columns, rows):
    """The bytes of a file with these columns: a byte-order mark first, so that spreadsheets read
    it as UTF-8, and every cell quoted."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(columns)
    writer.writerows([spreadsheet_text(row.get(name, "")) for name in columns] for row in rows)
    return out.getvalue().encode("utf-8-sig")
