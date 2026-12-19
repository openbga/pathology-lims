"""One complete definition per POST, with a signed roster of rows and reviewed choices.

The roster, not a client-supplied form count, determines which fields to read. Only explicit
row actions can change it. A redraw carries the original version forward even after a refusal.
"""

from dataclasses import asdict
from types import SimpleNamespace

from django import forms
from django.core import signing
from django.core.exceptions import NON_FIELD_ERRORS
from django.forms.utils import ErrorDict

from core.forms import REASON_HELP, StyledForm
from core.ids import whole_number

from . import report_template_files as template_files
from . import report_templates as templates
from .forms import CodeField
from .models import CODE_HELP, CODE_MAX
from .report_template_scope import SOURCES, Picker

REVIEW = "catalog.report-template.editor"
RETIRE = "catalog.report-template.retire"
CHOICES = (templates.Kind.SINGLE, templates.Kind.MULTIPLE)
ORDER_LIMIT = 999999999


def _reason():
    return forms.CharField(
        label="Reason for change",
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=f"{REASON_HELP} Leave out patient details.",
    )


def _single_values(post):
    if any(len(values) != 1 for _, values in post.lists()):
        raise signing.BadSignature
    values = post.dict()
    values.pop("csrfmiddlewaretoken", None)
    return values


def _read(post, salt, actor, pk):
    state = signing.loads(post.get("review", ""), salt=salt)
    if state["binding"][:2] != [actor.pk, pk]:
        raise signing.BadSignature
    return state


class RetireForm(StyledForm, forms.Form):
    review = forms.CharField(widget=forms.HiddenInput)
    reason = _reason()

    def __init__(self, post, *, actor, record):
        if post is None:
            state = {"binding": [actor.pk, record.pk, record.revision], "name": record.name}
            super().__init__(initial={"review": signing.dumps(state, salt=RETIRE)})
        else:
            values = _single_values(post)
            state = _read(values, RETIRE, actor, record.pk)
            if values.keys() - self.base_fields.keys():
                raise signing.BadSignature
            super().__init__(values)
        self.reviewed_name = state["name"]
        self.version = state["binding"][2]
        self.stale = self.version != record.revision
        if self.stale:
            self.add_error(None, templates.CHANGED)


def _lines(value):
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _text(label, limit, *, required=True, multiline=False):
    return forms.CharField(
        label=label,
        max_length=limit,
        required=required,
        widget=forms.Textarea(attrs={"rows": 2}) if multiline else forms.TextInput(),
    )


class TemplateForm(StyledForm, forms.Form):
    review = forms.CharField(widget=forms.HiddenInput)
    name = _text("Template name", templates.NAME_MAX)
    code = CodeField(label="Code", max_length=CODE_MAX, help_text=CODE_HELP)
    protocol_name = _text("Protocol name", templates.PROTOCOL_MAX, required=False)
    edition = _text("Edition", templates.EDITION_MAX, required=False)
    reason = _reason()

    def __init__(self, post, *, actor, record, definition=None):
        self.focus = None
        self.problems = []
        self.paths = {}
        self.sections = []
        self.record = record
        self.action = ""
        pk = record.pk if record else None
        if post is None:
            self.values = {}
            self._start(actor, definition)
            self.focus = None
        else:
            self.values = _single_values(post)
            self.state = _read(self.values, REVIEW, actor, pk)
            self.action = self.values.pop("command", "refresh")
            self._check_roster()
            self._read_condition()

        self.pages = self.state["pages"]
        self.version = self.state["binding"][2]
        self.stale = bool(record and record.revision != self.version)
        self.restoring = not self.state["active"]
        self.save_action = "restore" if self.restoring else "save"
        self.publishing = self.action == self.save_action
        self.previewing = self.action == "preview"
        if self.stale:
            self.error(None, templates.CHANGED)
        elif post is not None and not (self.publishing or self.previewing):
            self._redraw()
        self.pickers = [Picker(name, self) for name in SOURCES]
        for picker in self.pickers:
            if post is not None:
                picker.change(self)
            picker.check(self)
        self._order()
        super().__init__(self.values if post is not None else None, initial=self.values)
        if record:
            del self.fields["code"]
        else:
            del self.fields["reason"]
        for picker in self.pickers:
            self.fields.update(picker.fields())
            picker.choice = self[picker.name]
            picker.search = self[picker.search_name]
        self._draw_rows()
        self._preserve_lines()
        if record:
            self.fields["reason"] = self.fields.pop("reason")
            self.fields["reason"].required = not self.previewing
        self.values["review"] = signing.dumps(self.state, salt=REVIEW, compress=True)
        if not (self.publishing or self.previewing):
            # Adding, ordering and searching work even with unfinished required fields.
            self._errors = ErrorDict(renderer=self.renderer)
            self.cleaned_data = {}
        elif record and self.previewing:
            self.full_clean()
            self.fields["reason"].required = True
        for name, message in self.problems:
            self.add_error(name, message)

    def error(self, name, message):
        self.problems.append((name, message))

    def _start(self, actor, definition):
        record = self.record
        self.state = {
            "binding": [actor.pk, record.pk, record.revision] if record else [actor.pk, None, None],
            "active": not record or record.is_active,
            "sections": [],
            "rules": {},
            "picker": "",
            "allowed": {},
            "pages": {},
        }
        for name in SOURCES:
            self.state[name] = [asdict(ref) for ref in getattr(definition, name, ())]
        if definition:
            for field in ("name", "protocol_name", "edition"):
                self.values[field] = getattr(definition, field)
            for section in definition.sections:
                self._section(section)
        else:
            self._section()

    def _preserve_lines(self):
        """Text inputs strip newlines. Native and enhanced POSTs also differ on LF vs CRLF."""
        if not self.is_bound:
            self.state["multiline"] = {
                name: text for name, text in self.values.items() if "\n" in text or "\r" in text
            }
        originals = self.state["multiline"]
        for name, text in list(originals.items()):
            if name not in self.fields:
                del originals[name]
                continue
            field = self.fields[name]
            if isinstance(field.widget, forms.TextInput):
                field.widget = forms.Textarea(attrs={**field.widget.attrs, "rows": 2})
            # Retain exact wording from the reviewed version on an unrelated change.
            if _lines(self.values[name]) == _lines(text):
                self.values[name] = text

    def _row(self, siblings, key):
        # Existing rows on GET are already in order. A new row on POST follows any typed gaps.
        position = len(siblings) * 10
        if self.action:
            position = max(
                (whole_number(self.values[f"order_{row['key']}"], 9) or 0 for row in siblings),
                default=0,
            )
        self.values[f"order_{key}"] = str(min(position + 10, ORDER_LIMIT))
        row = {"key": key}
        siblings.append(row)
        return row

    def _section(self, source=None):
        key = source.key if source else templates.new_key()
        row = self._row(self.state["sections"], key)
        row["items"] = []
        self.values[f"section_{key}"] = source.name if source else ""
        for item in source.items if source else [None]:
            self._question(row, item)
        self.focus = f"section_{key}"

    def _question(self, section, source=None):
        key = source.key if source else templates.new_key()
        row = self._row(section["items"], key)
        row["options"] = []
        self.values[f"question_{key}"] = source.question if source else ""
        self.values[f"kind_{key}"] = source.kind if source else ""
        self.values[f"unit_{key}"] = source.unit if source else ""
        self.values[f"answer_{key}"] = "required" if source and source.required else "optional"
        if source:
            for option in source.options:
                self._option(row, option)
            if source.condition:
                self.state["rules"][key] = [source.condition.option_key, ""]
        self.focus = f"question_{key}"

    def _option(self, question, source=None):
        key = source.key if source else templates.new_key()
        self._row(question["options"], key)
        self.values[f"option_{key}"] = source.label if source else ""
        self.focus = f"option_{key}"

    def _check_roster(self):
        """Reject a partial POST, even if the omitted fields were optional on the saved version."""
        expected = {
            "name",
            "protocol_name",
            "edition",
            "review",
            "reason" if self.record else "code",
        }
        for section in self.state["sections"]:
            key = section["key"]
            expected.update((f"section_{key}", f"order_{key}"))
            for item in section["items"]:
                key = item["key"]
                expected.update(
                    f"{name}_{key}" for name in ("question", "kind", "unit", "answer", "order")
                )
                for option in item["options"]:
                    key = option["key"]
                    expected.update((f"option_{key}", f"order_{key}"))
        if self.state["picker"]:
            expected.add("condition")
        optional = {*SOURCES, *(f"search_{name}" for name in SOURCES)}
        if self.values.keys() - optional != expected:
            raise signing.BadSignature

    def _read_condition(self):
        item = self.state["picker"]
        if not item:
            return
        option = self.values.pop("condition")
        if option == "always":
            self.state["rules"].pop(item, None)
        elif option in self.state["allowed"]:
            self.state["rules"][item] = [option, self.state["allowed"][option]]
        else:
            raise signing.BadSignature

    def _redraw(self):
        command, _, target = self.action.partition(":")
        if self.action == "refresh":
            self.focus = "update-order"
            return
        for name in SOURCES:
            if command in {f"add-{name}", f"remove-{name}", f"review-{name}", f"find-{name}"}:
                if command == f"find-{name}":
                    self.pages[name] = 1
                self.focus = name
                return
            if (
                command == f"page-{name}"
                and (page := whole_number(target))
                and abs(page - self.pages.get(name, 1)) == 1
            ):
                self.pages[name] = page
                self.focus = name
                return
        sections = self.state["sections"]
        questions = [row for section in sections for row in section["items"]]
        if self.action == "add-section":
            if len(sections) >= templates.MAX_SECTIONS:
                self.error(None, f"Use at most {templates.MAX_SECTIONS} sections.")
            elif len(questions) >= templates.MAX_ITEMS:
                self.error(None, f"Use at most {templates.MAX_ITEMS} questions.")
            else:
                self._section()
            return
        for section in sections:
            key = section["key"]
            if command == "add-question" and target == key:
                if len(questions) >= templates.MAX_ITEMS:
                    self.error(f"section_{key}", f"Use at most {templates.MAX_ITEMS} questions.")
                else:
                    self._question(section)
                return
            if command == "remove-section" and target == key and len(sections) > 1:
                self._remove(sections, section, "section")
                return
            for row in section["items"]:
                key = row["key"]
                if target == key and command == "choose-condition":
                    self.state["picker"] = key
                    self.focus = "condition"
                    return
                if target == key and command == "remove-question" and len(section["items"]) > 1:
                    self._remove(section["items"], row, "question")
                    return
                if target == key and command == "add-option":
                    if sum(len(item["options"]) for item in questions) >= templates.MAX_OPTIONS:
                        self.error(f"kind_{key}", f"Use at most {templates.MAX_OPTIONS} options.")
                    else:
                        self._option(row)
                    return
                for option in row["options"]:
                    if command == "remove-option" and target == option["key"]:
                        self._remove(row["options"], option, "option", fallback=f"kind_{key}")
                        return
        self.error(None, "Choose an action on this form.")

    def _remove(self, siblings, row, prefix, fallback=None):
        index = siblings.index(row)
        siblings.remove(row)
        if siblings:
            key = siblings[min(index, len(siblings) - 1)]["key"]
            self.focus = f"{prefix}_{key}"
        else:
            self.focus = fallback
        for item in row.get("items", [row]):
            self.state["rules"].pop(item["key"], None)
            if self.state["picker"] == item["key"]:
                self.state["picker"] = ""

    def _order(self):
        def reorder(siblings):
            positions = {}
            for row in siblings:
                field = f"order_{row['key']}"
                position = whole_number(self.values[field], 9)
                if not position:
                    self.error(field, "Enter a positive whole number of up to nine digits.")
                elif position in positions:
                    self.error(field, "Use each position in this list only once.")
                else:
                    positions[position] = row
            if len(positions) == len(siblings):
                siblings[:] = [positions[key] for key in sorted(positions)]

        sections = self.state["sections"]
        reorder(sections)
        for section in sections:
            reorder(section["items"])
            for item in section["items"]:
                reorder(item["options"])

    def _field(self, name, field, path=None):
        self.fields[name] = field
        if path:
            self.paths[path] = name
        return self[name]

    def _position(self, key, label):
        return self._field(
            f"order_{key}",
            forms.IntegerField(
                label=f"{label} order",
                min_value=1,
                max_value=ORDER_LIMIT,
                widget=forms.NumberInput(attrs={"maxlength": 9}),
            ),
        )

    def _draw_rows(self):
        earlier = {}
        self.state["allowed"] = {}
        for index, section in enumerate(self.state["sections"]):
            key = section["key"]
            path = f"sections.{index}"
            group = SimpleNamespace(
                key=key,
                items=[],
                order=self._position(key, "Section"),
                name=self._field(
                    f"section_{key}", _text("Section name", templates.NAME_MAX), f"{path}.name"
                ),
            )
            self.paths[f"{path}.items"] = group.name.name
            self.sections.append(group)
            for j, item in enumerate(section["items"]):
                p = f"{path}.items.{j}"
                key = item["key"]
                row = SimpleNamespace(
                    key=key,
                    options=[],
                    order=self._position(key, "Question"),
                    question=self._field(
                        f"question_{key}",
                        _text("Question", templates.QUESTION_MAX, multiline=True),
                        f"{p}.question",
                    ),
                    kind=self._field(
                        f"kind_{key}",
                        forms.ChoiceField(
                            label="Answer type",
                            choices=[("", "Choose an answer type"), *templates.Kind.choices],
                        ),
                        f"{p}.kind",
                    ),
                    answer=self._field(
                        f"answer_{key}",
                        forms.ChoiceField(
                            label="When shown",
                            choices=[("optional", "Optional"), ("required", "Required")],
                        ),
                        f"{p}.required",
                    ),
                    unit=self._field(
                        f"unit_{key}",
                        _text("Unit", templates.UNIT_MAX, required=False),
                        f"{p}.unit",
                    ),
                )
                group.items.append(row)
                self._condition(row, earlier, p)
                self.paths[f"{p}.options"] = row.kind.name
                kind = row.kind.value()
                question = row.question.value().strip()
                for k, option in enumerate(item["options"]):
                    identifier = option["key"]
                    field = self._field(
                        f"option_{identifier}",
                        _text("Option label", templates.OPTION_MAX),
                        f"{p}.options.{k}.label",
                    )
                    row.options.append(
                        SimpleNamespace(
                            key=identifier, label=field, order=self._position(identifier, "Option")
                        )
                    )
                    label = field.value().strip()
                    if kind in CHOICES and question and label:
                        verb = "includes" if kind == templates.Kind.MULTIPLE else "is"
                        text = (
                            f"Section {index + 1}, question {j + 1} · "
                            f"{question[: templates.QUESTION_MAX]} {verb} "
                            f"“{label[: templates.OPTION_MAX]}”"
                        )
                        earlier[identifier] = (templates.Condition(key, identifier), text)

    def _condition(self, row, earlier, path):
        active = self.state["picker"] == row.key
        self.paths[f"{path}.condition"] = "condition" if active else row.question.name
        selected = self.state["rules"].get(row.key)
        option = selected[0] if selected else "always"
        row.rule, row.trigger = None, ""
        if selected:
            if option in earlier:
                row.rule, row.trigger = earlier[option]
                selected[1] = row.trigger
            else:
                row.trigger = f"Unavailable · {selected[1]}"
                self.error(
                    self.paths[f"{path}.condition"],
                    "Choose another earlier option or select Always show to remove this condition.",
                )
        if active:
            choices = {key: text for key, (_, text) in earlier.items()}
            if selected and option not in earlier:
                choices[option] = row.trigger
            self.state["allowed"] = dict(choices)
            if selected and option not in earlier:
                self.state["allowed"][option] = selected[1]
            self.values["condition"] = option
            row.condition = self._field(
                "condition",
                forms.ChoiceField(
                    label="Show only if",
                    choices=[("always", "Always show"), *choices.items()],
                    help_text=(
                        "Choose an answer from an earlier choice question. A hidden or "
                        "unanswered question cannot trigger this one."
                    ),
                ),
            )
            row.no_choices = not earlier

    def proposal(self):
        values = self.cleaned_data
        sections = []
        for section in self.sections:
            items = []
            for row in section.items:
                options = tuple(
                    templates.Option(values[option.label.name], option.key)
                    for option in row.options
                )
                items.append(
                    templates.Item(
                        question=values[row.question.name],
                        kind=values[row.kind.name],
                        required=values[row.answer.name] == "required",
                        unit=values[row.unit.name],
                        options=options,
                        condition=row.rule,
                        key=row.key,
                    )
                )
            sections.append(templates.Section(values[section.name.name], tuple(items), section.key))
        return {
            "code": self.record.code if self.record else values["code"],
            "name": values["name"],
            "protocol_name": values["protocol_name"],
            "edition": values["edition"],
            "sections": sections,
            **{name: {row["id"]: row["revision"] for row in self.state[name]} for name in SOURCES},
        }

    def service_errors(self, exc):
        if not hasattr(exc, "message_dict"):
            if getattr(exc, "code", None) == "changed":
                self.stale = True
            self.add_error(None, exc)
            return
        for path, errors in exc.message_dict.items():
            self.add_error(self.paths.get(path, path if path in self.fields else None), errors)


class TemplateFileForm(StyledForm, forms.Form):
    """Choose a report template file. It is read here, so a file that cannot be read is refused
    beside the field with what to correct."""

    file = forms.FileField(
        label="Template file",
        widget=forms.FileInput(attrs={"accept": ".json,application/json"}),
        help_text=(
            "A report template file downloaded from this application, at most "
            f"{template_files.MAX_BYTES // 1024} KB. Nothing is saved until you review it."
        ),
    )

    @classmethod
    def refused(cls, messages):
        """An empty file field under the reasons the last file was not imported."""
        form = cls()
        form._errors = ErrorDict(
            {NON_FIELD_ERRORS: form.error_class(list(messages), error_class="nonfield")}
        )
        return form

    def clean_file(self):
        return template_files.read_file(self.cleaned_data["file"])


class TemplateImportForm(StyledForm, forms.Form):
    """The reviewed file travels signed for the account that previewed it, for one hour."""

    upload = forms.CharField(widget=forms.HiddenInput)
    note = forms.CharField(
        label="Note",
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=(
            "Optional. Why this template is imported, kept in the version's reason after where "
            "the file came from. Leave out patient details."
        ),
    )

    def __init__(self, *args, actor, **kwargs):
        self.actor = actor
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        if "upload" in cleaned:
            cleaned["read"], cleaned["reviewed"] = template_files.unsign(
                self.actor, cleaned["upload"]
            )
        elif "upload" in self.errors:
            del self.errors["upload"]
            raise forms.ValidationError(template_files.EXPIRED)
        return cleaned
