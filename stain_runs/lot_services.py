"""Record, correct and remove the lots of a stain run without changing an earlier entry.

Hold the actor, then the run. Ending a run takes the same run lock last, so whether a reason is
needed is decided against the committed state. Lots never decide whether slides can be checked.
"""

from datetime import date, datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from core.audit import record_event
from core.concurrency import at_read_committed
from custody.material import valid_id

from . import lots, selectors
from .evidence import _text
from .models import LOT_NUMBER_MAX, NAME_MAX, REASON_MAX, Lot, Result
from .permissions import require_stainer

RECORDED = "stain_runs.lot_recorded"
CORRECTED = "stain_runs.lot_corrected"
REMOVED = "stain_runs.lot_removed"
CHANGED = "This lot entry was already corrected or removed. Return to the run to see it."
DUPLICATE = "This material and lot number are already recorded on this run."
UNCHANGED = "Change at least one detail, or cancel."


def _hold_run(actor, run_id):
    if not at_read_committed():
        raise ValidationError("Stain runs require READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_stainer(current)
    run = selectors.run_record(current, run_id, lock=True)
    return current, run


def _details(name, manufacturer, lot_number, expires_on):
    values = {
        "name": _text("name", name, NAME_MAX),
        "manufacturer": _text("manufacturer", manufacturer, NAME_MAX),
        "lot_number": _text("lot_number", lot_number, LOT_NUMBER_MAX),
    }
    # One spacing, so the same label typed twice traces as one lot.
    values = {field: " ".join(value.split()) for field, value in values.items()}
    if not isinstance(expires_on, date) or isinstance(expires_on, datetime):
        raise ValidationError({"expires_on": "Enter the expiry date."})
    return values | {"expires_on": expires_on}


def _replaced(run, lot_id):
    lot = lots.current().filter(run=run, pk=lot_id).first() if valid_id(lot_id) else None
    if lot is None:
        raise ValidationError(CHANGED)
    return lot


def _refuse_duplicate(run, values, *, besides=None):
    same = lots.same_lot(Lot(**values)).filter(run=run)
    if besides is not None:
        same = same.exclude(pk=besides.pk)
    if same.exists():
        raise ValidationError({"lot_number": DUPLICATE})


def _save(actor, run, action, *, replaces=None, **values):
    lot = Lot.objects.create(run=run, actor=actor, replaces=replaces, **values)
    after = {"run": run.pk}
    if replaces is not None:
        after["replaces"] = replaces.pk
    record_event(actor=actor, action=action, obj=lot, after=after)
    return lot.pk


@sensitive_variables()
@transaction.atomic
def record_lot(*, actor, run_id, name, manufacturer, lot_number, expires_on, reason=""):
    current, run = _hold_run(actor, run_id)
    values = _details(name, manufacturer, lot_number, expires_on)
    late = Result.objects.filter(run=run).exists()
    reason = _text("reason", reason, REASON_MAX, required=late)
    _refuse_duplicate(run, values)
    return _save(current, run, RECORDED, reason=reason, **values)


@sensitive_variables()
@transaction.atomic
def correct_lot(*, actor, run_id, lot_id, name, manufacturer, lot_number, expires_on, reason):
    current, run = _hold_run(actor, run_id)
    before = _replaced(run, lot_id)
    values = _details(name, manufacturer, lot_number, expires_on)
    reason = _text("reason", reason, REASON_MAX)
    if all(getattr(before, field) == value for field, value in values.items()):
        raise ValidationError(UNCHANGED)
    _refuse_duplicate(run, values, besides=before)
    return _save(current, run, CORRECTED, replaces=before, reason=reason, **values)


@sensitive_variables()
@transaction.atomic
def remove_lot(*, actor, run_id, lot_id, reason):
    current, run = _hold_run(actor, run_id)
    before = _replaced(run, lot_id)
    reason = _text("reason", reason, REASON_MAX)
    values = {
        field: getattr(before, field)
        for field in ("name", "manufacturer", "lot_number", "expires_on")
    }
    return _save(current, run, REMOVED, replaces=before, removed=True, reason=reason, **values)
