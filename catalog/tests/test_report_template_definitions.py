"""Stable identities and forward-only choice conditions over ordered definitions."""

from dataclasses import FrozenInstanceError, replace
from uuid import UUID, uuid4

import pytest
from django.core.exceptions import ValidationError

from catalog import report_templates as templates
from catalog.models import ReportTemplate
from catalog.report_templates import Condition, Item, Kind, Option, Section

from .test_report_template_services import edit, fields, latest, published_fields
from .test_report_template_services import template as template

pytestmark = pytest.mark.django_db


def test_all_kinds_and_nested_conditions_respect_hidden_sources(template):
    definition = latest(template)
    appearance, details = definition.sections
    shade, shapes = appearance.items
    width, note, made = details.items
    with pytest.raises(FrozenInstanceError):
        width.unit = "mm"
    assert isinstance(appearance.items, tuple) and isinstance(shapes.options, tuple)
    assert [item.kind for item in (shade, shapes, width, note, made)] == list(Kind)
    assert width.unit == "cm" and width.required
    assert not shapes.required
    assert shapes.condition == Condition(shade.key, shade.options[1].key)
    assert width.condition == Condition(shapes.key, shapes.options[0].key)
    keys = [
        appearance.key,
        details.key,
        shade.key,
        shapes.key,
        width.key,
        note.key,
        made.key,
        *(row.key for row in (*shade.options, *shapes.options)),
    ]
    assert len(set(keys)) == len(keys)
    assert all(UUID(key).version == 4 for key in keys)

    def visible(**answers):
        return templates.visible_items(definition, answers)

    blue, amber = (row.key for row in shade.options)
    star, circle = (row.key for row in shapes.options)
    assert visible() == (shade, note, made)
    for answer in (None, blue, "", [amber], star):
        assert visible(**{shade.key: answer, shapes.key: [star]}) == (shade, note, made)
    for value in ([], [circle], None, star):
        assert visible(**{shade.key: amber, shapes.key: value}) == (shade, shapes, note, made)
    assert visible(**{shade.key: amber, shapes.key: [circle, star]}) == (
        shade,
        shapes,
        width,
        note,
        made,
    )


def test_moves_labels_and_changed_kinds_keep_only_compatible_keys(keeper, template):
    original = latest(template)
    appearance, details = original.sections
    shade, shapes = appearance.items
    width, note, made = details.items
    blue, amber = shade.options
    renamed = replace(shade, question="Paper colour", options=(replace(amber, label="Gold"), blue))
    changed = edit(
        keeper,
        template,
        sections=[
            replace(appearance, name="Swatches", items=(renamed, shapes)),
            replace(details, items=(made, note, width)),
        ],
    )
    first, second = latest(changed).sections
    assert first.key == appearance.key and first.items == (renamed, shapes)
    assert second.key == details.key and second.items == (made, note, width)
    assert first.items[1].condition.option_key == amber.key
    edited = edit(
        keeper,
        changed,
        sections=[
            replace(first, items=(replace(renamed, kind=Kind.MULTIPLE), shapes)),
            replace(second, items=(made, replace(note, kind=Kind.DATE), width)),
        ],
    )
    new_first, new_second = latest(edited).sections
    new_shade, new_shapes = new_first.items
    assert new_shade.key != shade.key
    assert not {opt.key for opt in new_shade.options} & {amber.key, blue.key}
    assert new_shapes.key == shapes.key
    assert new_shapes.condition == Condition(new_shade.key, new_shade.options[0].key)
    assert new_second.items[1].key != note.key
    assert new_second.items[2] == width
    assert templates.frozen_template(template.revisions.get(sequence=1)) == original


def test_removed_rows_cannot_be_revived_or_reused_by_another_owner(keeper, template, surgical):
    original = latest(template)
    appearance, details = original.sections
    shade, shapes = appearance.items
    width, note, made = details.items
    other = templates.create_template(
        actor=keeper, **fields(surgical, code="OTHER", name="Other paper")
    )
    outsider = latest(other).sections[0]
    for sections in (
        [outsider],
        [replace(appearance, key=outsider.key)],
        [replace(appearance, items=[outsider.items[0]])],
        [replace(appearance, items=[replace(shade, options=shapes.options)])],
        [replace(appearance, items=[replace(shade, options=outsider.items[0].options)])],
        [replace(appearance, items=[replace(shade, key=details.key)])],
        [replace(appearance, items=[replace(shade, key=str(uuid4()))])],
        [replace(appearance, items=[shade, shade])],
        [
            replace(
                appearance,
                items=[
                    shade,
                    replace(
                        shapes, condition=Condition(shade.key, outsider.items[0].options[0].key)
                    ),
                ],
            )
        ],
        [
            replace(
                appearance,
                items=[
                    shade,
                    replace(shapes, condition=Condition(shade.key, shapes.options[0].key)),
                ],
            )
        ],
        [
            appearance,
            replace(
                details,
                items=[replace(width, condition=Condition(width.key, shade.options[0].key))],
            ),
        ],
        [details, appearance],
        [replace(appearance, items=[shapes, shade])],
        [replace(appearance, items=[replace(shade, options=shade.options[:1]), shapes])],
        [replace(appearance, items=[replace(shade, kind="text", options=()), shapes])],
    ):
        with pytest.raises(ValidationError):
            edit(keeper, template, sections=sections)
    assert template.revisions.count() == 1

    # Removing the entire branch is valid. A later addition needs a new identity.
    shorter = edit(keeper, template, sections=[replace(details, items=[note, made])])
    assert templates.visible_items(latest(shorter), {shade.key: shade.options[1].key}) == (
        note,
        made,
    )
    with pytest.raises(ValidationError):
        edit(keeper, shorter, sections=original.sections)
    with pytest.raises(ValidationError):
        edit(keeper, shorter, sections=[replace(details, items=[shade, note])])
    longer = edit(
        keeper,
        shorter,
        sections=[
            replace(details, items=[note, made]),
            Section("Other", [Item("New", "date", False)]),
        ],
    )
    reordered = latest(longer).sections[::-1]
    moved = edit(keeper, longer, sections=reordered)
    assert latest(moved).sections == reordered
    assert templates.frozen_template(template.revisions.get(sequence=1)) == original


def test_preview_and_create_share_boundary_validation(keeper, surgical):
    item = Item("Colour", "single", True, options=(Option("Blue"),))
    section = Section("Paper", [item])
    invalid = [
        {"name": None},
        {"name": " "},
        {"name": "X" * 121},
        {"protocol_name": 1},
        {"edition": "\x00"},
        {"protocol_name": "X" * 121},
        {"edition": "e" * 81},
        {"code": "spaces here"},
        {"code": "A" * 21},
        {"code": 1},
        {"is_active": False},
        {"unsupported": "extra"},
        {"sections": None},
        {"sections": []},
        {"sections": [None]},
        {"sections": [{}]},
        {"sections": [replace(section, items=[])]},
        {"sections": [replace(section, items=[{}])]},
        {"sections": [replace(section, name="\ud800")]},
        {"sections": [replace(section, key=str(uuid4()))]},
        {"sections": [replace(section, key=[])]},
        {"sections": [replace(section, key=item.key)]},
        {"sections": [section, section]},
        {"sections": [replace(section, name=" ")]},
        {"sections": [replace(section, name="X" * 121)]},
    ]
    invalid.extend(
        {"sections": [replace(section, items=[replace(item, **values)])]}
        for values in (
            {"question": ""},
            {"question": "X" * 501},
            {"question": "\x00"},
            {"question": "\ud800"},
            {"kind": "other"},
            {"kind": None},
            {"kind": []},
            {"required": 1},
            {"required": None},
            {"required": "on"},
            {"unit": None},
            {"unit": "cm"},
            {"kind": "text"},
            {"kind": "date", "options": [], "unit": "cm"},
            {"kind": "number", "unit": "   ", "options": []},
            {"kind": "number", "unit": "a\nb", "options": []},
            {"kind": "number", "unit": "a\u2028b", "options": []},
            {"kind": "number", "unit": "c" * 61, "options": []},
            {"kind": "number", "unit": "cm"},
            {"options": None},
            {"options": []},
            {"options": ["Blue"]},
            {"options": [Option("Green"), Option(" GREEN ")]},
            {"options": [Option("X" * 121)]},
            {"options": [Option(None)]},
            {"options": [Option("\ud800")]},
            {"options": [Option(" ")]},
            {"options": [Option("A", item.key)]},
            {"options": [Option("A", "new-1")]},
            {"key": None},
            {"key": {}},
            {"key": "abcd"},
            {"key": str(uuid4())},
            {"condition": True},
            {"condition": {}},
            {"condition": Condition([], "X")},
            {"condition": Condition(item.key, item.options[0].key)},
        )
    )
    for values in invalid:
        for publish in (templates.preview_template, templates.create_template):
            with pytest.raises(ValidationError):
                publish(actor=keeper, **fields(surgical, **values))
    assert not ReportTemplate.objects.exists()


def test_total_limits_and_a_fully_populated_version(keeper, surgical):
    sections = []
    for n in range(30):
        items = [
            Item(
                "紙" * 500,
                "single",
                False,
                options=tuple(Option("紙" * 119 + str(k)) for k in range(4)),
            )
            for _ in range(7 if n < 20 else 6)
        ]
        sections.append(Section("紙" * 120, items))
    proposed = fields(
        surgical, sections=sections, name="紙" * 120, protocol_name="紙" * 120, edition="紙" * 80
    )
    template = templates.create_template(actor=keeper, **proposed)
    definition = latest(template)
    assert len(definition.sections) == 30
    assert sum(len(section.items) for section in definition.sections) == 200
    assert (
        sum(len(item.options) for section in definition.sections for item in section.items) == 800
    )
    initial, *rest = definition.sections
    first, *others = initial.items
    for oversized in (
        [*rest, initial, Section("More", [Item("Extra", "text", True)])],
        [*rest, replace(initial, items=[*initial.items, Item("Extra", "date", False)])],
        [
            *rest,
            replace(
                initial, items=[*others, replace(first, options=[*first.options, Option("Extra")])]
            ),
        ],
    ):
        with pytest.raises(ValidationError):
            edit(keeper, template, sections=oversized)
    assert published_fields(latest(template)) == published_fields(definition)


def test_option_uniqueness_uses_unicode_casefold_even_in_other_database_locales(keeper, surgical):
    def wording(first, second):
        item = Item("Letters", "single", False, options=(Option(first), Option(second)))
        return fields(surgical, sections=[Section("Print", [item])])

    for publish in (templates.preview_template, templates.create_template):
        with pytest.raises(ValidationError) as error:
            publish(actor=keeper, **wording("Größe", "GRÖSSE"))
        assert list(error.value.message_dict) == ["sections.0.items.0.options.1.label"]
    # Some database locales lower the dotted capital to a plain i. Python keeps its dot.
    created = templates.create_template(actor=keeper, **wording("İ", "i"))
    assert [o.label for o in latest(created).sections[0].items[0].options] == ["İ", "i"]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Café", "Cafe\u0301"),
        ("Cafe\u0301", "Café"),
        ("CAFÉ", "Cafe\u0301"),
        ("Sky blue", "Sky  blue"),
        ("Sky \t\n\r\fblue", "SKY BLUE"),
    ],
)
def test_equivalent_labels_rejected_in_preview_and_publication(keeper, surgical, first, second):
    item = Item("Word", Kind.SINGLE, False, options=(Option(first), Option(second)))
    proposed = fields(surgical, sections=[Section("Print", [item])])
    for publish in (templates.preview_template, templates.create_template):
        with pytest.raises(ValidationError) as error:
            publish(actor=keeper, **proposed)
        assert list(error.value.message_dict) == ["sections.0.items.0.options.1.label"]
    assert not ReportTemplate.objects.exists()


@pytest.mark.parametrize(
    ("wording", "other", "equivalent"),
    [("Cafe\u0301", "Cafe", "Café"), ("Sky  \tblue", "Sky\u00a0blue", "Sky blue")],
)
def test_rejected_option_edit_keeps_exact_wording_and_earlier_revision(
    keeper, surgical, wording, other, equivalent
):
    item = Item("Word", Kind.MULTIPLE, False, options=(Option(wording), Option(other)))
    proposed = fields(surgical, sections=[Section("Print", [item])])
    preview = templates.preview_template(actor=keeper, **proposed)
    assert [option.label for option in preview.sections[0].items[0].options] == [wording, other]

    template = templates.create_template(actor=keeper, **proposed)
    previous = templates.current_template(template)
    (section,) = templates.frozen_template(previous).sections
    (item,) = section.items
    first, second = item.options
    assert [first.label, second.label] == [wording, other]
    changed = replace(item, options=(first, replace(second, label=equivalent)))
    with pytest.raises(ValidationError) as error:
        edit(keeper, template, sections=[replace(section, items=[changed])])
    assert list(error.value.message_dict) == ["sections.0.items.0.options.1.label"]

    template.refresh_from_db()
    surviving = template.revisions.get()
    assert template.revision == surviving.sequence == previous.sequence == 1
    assert (surviving.pk, surviving.data_sha256, surviving.data) == (
        previous.pk,
        previous.data_sha256,
        previous.data,
    )
