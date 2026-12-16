"""Reading a concept file: what is accepted and what is refused, whole, with the lines named."""

import hashlib

import pytest
from django.core.exceptions import ValidationError

from codes import loading

from .conftest import csv_file, read


def messages(text):
    with pytest.raises(ValidationError) as caught:
        read(text)
    return caught.value.messages


def test_reads_codes_and_displays_in_any_column_order_ignoring_other_columns():
    text = 'Extra,DISPLAY, Code \nx,"Invented, with a comma",A-1\ny,  Spaced text  , B-2 \n\n'
    result = read(text, name="sites.csv")
    assert result.concepts == {"A-1": "Invented, with a comma", "B-2": "Spaced text"}
    assert result.name == "sites.csv"
    assert result.sha256 == hashlib.sha256(text.encode()).hexdigest()


def test_a_byte_order_mark_is_accepted():
    assert read("\ufeffcode,display\nA,Invented\n".encode()).concepts == {"A": "Invented"}


def test_codes_keep_their_letter_case():
    assert read("code,display\nab,Lower\nAB,Upper\n").concepts == {"ab": "Lower", "AB": "Upper"}


def test_faulty_lines_are_named_and_nothing_is_read():
    found = messages("code,display\nA,One\n,No code\nA,Again\nB,\nC,Tab\there\n")
    assert found == [
        "Correct these lines and load the file again.",
        "Line 3: no code.",
        "Line 4: code A again (first on line 2).",
        "Line 5: no display text.",
        "Line 6: a control character in the display text.",
    ]


def test_long_values_are_refused():
    long_code = "C" * 101
    long_display = "D" * 501
    found = messages(f"code,display\n{long_code},x\nB,{long_display}\n")
    assert "Line 2: a code longer than 100 characters." in found
    assert "Line 3: display text longer than 500 characters." in found


def test_only_the_first_lines_are_listed():
    found = messages("code,display\n" + ",x\n" * 25)
    assert len(found) == 1 + loading.ERRORS_SHOWN + 1
    assert found[-1] == "And 5 more lines."


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", "The file is empty"),
        ("code,name\nA,x\n", "Missing: display"),
        ("code,display,code\nA,x,y\n", "names code more than once"),
        ("code,display\n\n", "no concepts below its first row"),
        (b"code,display\nA,\xff\n", "UTF-8"),
        ("code,display\nA,x\x00\n", "null character"),
        ('code,display\nA,"unclosed\n', "not readable as CSV"),
    ],
)
def test_unreadable_files_are_refused(text, expected):
    with pytest.raises(ValidationError) as caught:
        loading.read_concepts(csv_file(text))
    assert expected in " ".join(caught.value.messages)


def test_size_and_row_limits(monkeypatch):
    monkeypatch.setattr(loading, "MAX_BYTES", 20)
    assert "larger than" in messages("code,display\nA,Invented site\n")[0]
    monkeypatch.setattr(loading, "MAX_BYTES", 10 * 1024 * 1024)
    monkeypatch.setattr(loading, "MAX_ROWS", 2)
    assert "more than 2 concepts" in messages("code,display\nA,x\nB,y\nC,z\n")[0]


@pytest.mark.parametrize("char", ["\x85", "\u2028", "\u2029", "\x7f"])
def test_c1_controls_and_line_separators_are_refused(char):
    assert "Line 2: a control character in the display text." in messages(
        f"code,display\nA,Invented{char}text\n"
    )


def test_faulty_lines_are_named_before_the_row_limit(monkeypatch):
    monkeypatch.setattr(loading, "MAX_ROWS", 2)
    found = messages("code,display\n,z\nA,x\nB,y\n")
    assert "Line 2: no code." in found


def test_reading_stops_once_the_row_limit_is_passed(monkeypatch):
    monkeypatch.setattr(loading, "MAX_ROWS", 2)
    # The faulty line after the limit is never read, so only the limit is named.
    found = messages("code,display\nA,x\nB,y\nC,z\n,late\n")
    assert found == ["The file has more than 2 concepts. Split it into smaller files."]
