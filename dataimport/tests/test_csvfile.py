"""CSV files as the import reads and writes them. Synthetic data only."""

import pytest
from django.core.exceptions import ValidationError

from core.spreadsheets import original_text, spreadsheet_text
from dataimport import csvfile

COLUMNS = ("code", "name")


def read(text):
    return csvfile.read(text, columns=COLUMNS, keys=("code",))


@pytest.mark.parametrize(
    "value",
    [
        "=1+1",
        "+1 555",
        "-3",
        "@name",
        " =1",
        "\t=1",
        "Text one",
        "Text Text x",
        "Text",
        "plain",
        "",
    ],
)
def test_a_marked_cell_is_read_back_as_it_was(value):
    assert original_text(spreadsheet_text(value)) == value


def test_a_cell_the_export_did_not_mark_is_left_alone():
    assert original_text("Text of the note") == "Text of the note"


@pytest.mark.parametrize("delimiter", [",", ";", "\t"])
def test_the_delimiter_is_read_from_the_first_row(delimiter):
    assert read(f"code{delimiter}name\r\nA{delimiter}One\r\n") == [
        (2, {"code": "A", "name": "One"})
    ]


def test_lines_are_counted_as_an_editor_shows_them():
    rows = read('Code, NAME \n"A","One\nmore"\n\n,\nB,Two\n')
    assert rows == [
        (2, {"code": "A", "name": "One\nmore"}),
        (6, {"code": "B", "name": "Two"}),
    ]


def test_a_row_with_another_number_of_cells_is_marked():
    assert read("code,name\nA\nB,Two,3\n") == [(2, None), (3, None)]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "empty"),
        ("code,name\n", "no rows"),
        ("code,colour\nA,b\n", "Unknown columns: colour"),
        ("code,name,name\nA,b,c\n", "more than once: name"),
        ("name\nOne\n", "must name the column code"),
        ('code,name\nA,"open\n', "not readable as CSV"),
        ("code,name\nA,\x00\n", "null character"),
    ],
)
def test_a_file_that_cannot_be_read_is_refused_whole(text, message):
    with pytest.raises(ValidationError, match=message):
        read(text)


def test_the_number_of_rows_is_limited(monkeypatch):
    monkeypatch.setattr(csvfile, "MAX_ROWS", 2)
    assert len(read("code\nA\n\nB\n")) == 2
    with pytest.raises(ValidationError, match="more than 2 rows"):
        read("code\nA\nB\nC\n")


@pytest.mark.parametrize("values", [["a"], ["a", "b"], ["a;b", 'c "d"'], []])
def test_several_values_share_a_cell(values):
    assert csvfile.split_values(csvfile.join_values(values)) == values


def test_a_written_file_opens_in_a_spreadsheet_and_is_read_back():
    body = csvfile.write(COLUMNS, [{"code": "A", "name": "=HYPERLINK(1)"}, {"code": "É"}])
    assert body.startswith(b"\xef\xbb\xbf")
    text = body.decode("utf-8-sig")
    assert '"Text =HYPERLINK(1)"' in text
    assert [cells for _, cells in read(text)] == [
        {"code": "A", "name": "=HYPERLINK(1)"},
        {"code": "É", "name": ""},
    ]
