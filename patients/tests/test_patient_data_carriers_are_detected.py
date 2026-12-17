"""Independent R01 boundary checks. Controls use synthetic data, without a database.

Pass the same marker set to carrier_issues and response_issues. An allowed path
permits a marker only at that exact location or glob. Check each submitted marker
separately when different inputs have different allowed locations. Diagnostic
paths omit marker values. A nonempty result can also indicate incomplete inspection.
"""

import dataclasses
import functools
import io
import json
import types
from collections.abc import Iterator, Mapping, Sequence, Set
from datetime import date
from fnmatch import fnmatchcase
from html import unescape
from types import SimpleNamespace
from urllib.parse import unquote_plus

import pytest
from django.contrib.messages.storage.base import BaseStorage, Message
from django.core.files import File
from django.core.paginator import Page, Paginator
from django.db.models import Model, QuerySet
from django.db.models.manager import BaseManager
from django.forms.boundfield import BoundField
from django.forms.fields import Field
from django.forms.forms import BaseForm
from django.forms.models import ModelChoiceIterator, ModelChoiceIteratorValue
from django.forms.utils import ErrorList
from django.http import FileResponse, HttpRequest, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.template import Context
from django.template.context import BaseContext
from django.utils.datastructures import MultiValueDict
from django.utils.functional import Promise, SimpleLazyObject, empty

from core.patient_information import field_names, fields_of
from patients.models import Patient, PatientCorrection, PatientIdentifier

PATIENT_MODELS = (Patient, PatientIdentifier, PatientCorrection)
MAX_DEPTH = 64
MAX_NODES = 50000
MAX_BYTES = 4 * 1024 * 1024


def _text(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _marked_model(model):
    return issubclass(model, PATIENT_MODELS) or bool(fields_of(model))


class _Walk:
    def __init__(self, markers, allowed):
        if isinstance(markers, (str, bytes, date)):
            markers = (markers,)
        if isinstance(allowed, str):
            allowed = (allowed,)
        self.markers = tuple(
            _text(marker) for marker in markers if marker is not None and _text(marker)
        )
        self.allowed = tuple(allowed)
        self.marked_fields = field_names()
        self.active = set()
        self.clean = {}
        self.nodes = 0
        self.issues = []

    def issue(self, path, reason):
        self.issues.append(f"{path}: {reason}")

    def contains_marker(self, value):
        text = _text(value)
        variants = (text, unescape(text), unquote_plus(text))
        return any(marker in item for marker in self.markers for item in variants)

    def permitted(self, path):
        return any(path == pattern or fnmatchcase(path, pattern) for pattern in self.allowed)

    def path_for(self, path, key, index):
        if isinstance(key, str) and not self.contains_marker(key):
            return f"{path}.{key}"
        return f"{path}[value {index}]"

    def walk(self, value, path, depth=0):
        if self.nodes >= MAX_NODES:
            if self.nodes == MAX_NODES:
                self.issue(path, "inspection node limit reached")
                self.nodes += 1
            return
        self.nodes += 1
        if depth > MAX_DEPTH:
            self.issue(path, "inspection depth limit reached")
            return
        if value is None or isinstance(value, (bool, int, float, type)):
            return
        if type(value) is SimpleLazyObject:
            actual = object.__getattribute__(value, "_wrapped")
            if actual is not empty:
                self.walk(actual, path, depth + 1)
            else:
                factory = object.__getattribute__(value, "_setupfunc")
                if not getattr(factory, "__module__", "").startswith("django."):
                    self.issue(path, "unresolved application lazy object")
            return
        if isinstance(value, (str, bytes, bytearray, memoryview, date, Promise)):
            if self.contains_marker(value) and not self.permitted(path):
                self.issue(path, "synthetic marked value")
            return
        obj_id = id(value)
        if obj_id in self.active:
            return
        if not self.allowed and self.clean.get(obj_id) is value:
            return
        self.active.add(obj_id)
        before = len(self.issues)
        try:
            self.children(value, path, depth)
        finally:
            self.active.remove(obj_id)
        if not self.allowed and len(self.issues) == before:
            # A rendered include can reuse whole context layers. Retain objects
            # alongside their IDs so temporary dictionary IDs cannot be recycled.
            self.clean[obj_id] = value

    def children(self, value, path, depth):
        def child(item, suffix):
            self.walk(item, path + suffix, depth + 1)

        if isinstance(value, functools.partial):
            child(value.func, ".function")
            child(value.args, ".bound_args")
            child(value.keywords, ".bound_kwargs")
            return
        if isinstance(value, types.MethodType):
            child(value.__self__, ".bound_self")
            child(value.__func__, ".function")
            return
        if isinstance(value, types.FunctionType):
            child(value.__defaults__, ".defaults")
            child(value.__kwdefaults__, ".keyword_defaults")
            for index, cell in enumerate(value.__closure__ or ()):
                try:
                    held = cell.cell_contents
                except ValueError:
                    continue
                child(held, f".closure[{index}]")
            return
        if isinstance(value, Model):
            if _marked_model(type(value)):
                state = "unsaved" if value._state.adding else "saved"
                self.issue(path, f"{state} {type(value).__name__} model")
            else:
                # Inspect only loaded data and cached relations. Deferred attributes
                # and reverse managers are deliberately never resolved here.
                child({k: v for k, v in vars(value).items() if k != "_state"}, ".loaded")
                child(value._state.fields_cache, ".related")
            return
        if isinstance(value, (QuerySet, BaseManager)):
            if _marked_model(value.model):
                self.issue(path, f"{value.model.__name__} {type(value).__name__}")
            elif isinstance(value, QuerySet) and value._result_cache is not None:
                child(value._result_cache, ".cache")
            return
        if isinstance(value, (HttpRequest, HttpResponseBase)):
            # A request is the incoming envelope, including the caller's own POST.
            # For response surfaces use response_issues below.
            return
        if isinstance(value, (Page, Paginator)):
            child(value.object_list, ".object_list")
            if isinstance(value, Page):
                child(value.paginator, ".paginator")
            for name, item in vars(value).items():
                if name not in {"object_list", "paginator"}:
                    child(item, "." + name)
            return
        if isinstance(value, BaseContext):
            for i, layer in enumerate(value.dicts):
                child(layer, f".layer[{i}]")
            return
        if isinstance(value, BoundField):
            child(value.form, ".form")
            child(value.field, ".field")
            return
        if isinstance(value, BaseForm):
            instance = getattr(value, "instance", None)
            if (
                isinstance(instance, PATIENT_MODELS)
                and instance.pk is None
                and instance._state.adding
            ):
                # Django makes one unsaved working record for a create form. Its
                # stored values and cached relations must still pass the marker
                # walk. This exemption applies only at this particular boundary.
                child(
                    {key: item for key, item in vars(instance).items() if key != "_state"},
                    ".instance.loaded",
                )
                child(instance._state.fields_cache, ".instance.related")
            else:
                child(instance, ".instance")
            for name in ("initial", "data", "files", "fields", "cleaned_data", "_errors"):
                if name in vars(value):
                    child(vars(value)[name], "." + name)
            return
        if isinstance(value, Field):
            for name in ("initial", "label", "help_text", "queryset", "choices"):
                item = getattr(value, name, None)
                if item is not None:
                    child(item, "." + name)
            child(value.widget.attrs, ".widget.attrs")
            if hasattr(value.widget, "choices"):
                child(value.widget.choices, ".widget.choices")
            return
        if isinstance(value, ModelChoiceIterator):
            child(value.queryset, ".queryset")
            return
        if isinstance(value, ModelChoiceIteratorValue):
            child(value.instance, ".instance")
            child(value.value, ".value")
            return
        if isinstance(value, BaseException):
            child(value.args, ".args")
            child(vars(value), ".attributes")
            if value.__cause__ is not None:
                child(value.__cause__, ".cause")
            if value.__context__ is not None and value.__context__ is not value.__cause__:
                child(value.__context__, ".context")
            for cls in type(value).__mro__:
                slots = cls.__dict__.get("__slots__", ())
                for name in (slots,) if isinstance(slots, str) else slots:
                    if name not in {"__dict__", "__weakref__"} and hasattr(value, name):
                        child(getattr(value, name), "." + name)
            return
        if isinstance(value, ErrorList):
            # Iteration yields safe, formatted strings and misses the original validation params.
            child(value.as_data(), ".validation")
            child(list(value), ".messages")
            return
        if isinstance(value, Message):
            child(value.message, ".message")
            child(value.extra_tags, ".extra_tags")
            return
        if isinstance(value, BaseStorage):
            # Captured templates may already have iterated the storage. Examine
            # loaded and pending messages without acknowledging either collection.
            child(value._loaded_messages, ".loaded")
            child(value._queued_messages, ".queued")
            return
        if isinstance(value, (io.IOBase, File)):
            child(getattr(value, "name", None), ".name")
            child(getattr(value, "content_type", None), ".content_type")
            if not value.seekable():
                self.issue(path, "nonseekable file could not be inspected without consuming it")
                return
            position = value.tell()
            try:
                value.seek(0)
                content = value.read(MAX_BYTES + 1)
            finally:
                value.seek(position)
            if len(content) > MAX_BYTES:
                self.issue(path, "file exceeds inspection limit")
            child(content[:MAX_BYTES], ".content")
            return
        if dataclasses.is_dataclass(value):
            names = set()
            for field in dataclasses.fields(value):
                names.add(field.name)
                item = getattr(value, field.name)
                where = path + "." + field.name
                if field.name in self.marked_fields and isinstance(item, (str, date)) and item:
                    self.issue(where, "populated marked dataclass field")
                child(item, "." + field.name)
            if hasattr(value, "__dict__"):
                child({k: v for k, v in vars(value).items() if k not in names}, ".extra")
            return
        if isinstance(value, Mapping):
            items = value.lists() if isinstance(value, MultiValueDict) else value.items()
            for i, (key, item) in enumerate(items):
                child(key, f"[key {i}]")
                self.walk(item, self.path_for(path, key, i), depth + 1)
                if self.nodes > MAX_NODES:
                    break
            return
        if isinstance(value, (Sequence, Set)):
            for i, item in enumerate(value):
                child(item, f"[{i}]")
                if self.nodes > MAX_NODES:
                    break
            return
        if isinstance(value, Iterator):
            self.issue(path, "unevaluated iterator needs an explicit finite boundary")
            return
        if isinstance(value, SimpleNamespace) or not type(value).__module__.startswith("django."):
            if hasattr(value, "__dict__") and not callable(value):
                child(vars(value), ".attributes")
            for cls in type(value).__mro__:
                slots = cls.__dict__.get("__slots__", ())
                for name in (slots,) if isinstance(slots, str) else slots:
                    if name not in {"__dict__", "__weakref__"} and hasattr(value, name):
                        child(getattr(value, name), "." + name)


def carrier_issues(value, *, markers=(), path="value", allowed=()):
    walk = _Walk(markers, allowed)
    walk.walk(value, path)
    return walk.issues


def assert_safe_carrier(value, *, markers=(), path="value", allowed=()):
    issues = carrier_issues(value, markers=markers, path=path, allowed=allowed)
    assert not issues, "\n".join(issues)


def response_issues(response, *, markers=(), allowed=()):
    walk = _Walk(markers, allowed)
    walk.walk(dict(response.headers), "response.headers")
    walk.walk(response.cookies.output(), "response.cookies")
    walk.walk(getattr(response, "redirect_chain", ()), "response.redirect_chain")
    walk.walk(getattr(response, "context", None), "response.context")
    walk.walk(getattr(response, "context_data", None), "response.context_data")
    request = getattr(response, "wsgi_request", None) or getattr(response, "asgi_request", None)
    if request is not None:
        walk.walk(getattr(request, "_messages", None), "response.messages")
    if response.streaming:
        file = getattr(response, "file_to_stream", None)
        if file is not None:
            walk.walk(file, "response.file")
            return walk.issues
        if response.is_async:
            walk.issue("response.body", "asynchronous stream requires an explicit finite capture")
            return walk.issues
        body = bytearray()
        for i, chunk in enumerate(response.streaming_content):
            body.extend(chunk[: MAX_BYTES + 1 - len(body)])
            if len(body) > MAX_BYTES or i >= MAX_NODES:
                walk.issue("response.body", "stream exceeds inspection limit")
                break
    else:
        body = response.content
    if len(body) > MAX_BYTES:
        walk.issue("response.body", "body exceeds inspection limit")
    raw = bytes(body[:MAX_BYTES])
    walk.walk(raw, "response.body")
    if "json" in response.get("Content-Type", "").lower():
        try:
            payload = json.loads(raw)
        except ValueError, UnicodeError:
            walk.issue("response.json", "JSON could not be inspected")
        else:
            walk.walk(payload, "response.json")
    return walk.issues


def assert_safe_response(response, *, markers=(), allowed=()):
    """Inspect outbound carriers. A synchronous non-file stream is consumed."""
    issues = response_issues(response, markers=markers, allowed=allowed)
    assert not issues, "\n".join(issues)


# These controls create no database rows and evaluate no model querysets.
SYNTHETIC = "Invented-Cedar-Observation"


@dataclasses.dataclass(frozen=True, slots=True)
class ExampleEnvelope:
    result: object


def test_hidden_validation_and_slotted_exception_state_are_walked():
    from django.core.exceptions import ValidationError

    class Notice(Exception):
        __slots__ = ("condition",)

    error = ValidationError("Too long", params={"value": "example-retained-input"})
    notice = Notice("Field refused")
    notice.condition = ErrorList([error])
    assert carrier_issues(notice, markers=["example-retained-input"])


def test_acceptance_projected_facts_and_a_count_only_paginator_are_safe():
    from core.lists import PresentedPaginator
    from patients.selectors import PatientFacts

    facts = PatientFacts(8, "PT-000008", "Synthetic sex", None, True, True, 1, None, "Reviewer")
    paginator = PresentedPaginator(count=82, per_page=25)
    assert_safe_carrier(Page([ExampleEnvelope(facts)], 2, paginator), markers=[SYNTHETIC])
    assert paginator.count == 82 and paginator.num_pages == 4


@pytest.mark.parametrize("model", PATIENT_MODELS)
def test_acceptance_structural_controls_cover_unsaved_and_pk_only_models_and_queries(model):
    for value in (model(), model(pk=12), model.objects.only("pk"), model.objects.values("pk")):
        issues = carrier_issues(ExampleEnvelope(value), allowed=["*"])
        assert issues and all("value.result" in issue for issue in issues)
    assert carrier_issues(Paginator(model.objects.none(), 5))
    assert carrier_issues(Page([], 1, Paginator(model.objects.none(), 5)))


def test_acceptance_dataclasses_exception_args_chains_and_shared_objects():
    class Notice(Exception):
        pass

    @dataclasses.dataclass(slots=True)
    class AddedField:
        birth_date: date

    assert carrier_issues(AddedField(date(1987, 3, 6)))
    for make in (
        lambda: Notice(ExampleEnvelope(Patient())),
        lambda: ExceptionGroup("Example", [Notice(SYNTHETIC)]),
    ):
        assert carrier_issues(make(), markers=[SYNTHETIC])
    notice = Notice("neutral")
    notice.holders = {"items": [Patient()]}
    notice.__cause__ = Notice(SYNTHETIC)
    issues = carrier_issues(notice, markers=SYNTHETIC)
    assert any("attributes.holders" in issue for issue in issues)
    assert any(".cause" in issue for issue in issues)
    shared = ExampleEnvelope(SYNTHETIC)
    result = {"submitted": shared, "other": shared}
    issues = carrier_issues(result, markers=SYNTHETIC, allowed=["value.submitted.result"])
    assert issues == ["value.other.result: synthetic marked value"]
    assert SYNTHETIC not in str(issues)


def test_acceptance_cycles_depth_and_marker_in_mapping_keys():
    tree = []
    tree.append(tree)
    assert_safe_carrier(tree, markers=[SYNTHETIC])
    tree.append({SYNTHETIC: "neutral"})
    assert carrier_issues(tree, markers=SYNTHETIC) == ["value[1][key 0]: synthetic marked value"]
    nested = Patient(pk=41)
    for _ in range(14):
        nested = [nested]
    assert carrier_issues(nested)
    for _ in range(MAX_DEPTH):
        nested = [nested]
    assert any("limit" in issue for issue in carrier_issues(nested))


def test_acceptance_form_choices_initial_bound_data_and_files():
    from django import forms
    from django.core.files.uploadedfile import SimpleUploadedFile

    class ExampleForm(forms.Form):
        category = forms.ChoiceField(choices=[("a", "Example choice")])

    form = ExampleForm()
    assert_safe_carrier(form, markers=SYNTHETIC)
    form.fields["category"].choices = [("a", SYNTHETIC)]
    assert any(".choices" in issue for issue in carrier_issues(form, markers=SYNTHETIC))
    form.fields["category"] = forms.ModelChoiceField(queryset=Patient.objects.none())
    assert carrier_issues(form)
    data = MultiValueDict({"category": [SYNTHETIC, "ordinary"]})
    upload = SimpleUploadedFile("example.txt", SYNTHETIC.encode())
    form = ExampleForm(data=data, files={"proof": upload}, initial={"category": SYNTHETIC})
    form.fields["category"].widget.attrs["title"] = SYNTHETIC
    issues = carrier_issues(form["category"], markers=SYNTHETIC)
    for expected in (".initial.category", ".data.category", ".files.proof", ".widget.attrs.title"):
        assert any(expected in issue for issue in issues), expected


def test_acceptance_new_form_instance_only_allows_synthetic_input_at_explicit_paths():
    from django import forms

    class Entry(forms.ModelForm):
        class Meta:
            model = Patient
            fields = ["family_name"]

    clean = Entry(
        {"family_name": "Example-Entered"}, instance=Patient(family_name="Example-Entered")
    )
    assert_safe_carrier(clean, markers=SYNTHETIC)
    clean.instance.phone = SYNTHETIC
    assert any(".instance.loaded.phone" in i for i in carrier_issues(clean, markers=SYNTHETIC))
    clean.instance = Patient(pk=41)
    assert any(".instance: unsaved Patient" in i for i in carrier_issues(clean))
    clean.instance._state.adding = False
    assert any(".instance: saved Patient" in i for i in carrier_issues(clean))
    clean.instance = Patient()
    clean.instance._state.fields_cache["example"] = Patient(pk=99)
    assert any(".instance.related" in i for i in carrier_issues(clean))
    from accounts.models import User

    assert_safe_carrier(User(username="example-reviewer"), markers=SYNTHETIC)


def test_acceptance_template_layers_and_messages_are_inspected_independently():
    from django.contrib.messages.storage.cookie import CookieStorage
    from django.test import RequestFactory

    # The neutral override must not hide its earlier layer from the checker.
    context = Context({"detail": SYNTHETIC})
    context.push({"detail": "ordinary"})
    response = HttpResponse("ordinary")
    response.context = [context, Context({"detail": "also ordinary"})]
    request = RequestFactory().get("/")
    request._messages = CookieStorage(request)
    request._messages.add(20, SYNTHETIC)
    response.wsgi_request = request
    response.headers["X-Review"] = SYNTHETIC
    response.set_cookie("review", SYNTHETIC)
    issues = response_issues(response, markers=SYNTHETIC)
    for prefix in ("response.context", "response.messages", "response.headers", "response.cookies"):
        assert any(issue.startswith(prefix) for issue in issues), prefix
    assert not request._messages.used
    assert_safe_response(HttpResponse("ordinary"), markers=SYNTHETIC)


def test_acceptance_json_files_and_fragmented_streams():
    from django.http import StreamingHttpResponse

    response = JsonResponse({"fact": "Example\u2603"})
    assert any(
        "response.json.fact" in i for i in response_issues(response, markers="Example\u2603")
    )
    handle = io.BytesIO(b"example " + SYNTHETIC.encode())
    handle.seek(3)
    response = FileResponse(handle, filename="example.txt")
    try:
        assert any("response.file" in i for i in response_issues(response, markers=SYNTHETIC))
        assert handle.tell() == 3
    finally:
        # The handle itself: response.close() sends request_finished, which checks the database
        # connection an earlier test in the run left open, and this test has no database.
        handle.close()
    split = StreamingHttpResponse([SYNTHETIC[:5].encode(), SYNTHETIC[5:].encode()])
    assert any("response.body" in i for i in response_issues(split, markers=SYNTHETIC))
