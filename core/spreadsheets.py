"""Text for a CSV cell that a spreadsheet must not run as a formula, and that text read back."""

import unicodedata

MARKER = "Text "


def spreadsheet_text(value):
    """`value`, with the marker before it when its first visible character starts a formula. A
    value that starts with the marker is marked too, so protected and literal text stay distinct."""
    if value.startswith(MARKER):
        return f"{MARKER}{value}"
    for char in unicodedata.normalize("NFKC", value):
        if char in "=+-@\t\r\n":
            return f"{MARKER}{value}"
        if not (char.isspace() or unicodedata.category(char) in {"Cc", "Cf"}):
            break
    return value


def original_text(cell):
    """The value `spreadsheet_text` wrote as `cell`; any other cell is returned as it is."""
    value = cell.removeprefix(MARKER)
    return value if spreadsheet_text(value) == cell else cell
