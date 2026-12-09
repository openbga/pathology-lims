"""Which fields hold patient information, and the rule that keeps their values where they belong
(docs/safeguards.md).

A model field that holds a patient's identifying details (a name, a date of birth, a medical
record number, an address) is marked once, where its app is ready:

    from core import patient_information
    patient_information.mark("cases.patient", "family_name", "given_name", "birth_date")

From then on the frame keeps its values out of:

- audit details: core.audit.record_event and core.audit.snapshot write PATIENT_VALUE in place of
  the value, so a change history says that the field changed and never what it held;
- kept typing: accounts.kept never keeps a field of a model form whose model field is marked, as
  it never keeps a field a form lists in `patient_information_fields` (a form field that is not a
  model field);
- email: jobs.outbox.record refuses a notice whose data names a marked field; a notice names the
  record's number only;
- logs: the request log and the sign-in log never hold a path, query string, body or form value
  (core.request_logging, accounts.sessions), so no mark is needed there;
- error reports: a request that reaches, or would reach, a view that handles patient information
  (handles_patient_information) is reported with no posted value, no variable of any frame and
  none of what the request or the error carried (ReporterFilter and Reporter, the project's
  settings.DEFAULT_EXCEPTION_REPORTER_FILTER and DEFAULT_EXCEPTION_REPORTER), from the moment it
  arrives, so a request a middleware refuses before the view (a missing CSRF token, say) is
  covered too.

Shown to staff only with the capability accounts.roles.PATIENT_CAPABILITY, each view recorded
(core.access), and revealed one at a time where the laboratory asks (core.reveal_confirmation).
The frame marks no field: it holds no patient record yet. Tests mark one for the length of a test
with `marked`.
"""

import re
from contextlib import contextmanager
from functools import lru_cache, wraps

from django.urls import Resolver404, URLResolver, get_resolver
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter
from django.views.decorators.debug import sensitive_variables

# What audit details hold in place of a marked field's value.
PATIENT_VALUE = "(patient information, not recorded)"

# model label (app_label.modelname, lower case): the names of its marked fields.
_MARKED = {}


def _label(model):
    if isinstance(model, str):
        return model.lower()
    return model._meta.label_lower


def mark(model, *fields):
    """Mark `fields` of `model` (a model class, instance or "app_label.modelname") as holding
    patient information."""
    if not fields:
        raise ValueError("Name at least one field.")
    label = _label(model)
    _MARKED[label] = _MARKED.get(label, frozenset()) | frozenset(fields)


def fields_of(model):
    """The marked fields of `model` (a model class, instance or label): a frozenset, empty when
    none is marked."""
    return _MARKED.get(_label(model), frozenset())


def field_names():
    """Every marked field's name, whatever its model."""
    return frozenset().union(*_MARKED.values()) if _MARKED else frozenset()


@sensitive_variables()
def withhold(model, values):
    """`values` (a dict of field name to value, as audit details hold them) with each marked
    field's value replaced by PATIENT_VALUE. A copy; other keys are kept as they are."""
    if not values:
        return values
    marked = fields_of(model)
    if not marked:
        return values
    return {
        key: PATIENT_VALUE if key in marked and value not in (None, "") else value
        for key, value in values.items()
    }


def may_view(user):
    """Whether `user` may see patient information: an active staff account with a laboratory role
    and the explicit grant of accounts.roles.PATIENT_CAPABILITY (to the account, while the grant
    has not ended, or to one of its groups). Superuser status, a role alone or a grant without a
    role is not enough; a client portal account sees its own organization's records through the
    portal's own rules, never through this."""
    from accounts.roles import PATIENT_CAPABILITY, ROLES, has_capability, has_role

    # has_role, not effective_roles: a group outside the laboratory's roles is no role.
    return has_role(user, *ROLES) and has_capability(user, PATIENT_CAPABILITY)


def marked_pairs():
    """Every marked field, as (model label, field name): what Security settings counts."""
    return frozenset((label, field) for label, fields in _MARKED.items() for field in fields)


def _view_of(request):
    """The view `request` reaches, or would reach: as resolved, or as the URL resolver will resolve
    its path (with the slash CommonMiddleware would add), for a request stopped before that."""
    match = getattr(request, "resolver_match", None)
    if match is not None:
        return match.func
    resolver = get_resolver(getattr(request, "urlconf", None))
    path = getattr(request, "path_info", "") or "/"
    for candidate in (path, path if path.endswith("/") else f"{path}/"):
        try:
            return resolver.resolve(candidate).func
        except Resolver404:
            continue
    return None


def _handles_any(resolver):
    """Whether any view `resolver` includes, at any depth, handles patient information."""
    for pattern in resolver.url_patterns:
        if isinstance(pattern, URLResolver):
            if _handles_any(pattern):
                return True
        elif getattr(pattern.callback, "handles_patient_information", False):
            return True
    return False


@lru_cache(maxsize=8)
def _protected_prefixes(resolver):
    """The address prefixes of the URL namespaces (an app's pages) that include a view that handles
    patient information, as patterns matching a path without its leading slash."""
    return tuple(
        re.compile(prefix)
        for prefix, included in resolver.namespace_dict.values()
        if _handles_any(included)
    )


def protects(request):
    """Whether an error report of `request` keeps to what handles_patient_information allows: the
    request reaches, or would reach, a view that wears it (or the view set its filter), or its
    address is under the pages of an app that has one (an address none of them answers, say).
    False for no request. A request whose view cannot be worked out for another reason is
    protected."""
    if request is None:
        return False
    chosen = getattr(request, "exception_reporter_filter", None)
    if isinstance(chosen, PatientInformationReporterFilter):
        return True
    try:
        if getattr(_view_of(request), "handles_patient_information", False):
            return True
        path = (getattr(request, "path_info", "") or "/").lstrip("/")
        resolver = get_resolver(getattr(request, "urlconf", None))
        return any(prefix.match(path) for prefix in _protected_prefixes(resolver))
    except Exception:  # noqa: BLE001 - an error report must not fail: protect when unsure
        return True


# What a protected request's report lists in place of its posted fields.
POSTED = "(posted fields)"


class ReporterFilter(SafeExceptionReporterFilter):
    """The project's error report filter (settings.DEFAULT_EXCEPTION_REPORTER_FILTER): Django's
    own, and for a request that handles patient information (protects) no posted value and no
    variable of any frame, the framework's own included, whatever stage the request reached. The
    request log holds no form value to begin with (core.request_logging); this covers a deployment
    that turns Django's error report or error mail on."""

    def protecting(self, request):
        return protects(request)

    def get_post_parameters(self, request):
        """For a protected request, how many values were posted, never their names or values (a
        field's name is the client's to choose)."""
        if not self.protecting(request):
            return super().get_post_parameters(request)
        try:
            count = len(request.POST)
        except Exception:  # noqa: BLE001 - an unreadable body is reported as none
            return {}
        return {POSTED: f"{count} withheld"} if count else {}

    def get_traceback_frame_variables(self, request, tb_frame):
        if not self.protecting(request):
            return super().get_traceback_frame_variables(request, tb_frame)
        return [(name, self.cleansed_substitute) for name in tb_frame.f_locals]


class PatientInformationReporterFilter(ReporterFilter):
    """The filter a view that handles patient information sets on its request
    (handles_patient_information): always protecting."""

    def protecting(self, request):
        return True


WITHHELD = "(withheld: this request handles patient information)"


class _ReportedRequest:
    """What a report of a request that handles patient information says of the request: its
    method and route pattern, never its address, query, headers, cookies or files."""

    def __init__(self, method, route):
        self.path_info = route
        self.method = method
        self.META = {"REQUEST_METHOD": method}
        self.GET = self.POST = self.FILES = self.COOKIES = {}

    def __str__(self):
        return f"{self.method} {self.path_info}"


class Reporter(ExceptionReporter):
    """The project's error report (settings.DEFAULT_EXCEPTION_REPORTER; error mail uses it too):
    Django's own, and for a request that handles patient information (protects) one that keeps to
    diagnostic metadata: the exception's class, the request's method, route pattern and request
    ID, who was signed in, and where the code failed (files, lines, functions and their source).
    The report's data holds values only, never a live traceback or exception. Withheld: the
    exception's message, its cause's and its notes (a database error can quote a stored value),
    every variable and posted value (ReporterFilter), the address and query, the headers, cookies
    and uploaded file names, a template's excerpt and the templates tried, and a Unicode error's
    excerpt."""

    def get_traceback_data(self):
        data = super().get_traceback_data()
        if not protects(self.request):
            return data
        from core.request_logging import current_request_id

        match = getattr(self.request, "resolver_match", None)
        route = f"/{match.route}" if match is not None and match.route else "(route withheld)"
        method = getattr(self.request, "method", "") or ""
        reference = getattr(self.request, "request_id", None) or current_request_id()
        for frame in data.get("frames", ()):
            # Values only: no live traceback or exception, which would hold the frames' variables.
            cause = frame.get("exc_cause")
            if cause is not None:
                frame["exc_cause"] = f"{type(cause).__name__}: {WITHHELD}"
            frame["exc_cause_explicit"] = bool(frame.get("exc_cause_explicit"))
            frame["tb"] = frame.get("tb") is not None  # the reports ask only whether there is one
        data.update(
            request=_ReportedRequest(method, route),
            request_meta={"REQUEST_METHOD": method, "REQUEST_ID": reference or "-"},
            request_COOKIES_items=[],
            request_GET_items=[],
            request_FILES_items=[],
            request_insecure_uri=route,
            unicode_hint="",
            template_info=None,
            postmortem=None,
        )
        if "exception_value" in data:
            data["exception_value"] = WITHHELD
        data.pop("exception_notes", None)
        return data


def handles_patient_information(view):
    """Decorate a view that reads or writes patient information: an error report of its request
    shows no posted value, no frame variable and nothing else the request or the error carried
    (protects: ReporterFilter and Reporter, from the request's arrival). Every view of the patients
    app wears it, and so does every view of another app that shows a patient's details. Functions
    that hold such values outside a request wear django.views.decorators.debug.sensitive_variables
    as well."""

    @wraps(view)
    def handling(request, *args, **kwargs):
        request.exception_reporter_filter = PatientInformationReporterFilter()
        request.sensitive_post_parameters = "__ALL__"
        return view(request, *args, **kwargs)

    handling.handles_patient_information = True
    return handling


@contextmanager
def marked(model, *fields):
    """Mark `fields` of `model` for the length of a `with` block (tests), then restore the marks as
    they were."""
    label = _label(model)
    before = _MARKED.get(label)
    mark(model, *fields)
    try:
        yield
    finally:
        if before is None:
            _MARKED.pop(label, None)
        else:
            _MARKED[label] = before
