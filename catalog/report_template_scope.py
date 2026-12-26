"""Keeper-only scope choices. Both versions of the picker sign exactly what was shown."""

from dataclasses import asdict, dataclass

from django import forms
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db.models import Value

from core.lookups import MAX_QUERY, Lookup, RemoteSelect, register, search

from .models import CaseKind, ReportTemplate
from .permissions import require_catalog_keeper
from .report_templates import MAX_REFERENCES, Reference
from .selectors import offered_case_types, offered_procedures


def _reported_case_types():
    """A clinical case has no diagnosis to report with a template (report_templates._scope)."""
    return offered_case_types().exclude(kind=CaseKind.CLINICAL)


SOURCES = {
    "case_types": ("Case type", _reported_case_types),
    "procedures": ("Procedure", offered_procedures),
}
SEARCH = ("name", "code")
PAGE_SIZE = 20


def _signer(name):
    return signing.Signer(salt=f"catalog.report-template.{name}")


def lookup_token(binding):
    return _signer("lookup").sign_object(binding)


def _lookup(selector):
    def choices(request):
        require_catalog_keeper(request.user)
        token = request.POST.get("review", "")
        try:
            actor_id, pk, version = _signer("lookup").unsign_object(token)
        except signing.BadSignature as exc:
            raise PermissionDenied from exc
        if actor_id != request.user.pk or (
            pk is not None and not ReportTemplate.objects.filter(pk=pk, revision=version).exists()
        ):
            raise PermissionDenied
        return selector().annotate(review=Value(token))

    return choices


def _reference(row):
    return Reference(row.pk, row.revision, row.code, row.name)


def label(row):
    return f"{row.name} ({row.code}, revision {row.revision})"


def _offer(name, review, row):
    return _signer(name).sign_object([review, asdict(_reference(row))])


def _register(name, selector):
    register(
        Lookup(
            f"template-{name.replace('_', '-')}",
            _lookup(selector),
            SEARCH,
            ("name", "pk"),
            label=label,
            value=lambda row: _offer(name, row.review, row),
            page_size=PAGE_SIZE,
            post_search=True,
        )
    )


for _name, (_noun, _selector) in SOURCES.items():
    _register(_name, _selector)


class ScopeSelect(RemoteSelect):
    """Render one native page of signed choices as well as the remote lookup."""

    optgroups = forms.Select.optgroups


@dataclass
class Selection:
    label: str
    remove_action: str
    current_label: str = ""
    review_action: str = ""
    retired: bool = False


class Picker:
    """A selected row stays pinned until the keeper removes it or accepts a displayed revision."""

    def __init__(self, name, editor):
        self.name = name
        self.noun, self.selector = SOURCES[name]
        self.plural = name.replace("_", " ")
        self.review = lookup_token(editor.state["binding"])
        self.entries = editor.state[name]
        self.selected = []
        self.search_name = f"search_{name}"
        self.pending = None

    def _offered(self, editor):
        """Read just the selected entries and one native page, without a count or per-row reads."""
        term = editor.values.get(self.search_name, "")
        if len(term) > MAX_QUERY or "\x00" in term:
            editor.error(self.search_name, f"Search with up to {MAX_QUERY} characters.")
            term = ""
        self.number = editor.pages.get(self.name, 1)
        offset = PAGE_SIZE * (self.number - 1)
        active = self.selector().only("code", "name", "revision")
        rows = search(active, SEARCH, term).annotate(in_page=Value(True))[
            offset : offset + PAGE_SIZE + 1
        ]
        if self.entries:
            selected = active.filter(pk__in=[row["id"] for row in self.entries])
            rows = rows.union(selected.annotate(in_page=Value(False)), all=True).order_by(
                "name", "pk"
            )
        offered, results = {}, []
        for row in rows:
            if row.in_page:
                results.append(row)
            else:
                offered[row.pk] = row
        self.previous = self.number - 1
        self.next = self.number + 1 if len(results) > PAGE_SIZE else None
        self.empty = not results
        self.options = [("", f"Choose a {self.noun.lower()}")]
        for row in results[:PAGE_SIZE]:
            self.options.append((_offer(self.name, self.review, row), label(row)))
        if self.pending and self.pending not in self.options:
            self.options.append(self.pending)
        return offered

    def change(self, editor):
        """Consume the choice on any redraw, preview or save. A blank picker removes nothing."""
        name = self.name
        action = "" if editor.stale else editor.action
        value = editor.values.pop(name, "")
        if action.startswith(f"remove-{name}:"):
            identifier = action.split(":", 1)[1]
            kept = [row for row in self.entries if str(row["id"]) != identifier]
            if len(kept) == len(self.entries):
                editor.error(name, "Choose a selected entry to remove.")
            self.entries[:] = kept
        review = action.startswith(f"review-{name}:")
        if review:
            self._select(editor, action.split(":", 1)[1], replace=True)
        if value:
            self._select(editor, value, replace=False)
        elif action == f"add-{name}":
            editor.error(name, f"Choose a {self.noun.lower()} to add.")

    def _select(self, editor, value, *, replace):
        try:
            token, row = _signer(self.name).unsign_object(value)
            if token != self.review:
                raise signing.BadSignature
        except signing.BadSignature:
            editor.error(self.name, "Choose an entry from this form's list.")
            return
        for index, selected in enumerate(self.entries):
            if selected["id"] == row["id"]:
                if replace:
                    self.entries[index] = row
                else:
                    editor.error(self.name, f"This {self.noun.lower()} is already selected.")
                return
        if replace:
            editor.error(self.name, "Review an entry already selected.")
        elif sum(len(editor.state[key]) for key in SOURCES) >= MAX_REFERENCES:
            editor.error(
                self.name, f"Choose at most {MAX_REFERENCES} case types and procedures in total."
            )
            # Keep the pending selection visible, including if the page changed.
            self.pending = (value, label(Reference(**row)))
            editor.values[self.name] = value
            return
        else:
            self.entries.append(row)

    def check(self, editor):
        offered = self._offered(editor)
        stale = False
        for row in self.entries:
            ref = Reference(**row)
            selected = Selection(label(ref), f"remove-{self.name}:{ref.id}")
            current = offered.get(ref.id)
            if current is None:
                selected.retired = stale = True
            elif current.revision != ref.revision:
                stale = True
                selected.current_label = label(current)
                selected.review_action = (
                    f"review-{self.name}:{_offer(self.name, self.review, current)}"
                )
            self.selected.append(selected)
        if stale:
            editor.error(
                self.name,
                "Remove retired entries. Review the current wording for any changes before saving.",
            )

    def fields(self):
        widget = ScopeSelect(f"template-{self.name.replace('_', '-')}")
        widget.lookup_body = {"review": self.review}
        return {
            self.name: forms.ChoiceField(
                label=self.noun, choices=self.options, widget=widget, required=False
            ),
            self.search_name: forms.CharField(
                label=f"Search {self.plural}", max_length=MAX_QUERY, required=False
            ),
        }
