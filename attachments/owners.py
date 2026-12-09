"""The kinds of record files can be attached to, and who may read and attach them.

A feature app registers each model whose records carry files, once, from its AppConfig.ready():

    owners.register(
        "submissions.submission",
        readable=staff_or_portal_submissions,   # (user) -> queryset of the records it may open
        attachable=may_add_files,               # (user, record) -> bool
        page_url=submission_page,               # (record, user) -> the record's page
    )

`readable` supplies the record scope for a download. A kind returning
a projected row can supply display_name(row) for its file breadcrumb. A kind registered with
patient_information=True also requires patient-information access and the session's reveal
confirmation. Only a supervisor can download a withdrawn file.
"""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class OwnerKind:
    label: str
    readable: Callable
    attachable: Callable
    page_url: Callable
    patient_information: bool = False
    display_name: Callable = str


OWNERS = {}


def register(label, *, readable, attachable, page_url, patient_information=False, display_name=str):
    """Register `label` (a model label in lower case, "app.model") as a kind of record that carries
    files. Registering the same label again replaces it (tests do)."""
    OWNERS[label] = OwnerKind(
        label, readable, attachable, page_url, patient_information, display_name
    )


def unregister(label):
    OWNERS.pop(label, None)


def kind_of(label):
    """The registered kind for `label`, or LookupError."""
    try:
        return OWNERS[label]
    except KeyError as error:
        raise LookupError(f"No attachment owner {label!r} is registered.") from error


def label_of(record):
    return record._meta.label_lower
