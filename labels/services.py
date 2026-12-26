"""Change label stock or issue one case's labels in a single audited transaction.

Hold the acting account, then the layout of this kind, then (only for a named label) the
confirmation rule and the patient FOR SHARE. The case and parts follow in cases.services
order. Every change to a block or slide and every competing issue takes this case's update
lock first. Rebuild the choices, including the issue counts, after the wait. Keep these locks
through rendering so that a failed PDF issues nothing and a successful one uses just this
reading. Only core.access records a successful patient read, with the response.
"""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.models import Case
from cases.services import lock_case_parts
from core import access, pdf, reveal_confirmation
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from core.models import AccessKind
from jobs.locks import share_lock
from patients.models import Patient
from patients.permissions import require_viewer

from . import render, selectors
from .models import LabelIssue, LabelKind, LabelLayout
from .permissions import require_manager, require_printer

LAYOUT_SAVED = "labels.layout_saved"
ISSUED = "labels.issued"
REPRINTED = "labels.reprinted"
STALE = "The labels changed. Check the current items and print counts before printing again."
LAYOUT_CHANGED = "This label layout changed. Reload the page and check the current settings."
# An append-only layout has no mutable row to lock, including before its first revision.
# Separate from the other advisory gates, one key per kind, shared by concurrent print jobs.
LAYOUT_LOCK = 19608


class ConfirmationRequired(Exception):
    """The view should ask the person to confirm before any patient name is read."""


def _hold(actor):
    if not at_read_committed():
        raise ValidationError("Labels require READ COMMITTED isolation.")
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied
    return current


def _locked_layout(current, kind, expected_revision, *, shared):
    selectors.check_kind(kind)
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}(%s, %s)", [LAYOUT_LOCK, LabelKind.values.index(kind)])
    layout = selectors.current_layout(current, kind)
    if type(expected_revision) is not int or expected_revision != layout.revision:
        raise ValidationError(LAYOUT_CHANGED, code="layout_changed")
    return layout


def _reason(value, *, required):
    if not isinstance(value, str) or "\x00" in value or len(value.strip()) > 1000:
        raise ValidationError({"reason": "Give a reason of up to 1,000 characters."})
    if required and not value.strip():
        raise ValidationError({"reason": "Give a reason."})
    return value.strip()


@transaction.atomic
def save_layout(
    *,
    actor,
    kind,
    expected_revision,
    width_mm,
    height_mm,
    barcode,
    include_name,
    reason,
    _demonstration=False,
):
    """Save a new revision, including for the first layout (expected_revision=0)."""
    current = _hold(actor)
    require_manager(current)
    previous = _locked_layout(current, kind, expected_revision, shared=False)
    for field, value in (("width_mm", width_mm), ("height_mm", height_mm)):
        if not isinstance(value, Decimal) or not value.is_finite():
            raise ValidationError({field: "Give the measurement in millimeters."})
    if type(include_name) is not bool:
        raise ValidationError({"include_name": "Choose whether to print the patient's name."})
    new = LabelLayout(
        kind=kind,
        revision=previous.revision + 1,
        actor=current,
        width_mm=width_mm,
        height_mm=height_mm,
        barcode=barcode,
        include_name=include_name,
        reason=_reason(reason, required=True),
        is_demonstration=_demonstration,
    )
    new.full_clean()
    if all(
        getattr(previous, field) == getattr(new, field)
        for field in ("barcode", "width_mm", "height_mm", "include_name")
    ):
        raise ValidationError("No layout settings changed.")
    render.check_stock(new)
    new.save()
    record_event(
        actor=current,
        action=LAYOUT_SAVED,
        obj=new,
        before=snapshot(previous) if previous.pk else {},
        after=snapshot(new),
        reason=new.reason,
    )
    return new


def _selection(tokens):
    if not isinstance(tokens, (list, tuple)) or not tokens:
        raise ValidationError("Choose at least one item to label.")
    if any(not isinstance(token, str) or len(token) != 64 for token in tokens):
        raise ValidationError(STALE)
    selected = set(tokens)
    if len(selected) != len(tokens):
        raise ValidationError("Choose each item only once.")
    return selected


def _locked_case(current, case_id, layout):
    try:
        if layout.include_name:
            before = selectors.case_for_labels(current, case_id)
            share_lock(Patient, [before["patient_id"]])
        lock_case_parts(actor=current, case_id=case_id, clinical=True)
        case, items = selectors.case_items(current, case_id, layout)
    except Case.DoesNotExist as exc:
        raise ValidationError("This case is no longer open.") from exc
    except ValidationError as exc:
        if "case" in getattr(exc, "error_dict", {}):
            raise ValidationError("This case is unavailable.") from exc
        raise
    if layout.include_name and case != before:
        raise ValidationError(STALE)
    return case, items


@sensitive_variables()
def _name(patient_id):
    names = Patient.objects.values_list("family_name", "given_names").get(pk=patient_id)
    name = ", ".join(value for value in names if value)
    if not name:
        raise ValidationError("This layout requires a patient name, but none is recorded.")
    return name


def _record(current, layout, case_id, items, reason):
    issued_at = timezone.now()
    target = selectors.TARGET[layout.kind]
    for item in items:
        issue = LabelIssue.objects.create(
            layout=layout,
            identifier=item.identifier,
            ordinal=item.issued + 1,
            pages=item.pages,
            actor=current,
            issued_at=issued_at,
            reason=reason if item.issued else "",
            **{f"{target}_id": item.pk},
        )
        record_event(
            actor=current,
            action=REPRINTED if item.issued else ISSUED,
            obj=issue,
            after={
                "case": case_id,
                target: item.pk,
                "identifier": item.identifier,
                "layout": layout.pk,
                "revision": layout.revision,
                "kind": layout.kind,
                "ordinal": issue.ordinal,
                "pages": issue.pages,
                "include_name": layout.include_name,
            },
            reason=issue.reason,
        )


@sensitive_variables()
@transaction.atomic
def issue_labels(*, request, case_id, kind, expected_revision, tokens, reason=""):
    """Return one printable PDF. The request identifies the actor, session and access record."""
    current = _hold(request.user)
    require_printer(current)
    layout = _locked_layout(current, kind, expected_revision, shared=True)
    if not layout.pk:
        raise ValidationError("Ask a supervisor to set the layout for these labels.")
    if layout.include_name:
        require_viewer(current)
        if not reveal_confirmation.may_reveal(request):
            raise ConfirmationRequired
    selected = _selection(tokens)
    case, available = _locked_case(current, case_id, layout)
    items = [item for item in available if item.token in selected]
    if len(items) != len(selected):
        raise ValidationError(STALE, code="stale")
    reason = _reason(reason, required=any(item.issued for item in items))
    render.check_count(items)
    try:
        if pdf.renderer_error() is not None:
            raise pdf.RenderError(pdf.NOT_AVAILABLE)
        data = render.render_pdf(
            layout,
            items,
            patient_name=_name(case["patient_id"]) if layout.include_name else "",
            demonstration=case["is_demonstration"] or case["patient__is_demonstration"],
        )
    except pdf.UnprintableText as exc:
        fields = ", ".join(exc.fields)
        raise ValidationError(f"The label PDF cannot print a character in {fields}.") from None
    except pdf.RenderError:
        raise ValidationError("The label PDF could not be made. Tell your administrator.") from None
    _record(current, layout, case_id, items, reason)
    if layout.include_name:
        access.note(request, AccessKind.REVEALED, target=Patient(pk=case["patient_id"]))
    return data
