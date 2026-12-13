"""The kinds of record files can be attached to, and who may read and attach them.

A feature app registers each model whose records carry files, once, from its AppConfig.ready():

    owners.register(
        "submissions.submission",
        readable=staff_or_portal_submissions,   # (user) -> queryset of the records it may open
        attachable=may_add_files,               # (user, record) -> bool
        page_url=submission_page,               # (record, user) -> the record's page
        changeable=open_for_files,              # optional: (record id) -> None, or refuses
    )

`changeable`, when given, decides whether the record's files may change at all, whoever asks:
called inside the writer's transaction before a file is added (after `attachable`) and before one
is withdrawn, it raises ValidationError to refuse (cases: a closed case takes no file and gives none
up), taking whatever lock it decides under first.

A kind whose withdrawal depends on what was shown can register
`check_withdrawal(actor, attachment, shown)`. It runs after the owner's locks and the selected
file lock, with access checked. It must refuse missing or stale evidence.

`readable` supplies the record scope for a download. A kind returning
a projected row can supply display_name(row) for its file breadcrumb. A kind registered with
patient_information=True also requires patient-information access and the session's reveal
confirmation. Only a supervisor can download a withdrawn file.

For protected originals register `private_read(attachment)`. Only the confirmed download
calls it, holding the account and file. It must verify the bytes and return them with the
patient key as recorded. These owners have their own withdrawal workflow, no generic raw
file reads, and no file details or reasons in attachment audit payloads.

Patient-information access is "Can view patient information" (core.patient_information.may_view)
unless the kind gives `patient_grant(user, owner_id, locked)`: what lets `user` see the patient
information of that record, a truthy grant or None, decided from the page's reading or, with
`locked`, inside the download's transaction with the account held (cases registers emergency
access this way). A grant that is an emergency access use (it has a `pk`, and with `locked` the
`decided_at` of its decision) marks the download's access record with it, dated by that
decision. Withdrawing a file always needs the capability: emergency access changes nothing.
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
    patient_grant: Callable | None = None
    changeable: Callable | None = None
    check_withdrawal: Callable | None = None
    private_read: Callable | None = None


OWNERS = {}


def register(
    label,
    *,
    readable,
    attachable,
    page_url,
    patient_information=False,
    display_name=str,
    patient_grant=None,
    changeable=None,
    check_withdrawal=None,
    private_read=None,
):
    """Register `label` (a model label in lower case, "app.model") as a kind of record that carries
    files. Registering the same label again replaces it (tests do)."""
    if private_read is not None and not (patient_information and check_withdrawal):
        raise ValueError("Private files need patient protection and withdrawal review.")
    OWNERS[label] = OwnerKind(
        label,
        readable,
        attachable,
        page_url,
        patient_information,
        display_name,
        patient_grant,
        changeable,
        check_withdrawal,
        private_read,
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
