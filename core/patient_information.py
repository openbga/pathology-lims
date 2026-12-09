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
  (core.request_logging, accounts.sessions), so no mark is needed there.

Shown to staff only with the capability accounts.roles.PATIENT_CAPABILITY, each view recorded
(core.access), and revealed one at a time where the laboratory asks (core.reveal_confirmation).
The frame marks no field: it holds no patient record yet. Tests mark one for the length of a test
with `marked`.
"""

from contextlib import contextmanager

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
    from accounts.roles import PATIENT_CAPABILITY, effective_roles, has_capability

    return bool(effective_roles(user)) and has_capability(user, PATIENT_CAPABILITY)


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
