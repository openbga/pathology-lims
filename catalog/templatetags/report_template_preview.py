"""Resolve a preview's condition labels from the same definition as its questions."""

from django import template

from catalog.report_templates import Kind

register = template.Library()


@register.simple_tag
def template_preview(definition):
    choices = {}
    sections = []
    toc = []
    for section_number, section in enumerate(definition.sections, 1):
        anchor = f"report-template-section-{section_number}"
        title = f"{section_number}. {section.name}"
        toc.append((anchor, title))
        items = []
        for question_number, item in enumerate(section.items, 1):
            condition = item.condition
            trigger = choices[(condition.item_key, condition.option_key)] if condition else None
            items.append((item, Kind(item.kind).label, trigger))
            for option in item.options:
                choices[item.key, option.key] = {
                    "section": section_number,
                    "position": question_number,
                    "question": item.question,
                    "option": option.label,
                    "multiple": item.kind == Kind.MULTIPLE,
                }
        sections.append((anchor, title, items))
    return {"sections": sections, "toc": toc if len(toc) >= 4 else ()}
