"""Finite diagnostics contract for patient pages, with DEBUG off.

The production console and the data Django would put in a report are separate outputs.
On a patient request a report may identify the route and exception class. Its HTML and
text must omit identifying content in the named channels below. We construct report objects
in memory without raising the fabricated exceptions, emitting log records or sending mail.
The ordinary Find workflow separately checks when protection becomes active. For service
calls the boundary starts where the caller enters the patient API. Unrelated requests,
arbitrary callers, third-party recorders and the interactive DEBUG page are outside this
contract. This file never writes a rendered report, test values or credentials to output.
"""

import inspect
import logging
from uuid import uuid4

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.handlers.base import BaseHandler
from django.http import HttpResponse
from django.template import Context, Origin, TemplateDoesNotExist, VariableDoesNotExist
from django.test import override_settings
from django.urls import resolve, reverse
from django.utils.log import AdminEmailHandler
from django.views.debug import (
    SafeExceptionReporterFilter,
    get_exception_reporter_class,
    get_exception_reporter_filter,
)

from accounts.models import User
from config.logging import LOGGING
from core.request_logging import RequestIdFilter
from patients import services
from patients.views import patient_view


@pytest.fixture
def example_staff(db):
    user = User.objects.create_user(
        username="example-diagnostics-operator", email="diagnostics@example.invalid"
    )
    user.groups.add(Group.objects.get_or_create(name="client_services")[0])
    return user


def require_absent(channels):
    # Only stable labels can be included in a failure, regardless of the renderer.
    if channels:
        pytest.fail("Unredacted diagnostic channels: " + ", ".join(sorted(channels)), pytrace=False)


def filter_observation(request, text):
    frame = inspect.currentframe()
    try:
        selected = get_exception_reporter_filter(request)
        posted = selected.get_post_parameters(request)
        local_values = dict(selected.get_traceback_frame_variables(request, frame))
        return {
            "POST": text in str(posted.get("find-text", "")),
            "frame local": local_values.get("text") == text,
        }
    finally:
        del frame


@override_settings(DEBUG=False)
@pytest.mark.parametrize("phase", ["before view", "after view"])
def test_find_protects_its_input_across_dispatch(client, example_staff, monkeypatch, phase):
    text = uuid4().hex
    client.force_login(example_staff)
    url = reverse("patients:find")
    original = BaseHandler.make_view_atomic
    early = []

    def observe(handler, callback):
        decorated = original(handler, callback)

        def dispatched(request, *args, **kwargs):
            if request.path == url:
                early.append(filter_observation(request, text))
            return decorated(request, *args, **kwargs)

        return dispatched

    monkeypatch.setattr(BaseHandler, "make_view_atomic", observe)
    response = client.post(url, {"search": "identifier", "find-text": text}, secure=True)
    assert response.status_code == 200 and len(early) == 1
    observed = (
        early[0] if phase == "before view" else filter_observation(response.wsgi_request, text)
    )
    require_absent([name for name, present in observed.items() if present])


@pytest.fixture
def protected_report(rf, monkeypatch):
    channels = {
        name: uuid4().hex
        for name in (
            "GET / URI",
            "POST",
            "unrecognized POST key",
            "upload name",
            "request header",
            "cookie",
            "exception argument",
            "exception note",
            "exception cause",
            "template context",
            "template message",
            "template excerpt",
        )
    }
    path = reverse("patients:find")
    request = rf.post(
        path + "?example=" + channels["GET / URI"],
        {
            "find-text": channels["POST"],
            channels["unrecognized POST key"]: "synthetic",
            "example_file": SimpleUploadedFile(channels["upload name"] + ".txt", b"example"),
        },
        HTTP_X_EXAMPLE_FIELD=channels["request header"],
    )
    request.COOKIES["example"] = channels["cookie"]
    request.resolver_match = resolve(path)
    patient_view(lambda req: HttpResponse())(request)

    # A data fixture, never raised or passed through the application. A Django template
    # diagnostic can format a Context through VariableDoesNotExist's parameters.
    cause = ValueError(channels["exception cause"])
    error = VariableDoesNotExist(
        "Example %s in %r",
        (channels["exception argument"], Context({"example": channels["template context"]})),
    )
    error.__cause__ = cause
    error.add_note(channels["exception note"])
    error.template_debug = {
        "name": "example.html",
        "message": channels["template message"],
        "line": 1,
        "source_lines": [(1, "example")],
        "before": "",
        "during": channels["template excerpt"],
        "after": "",
    }

    # No system settings or actual user objects are needed to test these channels.
    monkeypatch.setattr(SafeExceptionReporterFilter, "get_safe_settings", lambda self: {})
    return request, error, channels


@override_settings(DEBUG=False)
def test_unresolved_patient_address_already_has_protected_diagnostics(client, example_staff):
    client.force_login(example_staff)
    marker = uuid4().hex
    response = client.post(reverse("patients:find") + "unavailable/", {"find-text": marker})
    assert response.status_code == 404
    request = response.wsgi_request
    selected = get_exception_reporter_filter(request)
    diagnostic = selected.get_post_parameters(request)
    require_absent(["routing refusal POST"] if marker in str(diagnostic) else [])


@override_settings(DEBUG=False)
@pytest.mark.parametrize("output", ["text", "html"])
@pytest.mark.parametrize("consumer", ["request", "Django admin email"])
def test_protected_report_omits_content_channels(protected_report, consumer, output):
    request, error, channels = protected_report
    if consumer == "Django admin email":
        # This handler selects DEFAULT_EXCEPTION_REPORTER in its constructor. It is an
        # optional deployment integration and isn't installed or invoked by this test.
        reporter_type = AdminEmailHandler().reporter_class
    else:
        reporter_type = get_exception_reporter_class(request)
    reporter = reporter_type(request, type(error), error, None, is_email=consumer != "request")
    rendered = reporter.get_traceback_html() if output == "html" else reporter.get_traceback_text()
    missing_redactions = [name for name, marker in channels.items() if marker in rendered]
    del rendered
    require_absent(missing_redactions)


@override_settings(DEBUG=False)
def test_report_data_itself_has_no_usable_original_request(protected_report):
    # Consumers can use get_traceback_data directly, before either report template.
    request, error, channels = protected_report
    reporter = get_exception_reporter_class(request)(request, type(error), error, None)
    data = reporter.get_traceback_data()
    from django.http import HttpRequest

    original = data.get("request")
    retained = isinstance(original, HttpRequest) and (
        original is request or channels["POST"] in str(original.POST)
    )
    require_absent(["original patient request in reporter data"] if retained else [])


@override_settings(DEBUG=False)
def test_protected_html_omits_djangos_unicode_context(protected_report):
    # In Django 5.2's HTML report this short context is derived directly from args[1].
    # The text report doesn't display this field.
    request, _, _ = protected_report
    marker = uuid4().hex[:8]
    error = UnicodeDecodeError("ascii", marker.encode("ascii"), 3, 4, "example")
    reporter = get_exception_reporter_class(request)(request, type(error), error, None)
    visible = marker in reporter.get_traceback_html()
    require_absent(["Unicode context"] if visible else [])


@pytest.mark.parametrize("output", ["text", "html"])
@override_settings(DEBUG=False)
def test_template_loader_diagnostic_omits_dynamic_names(protected_report, output):
    request, _, _ = protected_report
    marker = uuid4().hex
    error = TemplateDoesNotExist("Example template", tried=[(Origin(name=marker), "Missing")])
    reporter = get_exception_reporter_class(request)(request, type(error), error, None)
    report = reporter.get_traceback_text() if output == "text" else reporter.get_traceback_html()
    require_absent(["template-loader diagnostic name"] if marker in report else [])


@pytest.mark.parametrize("output", ["text", "html"])
@override_settings(DEBUG=False)
def test_standalone_validation_report_redacts_all_participating_frames(
    keeper, female, mrn, output, monkeypatch
):
    from patients.models import IDENTIFIER_MAX

    marker = uuid4().hex
    monkeypatch.setattr(SafeExceptionReporterFilter, "get_safe_settings", lambda self: {})
    try:
        services.create_patient(
            actor=keeper,
            sex=female,
            identifiers=[(mrn, "", marker * (1 + IDENTIFIER_MAX // len(marker)))],
        )
    except ValidationError as error:
        # Start the captured traceback at the public API, beyond this caller.
        tb = error.__traceback__.tb_next
        reporter = get_exception_reporter_class(None)(None, type(error), error, tb)
        report = (
            reporter.get_traceback_text() if output == "text" else reporter.get_traceback_html()
        )
        require_absent(["standalone service/ORM validation report"] if marker in report else [])
    else:
        pytest.fail("Expected refusal for an over-length identifier", pytrace=False)


@override_settings(DEBUG=False)
def test_production_console_formats_safe_metadata(protected_report):
    request, error, channels = protected_report
    record = logging.LogRecord(
        "django.request",
        logging.ERROR,
        __file__,
        1,
        "Example request %s",
        (request.get_full_path(),),
        (type(error), error, None),
    )
    record.request = request
    record.status_code = 500
    console = LOGGING["handlers"]["console"]
    assert "request_id" in console["filters"] and "console" in LOGGING["root"]["handlers"]
    assert LOGGING["filters"]["request_id"]["()"] == "core.request_logging.RequestIdFilter"
    assert RequestIdFilter().filter(record)
    formatter = logging.Formatter(LOGGING["formatters"][console["formatter"]]["format"])
    formatted = formatter.format(record)
    present = [name for name, marker in channels.items() if marker in formatted]
    del formatted
    require_absent(present)


@override_settings(DEBUG=False)
def test_standalone_service_refusal_protects_its_call_frames(example_staff):
    # An ordinary refused request to add an identifier: the scheme argument must be a
    # record ID. No patient or identifier fixture is created or updated.
    marker = uuid4().hex
    try:
        services.add_identifier(actor=example_staff, patient_id=1, scheme=None, value=marker)
    except ValidationError as error:
        assert "scheme" in error.error_dict
        present = set()
        if marker in str(error) or marker in repr(error.args):
            present.add("service exception text or args")
        tb = error.__traceback__.tb_next  # start at the actual public API, beyond this caller
        caught = 0
        selected = get_exception_reporter_filter(None)
        while tb is not None:
            caught += 1
            filtered = selected.get_traceback_frame_variables(None, tb.tb_frame)
            # Check only scalar input or the arguments forwarded by call/transaction wrappers.
            for name, value in filtered:
                if isinstance(value, str) and marker in value:
                    present.add("service frame local")
                if name in {"kwds", "kwargs", "func_kwargs"} and isinstance(value, dict):
                    if value.get("value") == marker:
                        present.add("forwarded service arguments")
            tb = tb.tb_next
        assert caught
        require_absent(present)
    else:
        pytest.fail("Expected a field validation refusal", pytrace=False)
