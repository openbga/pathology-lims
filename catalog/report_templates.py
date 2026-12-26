"""Ordered report templates authored and reviewed by the laboratory.

Staff reads run in the caller's authorized reading. Writes hold the acting account, case types
by ID, procedures by ID and finally the template. Callers choosing a version follow the same
order before holding a case and part. Reading an already pinned version needs no live catalog.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import F, Func, Q

from accounts.models import User
from core.audit import record_event, snapshot
from jobs.locks import share_lock

from . import services
from .models import CaseKind, CaseType, Procedure, ReportTemplate, ReportTemplateRevision
from .permissions import require_catalog_keeper
from .revisions import checksum

CHANGED = "This report template changed. Your changes were not saved."
FORMAT = "pl.report-template/1"
MAX_SECTIONS = 30
MAX_ITEMS = 200
MAX_OPTIONS = 800
MAX_REFERENCES = 200
NOT_CLINICAL = "Choose other case types: a clinical case has no diagnosis for a template to report."
NAME_MAX = 120
PROTOCOL_MAX = 120
EDITION_MAX = 80
QUESTION_MAX = 500
UNIT_MAX = 60
OPTION_MAX = 120


class Kind(models.TextChoices):
    SINGLE = "single", "Single choice"
    MULTIPLE = "multiple", "Multiple choices"
    NUMBER = "number", "Number with unit"
    TEXT = "text", "Text"
    DATE = "date", "Date"


def new_key():
    """A temporary handle shared by editor rows and their conditions, never persisted."""
    return f"new-{uuid4().hex}"


@dataclass(frozen=True)
class Option:
    label: str
    key: str = field(default_factory=new_key)


@dataclass(frozen=True)
class Condition:
    item_key: str
    option_key: str


@dataclass(frozen=True)
class Item:
    question: str
    kind: Kind
    required: bool
    unit: str = ""
    options: tuple[Option, ...] = ()
    condition: Condition | None = None
    key: str = field(default_factory=new_key)


@dataclass(frozen=True)
class Section:
    name: str
    items: tuple[Item, ...]
    key: str = field(default_factory=new_key)


@dataclass(frozen=True)
class Reference:
    id: int
    revision: int
    code: str
    name: str


@dataclass(frozen=True)
class Definition:
    code: str
    name: str
    is_active: bool
    protocol_name: str
    edition: str
    case_types: tuple[Reference, ...]
    procedures: tuple[Reference, ...]
    sections: tuple[Section, ...]


def _frozen_item(row):
    return Item(
        key=row["key"],
        question=row["question"],
        kind=Kind(row["kind"]),
        required=row["required"],
        unit=row["unit"],
        options=tuple(Option(**option) for option in row["options"]),
        condition=Condition(**row["condition"]) if row["condition"] is not None else None,
    )


def frozen_template(revision):
    """Read the protected document, including the exact wording of its scope."""
    data = revision.data
    if data.get("format") != FORMAT:
        raise ValidationError("This report template version has an unknown format.")
    return Definition(
        code=data["code"],
        name=data["name"],
        is_active=data["is_active"],
        protocol_name=data["protocol_name"],
        edition=data["edition"],
        case_types=tuple(Reference(**row) for row in data["case_types"]),
        procedures=tuple(Reference(**row) for row in data["procedures"]),
        sections=tuple(
            Section(row["name"], tuple(map(_frozen_item, row["items"])), row["key"])
            for row in data["sections"]
        ),
    )


def visible_items(definition, answers):
    """A hidden source cannot trigger a later branch, even if it has an earlier answer."""
    visible = []
    choices = {}
    for section in definition.sections:
        for item in section.items:
            rule = item.condition
            if rule and rule.option_key not in choices.get(rule.item_key, ()):
                continue
            visible.append(item)
            value = answers.get(item.key)
            if item.kind == Kind.SINGLE and isinstance(value, str):
                choices[item.key] = (value,)
            if item.kind == Kind.MULTIPLE and isinstance(value, (tuple, list, set, frozenset)):
                choices[item.key] = value
    return tuple(visible)


def _label(path, value, limit, *, required=True):
    text = services._text(path, value).strip()
    if required and not text:
        raise ValidationError({path: "Enter a value."})
    if len(text) > limit:
        raise ValidationError({path: f"Use at most {limit} characters."})
    return text


def _rows(path, rows, model, remaining):
    if not isinstance(rows, (tuple, list)) or len(rows) > remaining:
        raise ValidationError({path: "Check the number of entries in this list."})
    if not all(isinstance(row, model) for row in rows):
        raise ValidationError({path: "Check the entries in this list."})
    return rows


def _condition(path, rule, earlier):
    if rule is None:
        return None
    if (
        not isinstance(rule, Condition)
        or not isinstance(rule.item_key, str)
        or not isinstance(rule.option_key, str)
        or (rule.item_key, rule.option_key) not in earlier
    ):
        raise ValidationError({path: "Choose an option from an earlier choice question."})
    return earlier[rule.item_key, rule.option_key]


def _sections(rows, base):
    """Only saved keys on the reviewed version can survive. Always mint new durable keys
    for additions, changed kinds and their options. Rebind conditions in one forward pass.
    """
    old_sections = {section.key for section in base}
    old_items = {item.key: item for section in base for item in section.items}
    seen = set()

    def identity(path, key, allowed, *, renew=False):
        if not isinstance(key, str) or key in seen:
            raise ValidationError({path: "Use each entry only once."})
        seen.add(key)
        if re.fullmatch(r"new-[0-9a-f]{32}", key):
            return str(uuid4())
        if key not in allowed:
            raise ValidationError({path: "This entry changed. Reload and review the template."})
        return str(uuid4()) if renew else key

    sections = []
    earlier = {}
    left_items, left_options = MAX_ITEMS, MAX_OPTIONS
    for n, section in enumerate(_rows("sections", rows, Section, MAX_SECTIONS)):
        path = f"sections.{n}"
        section_key = identity(f"{path}.key", section.key, old_sections)
        name = _label(f"{path}.name", section.name, NAME_MAX)
        items = []
        for j, item in enumerate(_rows(f"{path}.items", section.items, Item, left_items)):
            p = f"{path}.items.{j}"
            question = _label(f"{p}.question", item.question, QUESTION_MAX)
            if not isinstance(item.kind, str) or item.kind not in Kind.values:
                raise ValidationError({f"{p}.kind": "Choose an answer type."})
            kind = Kind(item.kind)
            required = services._flag(item.required, f"{p}.required")
            rule = _condition(f"{p}.condition", item.condition, earlier)
            unit = _label(f"{p}.unit", item.unit, UNIT_MAX, required=kind == Kind.NUMBER)
            if len(unit.splitlines()) > 1 or (unit and kind != Kind.NUMBER):
                raise ValidationError({f"{p}.unit": "Use a single-line unit only for a number."})

            if not isinstance(item.key, str):
                raise ValidationError({f"{p}.key": "Check the question."})
            old = old_items.get(item.key)
            renew = old is not None and old.kind != kind
            item_key = identity(f"{p}.key", item.key, old_items, renew=renew)
            old_options = {option.key for option in old.options} if old else set()
            options = []
            labels = set()
            for k, option in enumerate(_rows(f"{p}.options", item.options, Option, left_options)):
                prefix = f"{p}.options.{k}"
                key = identity(f"{prefix}.key", option.key, old_options, renew=renew)
                label = _label(f"{prefix}.label", option.label, OPTION_MAX)
                visible_label = re.sub(r"[ \t\n\r\f]+", " ", label)
                label_key = unicodedata.normalize("NFC", visible_label).casefold()
                if label_key in labels:
                    raise ValidationError({f"{prefix}.label": "Use each option label only once."})
                labels.add(label_key)
                options.append(Option(label, key))
                earlier[item.key, option.key] = Condition(item_key, key)
            if bool(options) != (kind in (Kind.SINGLE, Kind.MULTIPLE)):
                raise ValidationError({f"{p}.options": "Only choice questions need options."})
            left_options -= len(options)
            items.append(Item(question, kind, required, unit, tuple(options), rule, item_key))
        if not items:
            raise ValidationError({f"{path}.items": "Add a question to this section."})
        left_items -= len(items)
        sections.append(Section(name, tuple(items), section_key))
    if not sections:
        raise ValidationError({"sections": "Add a section."})
    return tuple(sections)


def _references(field_name, model, reviewed, *, lock):
    if not all(
        services._revision_id(pk) and services._revision_id(revision)
        for pk, revision in reviewed.items()
    ):
        raise ValidationError({field_name: "Choose entries from the list."})
    if lock:
        share_lock(model, reviewed)
    references = tuple(
        Reference(row.pk, row.revision, row.code, row.name)
        for row in model.objects.filter(pk__in=reviewed, is_active=True).order_by("pk")
    )
    if {row.id: row.revision for row in references} != reviewed:
        raise ValidationError(
            {field_name: "The list changed. Review the current active entries and choose again."}
        )
    return references


def _scope(fields, *, lock):
    case_types = fields.get("case_types")
    procedures = fields.get("procedures", {})
    if not isinstance(case_types, dict) or not case_types:
        raise ValidationError({"case_types": "Choose at least one case type."})
    if not isinstance(procedures, dict):
        raise ValidationError({"procedures": "Choose procedures from the list."})
    if len(case_types) + len(procedures) > MAX_REFERENCES:
        raise ValidationError(
            {"case_types": f"Choose at most {MAX_REFERENCES} case types and procedures in total."}
        )
    scope = (
        _references("case_types", CaseType, case_types, lock=lock),
        _references("procedures", Procedure, procedures, lock=lock),
    )
    if CaseType.objects.filter(pk__in=case_types, kind=CaseKind.CLINICAL).exists():
        raise ValidationError({"case_types": NOT_CLINICAL})
    return scope


def _base(template_id, expected_revision, *, lock):
    if services._revision_id(template_id) and services._revision_id(expected_revision):
        templates = ReportTemplate.objects
        if lock:
            templates = templates.select_for_update()
        template = templates.filter(pk=template_id).first()
        if template and template.revision == expected_revision:
            revisions = (
                template.revisions.select_related("audit_event") if lock else template.revisions
            )
            return template, revisions.get(sequence=template.revision)
    raise ValidationError(CHANGED, code="changed")


def _proposal(fields, *, edit, lock):
    if fields.keys() - {
        "code",
        "name",
        "protocol_name",
        "edition",
        "case_types",
        "procedures",
        "sections",
    }:
        raise ValidationError("Check the report template fields.")
    code = services.normalise_code(services._text("code", fields.get("code")))
    case_types, procedures = _scope(fields, lock=lock)
    if edit is None:
        template, previous = ReportTemplate(code=code), None
        base = ()
    else:
        template, previous = _base(*edit, lock=lock)
        if code != template.code:
            raise ValidationError({"code": services.CODE_FIXED})
        base = frozen_template(previous).sections
    template.name = _label("name", fields.get("name"), NAME_MAX)
    template.is_active = True
    template.full_clean()
    definition = Definition(
        code=code,
        name=template.name,
        is_active=True,
        protocol_name=_label(
            "protocol_name", fields.get("protocol_name", ""), PROTOCOL_MAX, required=False
        ),
        edition=_label("edition", fields.get("edition", ""), EDITION_MAX, required=False),
        case_types=case_types,
        procedures=procedures,
        sections=_sections(fields.get("sections"), base),
    )
    return template, previous, definition


def preview_template(*, actor, template_id=None, expected_revision=None, **fields):
    """Validate the proposed version in the caller's reading without publishing it."""
    require_catalog_keeper(actor)
    current = User.objects.filter(pk=actor.pk).first()
    if current is None:
        raise PermissionDenied
    require_catalog_keeper(current)
    edit = None
    if template_id is not None or expected_revision is not None:
        edit = (template_id, expected_revision)
    return _proposal(fields, edit=edit, lock=False)[2]


def _publish(actor, reason, template, previous, definition):
    if previous is None:
        services._save_unique(template)
    data = {"format": FORMAT, "template_id": template.pk, **asdict(definition)}
    digest = checksum(data)
    if previous is not None:
        if previous.data_sha256 == digest:
            raise ValidationError(services.NO_CHANGE)
        template.revision += 1
        services._save_unique(template)
    event = record_event(
        actor=actor,
        action="reporttemplate.updated" if previous else "reporttemplate.created",
        obj=template,
        reason=reason,
        before=previous.audit_event.after if previous else None,
        after={**snapshot(template), "data_sha256": digest},
    )
    ReportTemplateRevision.objects.create(
        template=template,
        sequence=template.revision,
        code=template.code,
        name=template.name,
        is_active=template.is_active,
        data=data,
        data_sha256=digest,
        created_at=event.occurred_at,
        created_by=actor,
        reason=reason,
        audit_event=event,
    )
    return template


@transaction.atomic
def create_template(*, actor, reason="", **fields):
    """Publish the first active version of a complete laboratory definition."""
    actor = services._held_keeper(actor)
    reason = services._optional_reason(reason)
    return _publish(actor, reason, *_proposal(fields, edit=None, lock=True))


@transaction.atomic
def update_template(*, actor, template_id, expected_revision, reason, **fields):
    """Edit an active template or restore a retired one after reviewing all references."""
    actor = services._held_keeper(actor)
    reason = services._reason(reason)
    edit = (template_id, expected_revision)
    return _publish(actor, reason, *_proposal(fields, edit=edit, lock=True))


@transaction.atomic
def retire_template(*, actor, template_id, expected_revision, reason):
    """Retirement changes only availability. It can preserve an out-of-date scope."""
    actor = services._held_keeper(actor)
    reason = services._reason(reason)
    template, previous = _base(template_id, expected_revision, lock=True)
    if not template.is_active:
        raise ValidationError(services.NO_CHANGE)
    template.is_active = False
    definition = replace(frozen_template(previous), is_active=False)
    return _publish(actor, reason, template, previous, definition)


def _current_scope(path):
    return Func(path, function="catalog_template_scope_current", output_field=models.BooleanField())


def template_summaries():
    """Current status per template without transferring the question lists to the caller."""
    return ReportTemplate.objects.filter(revisions__sequence=F("revision")).annotate(
        scope_current=_current_scope("revisions__data")
    )


def current_template(template_or_id):
    """The latest published version, even after retirement."""
    return (
        ReportTemplateRevision.objects.filter(
            template_id=getattr(template_or_id, "pk", template_or_id)
        )
        .select_related("created_by")
        .order_by("-sequence")
        .first()
    )


def template_history(template_or_id):
    """Paginate history before retrieving any particular definition."""
    return (
        ReportTemplateRevision.objects.filter(
            template_id=getattr(template_or_id, "pk", template_or_id)
        )
        .select_related("created_by")
        .defer("data")
        .order_by("-sequence")
    )


def offered_template_revisions(case_type_id, procedure_id=None):
    """An unrestricted procedure list includes parts with no procedure recorded."""
    if not services._revision_id(case_type_id) or (
        procedure_id is not None and not services._revision_id(procedure_id)
    ):
        return ReportTemplateRevision.objects.none()
    procedures = Q(data__procedures=[])
    if procedure_id is not None:
        procedures |= Q(data__procedures__contains=[{"id": procedure_id}])
    return ReportTemplateRevision.objects.filter(
        _current_scope("data"),
        procedures,
        data__case_types__contains=[{"id": case_type_id}],
        is_active=True,
        template__is_active=True,
        sequence=F("template__revision"),
    ).order_by("name", "pk")


def hold_template_revision(revision_id, *, case_type_id, procedure_id=None):
    """After account authorization, lock scope and parent before the case and part.

    The caller must recheck the part's case type and procedure under its own locks.
    Read an earlier pinned version through frozen_template instead.
    """
    services._writable()
    if not services._revision_id(revision_id):
        services._changed_selection()
    row = ReportTemplateRevision.objects.filter(pk=revision_id).first()
    if row is None or checksum(row.data) != row.data_sha256:
        services._changed_selection()
    definition = frozen_template(row)
    share_lock(CaseType, [ref.id for ref in definition.case_types])
    share_lock(Procedure, [ref.id for ref in definition.procedures])
    share_lock(ReportTemplate, [row.template_id])
    if not offered_template_revisions(case_type_id, procedure_id).filter(pk=row.pk).exists():
        services._changed_selection()
    return row
