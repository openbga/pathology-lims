"""Submitting an order from the client portal.

Locks, in the order of cases.services: the acting account (with its portal access), the form's
submission, the sex value, then the organization, site, clinician and the clinician's links. The
right to order is read again under them, so an access, clinician or site withdrawn first refuses
the order and one withdrawn later waits for it. The request number is taken last.
"""

import datetime
import unicodedata
import uuid
from collections.abc import Mapping

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.days import laboratory_date, wall_time
from cases.models import Laterality
from catalog.models import SexValue
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation
from clients.permissions import require_client
from core.audit import record_event
from core.concurrency import at_read_committed
from core.numbering import next_number
from core.pdf import UnprintableText, check_printable
from jobs.locks import share_lock
from patients.ages import OLDEST_YEARS, years_before

from .models import (
    MAX_SPECIMENS,
    SOURCE_LIMIT,
    PortalOrder,
    PortalOrderCounter,
    format_number,
)
from .rights import ordering_right, orders_for

SUBMISSION_LOCK = 19631
MOST_CONTAINERS = 999
TEXT_FIELDS = (
    "family_name",
    "given_names",
    "patient_identifier",
    "submitter_reference",
    "requested_examination",
    "clinical_history",
    "clinical_diagnosis",
    "diagnosis_codes",
)
DETAIL_FIELDS = (*TEXT_FIELDS, "birth_date", "sex", "collected_on", "collected_time")
NO_RIGHT = "This account may not submit orders."
UNPRINTABLE = "Remove characters the requisition cannot print."
OTHER_DETAILS = (
    "This form was already submitted as {number}, with other details. That order is unchanged. "
    "Open a new order to submit these details."
)


class SpecimenError(ValidationError):
    """A refusal of one specimen: its place in the list, from 0, and the field errors."""

    def __init__(self, index, errors):
        super().__init__(errors)
        self.index = index
        self.error = ValidationError(errors)


def _composed(text):
    return unicodedata.normalize("NFC", text)


def _typed(details):
    if set(details) - set(DETAIL_FIELDS):
        raise TypeError("Unknown order details.")
    typed = {}
    for name in TEXT_FIELDS:
        value = details.get(name) or ""
        if not isinstance(value, str):
            raise ValidationError({name: "Give this as text."})
        typed[name] = value.strip()
        # A model's own checks do not limit the length of a TextField.
        limit = PortalOrder._meta.get_field(name).max_length
        if len(typed[name]) > limit:
            raise ValidationError({name: f"Use at most {limit} characters."})
    for name, kind in (
        ("birth_date", datetime.date),
        ("collected_on", datetime.date),
        ("collected_time", datetime.time),
    ):
        value = details.get(name)
        if value is not None and type(value) is not kind:
            raise ValidationError({name: "Check this value."})
        typed[name] = value
    sex = details.get("sex")
    if type(sex) is not int:
        raise ValidationError({"sex": "Choose a value from the list."})
    typed["sex_id"] = sex
    return typed


def _specimens(rows):
    rows = list(rows)
    if not 1 <= len(rows) <= MAX_SPECIMENS:
        raise ValidationError(f"List from 1 to {MAX_SPECIMENS} specimens.")
    listed = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping) or set(row) != {"source", "laterality", "containers"}:
            raise TypeError("A specimen has a source, a laterality and a number of containers.")
        source, side, containers = row["source"], row["laterality"], row["containers"]
        errors = {}
        source = source.strip() if isinstance(source, str) else ""
        if not source:
            errors["source"] = "Give the specimen's source."
        elif len(source) > SOURCE_LIMIT:
            errors["source"] = f"Use at most {SOURCE_LIMIT} characters."
        else:
            try:
                check_printable([("source", _composed(source))])
            except UnprintableText:
                errors["source"] = UNPRINTABLE
        if side not in ("", *Laterality.values):
            errors["laterality"] = "Choose a side from the list."
        if type(containers) is not int or not 1 <= containers <= MOST_CONTAINERS:
            errors["containers"] = f"Give from 1 to {MOST_CONTAINERS} containers."
        if errors:
            raise SpecimenError(index, errors)
        listed.append({"source": source, "laterality": side, "containers": containers})
    return listed


@sensitive_variables()
def _check(order, errors):
    """The fields' own checks, the dates by the laboratory's clock, and what the requisition
    prints."""
    now = timezone.now()
    today = laboratory_date(now)
    if order.collected_on is None:
        errors["collected_on"] = "Give the collection date."
    elif order.collected_on < years_before(today, OLDEST_YEARS):
        errors["collected_on"] = "The collection date is too long ago. Check it."
    elif order.collected_on > today:
        errors["collected_on"] = "The collection date is in the future."
    elif order.collected_time is not None:
        try:
            collected = wall_time(
                datetime.datetime.combine(order.collected_on, order.collected_time)
            )
        except ValueError, OverflowError:
            errors["collected_time"] = "Check the collection time in the laboratory's time zone."
        else:
            if collected > now:
                errors["collected_time"] = "The collection time is in the future."
    if order.birth_date is not None:
        if order.birth_date > min(today, order.collected_on or today):
            errors["birth_date"] = "The date of birth is after the collection date."
        elif order.birth_date < years_before(today, OLDEST_YEARS):
            errors["birth_date"] = (
                f"The date of birth is more than {OLDEST_YEARS} years ago. Check it."
            )
    elif not order.patient_identifier:
        errors["birth_date"] = (
            "Give the date of birth. If it is not known, give your patient number instead."
        )
    try:
        order.full_clean(
            exclude=[
                "number",
                "client",
                "site",
                "ordering_clinician",
                "sex",
                "submitted_by",
                "specimens",
                *errors,
            ],
            validate_constraints=False,
        )
    except ValidationError as exc:
        for name, messages in exc.message_dict.items():
            errors.setdefault(name, messages)
    try:
        check_printable((name, _composed(getattr(order, name))) for name in TEXT_FIELDS)
    except UnprintableText as exc:
        for name in exc.fields:
            errors.setdefault(name, UNPRINTABLE)
    try:
        check_printable(
            ("directory", _composed(value))
            for value in (
                order.client_name,
                order.site_name,
                order.client_address,
                order.client_phone,
                order.clinician_name,
                order.clinician_phone,
                order.sex_name,
            )
        )
    except UnprintableText:
        errors.setdefault(
            "__all__",
            "The requisition cannot print your organization's details as the laboratory has them "
            "on file. Contact the laboratory.",
        )


def _address(client, site):
    """The site's address, or the organization's when the site has none on file."""
    lines = Client.address_lines.fget(site) if site is not None else []  # the same fields
    return "\n".join(lines or client.address_lines)


@sensitive_variables()
def _retried(right, held, previous, typed, listed):
    """The order a repeated form already submitted, when it says the same."""
    if previous.submitted_by_id != held.pk or not orders_for(right).filter(pk=previous.pk).exists():
        raise ValidationError("This order form is no longer available. Open a new order.")
    same = previous.specimens == listed and all(
        getattr(previous, name) == value for name, value in typed.items()
    )
    if not same:
        raise ValidationError(OTHER_DETAILS.format(number=previous.number))
    return previous


@sensitive_variables()
@transaction.atomic
def submit_order(*, actor, submission_id, site, specimens, demonstration=False, **details):
    """Submit an order as the portal account `actor`, for the clinician its access names, from
    `site` (its id, or None where the account may order without one). `specimens` is a list of
    {"source", "laterality", "containers"} and `details` are DETAIL_FIELDS, `sex` a SexValue's id.
    Returns (order, created): the same form sent again returns the order it made. Audited as
    `portal_order.submitted` with ids and counts, never what identifies the patient."""
    require_client(actor)
    if not at_read_committed():
        raise RuntimeError("An order is submitted at READ COMMITTED.")
    if not isinstance(submission_id, uuid.UUID):
        raise ValidationError("This order form is no longer available. Open a new order.")
    typed = _typed(details)
    listed = _specimens(specimens)
    held = hold_actor(actor)
    require_client(held)
    right = ordering_right(held)
    if right is None:
        raise PermissionDenied(NO_RIGHT)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [SUBMISSION_LOCK, submission_id.int % 2**31]
        )
    share_lock(SexValue, [typed["sex_id"]])
    share_lock(Client, [held.client_id])
    share_lock(ClientSite, [site])
    share_lock(Clinician, [right.clinician.pk])
    share_lock(
        ClinicianAffiliation,
        ClinicianAffiliation.objects.filter(
            clinician_id=right.clinician.pk, client_id=held.client_id
        ).values_list("pk", flat=True),
    )
    right = ordering_right(held)
    if right is None:
        raise PermissionDenied(NO_RIGHT)
    typed["site_id"] = site
    previous = PortalOrder.objects.filter(submission_id=submission_id).first()
    if previous is not None:
        return _retried(right, held, previous, typed, listed), False

    errors = {}
    place = right.sites.filter(pk=site).first() if site is not None else None
    if site is None and not right.without_site:
        errors["site"] = "Choose the site the specimens come from."
    elif site is not None and place is None:
        errors["site"] = "Choose a site this account may order from."
    sex = SexValue.objects.filter(pk=typed["sex_id"], is_active=True).first()
    if sex is None:
        errors["sex"] = "Choose a value from the list."
    client = Client.objects.get(pk=held.client_id)
    order = PortalOrder(
        submission_id=submission_id,
        client=client,
        ordering_clinician=right.clinician,
        client_name=client.name,
        site_name=place.name if place else "",
        client_address=_address(client, place),
        client_phone=(place.phone if place else "") or client.phone,
        clinician_name=right.clinician.display_name,
        clinician_phone=right.clinician.phone,
        sex_name=sex.name if sex else "",
        specimens=listed,
        submitted_by=held,
        is_demonstration=demonstration,
        **typed,
    )
    _check(order, errors)
    if errors:
        raise ValidationError(errors)
    order.number = format_number(next_number(PortalOrderCounter))
    order.save(force_insert=True)
    record_event(
        actor=held,
        action="portal_order.submitted",
        obj=order,
        after={
            "number": order.number,
            "client": order.client_id,
            "site": order.site_id,
            "ordering_clinician": order.ordering_clinician_id,
            "specimens": len(listed),
        },
    )
    return order, True
