"""The starter reference lists `setup_lab` loads: a small set of case types, procedures,
fixatives, priorities and sex values that the laboratory then edits, adds to and retires.

Loaded by code, each record in its own savepoint: a code that exists already is left exactly as it
is (the laboratory may have renamed or retired it), and a record the laboratory's own lists would
refuse (an active record of the same name, a prefix already used) is left out and counted. The
default priority and the unknown sex value are marked only while nothing in their list is marked.
Nothing here is a demonstration value: these are ordinary names a laboratory would use.
"""

from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.audit import record_event, snapshot

from .models import CaseKind, CaseType, Fixative, Priority, Procedure, SexValue
from .services import LIST_LOCKS, MARKS, hold_list

# (code, name, kind, prefix)
CASE_TYPES = (
    ("SURG", "Surgical pathology", CaseKind.SURGICAL, "S"),
    ("GYN", "Gynecologic cytology", CaseKind.GYN_CYTOLOGY, "G"),
    ("NONGYN", "Non-gynecologic cytology", CaseKind.NONGYN_CYTOLOGY, "N"),
    ("CONSULT", "Consultation", CaseKind.CONSULTATION, "C"),
)
# (code, name)
PROCEDURES = (
    ("PUNCH", "Punch biopsy"),
    ("EXC", "Excision"),
    ("RESECT", "Resection"),
    ("CORE", "Core biopsy"),
    ("FNA", "Fine-needle aspiration"),
)
FIXATIVES = (
    ("NBF", "10% neutral buffered formalin"),
    ("FRESH", "Fresh (no fixative)"),
    ("ETOH", "95% ethanol"),
    ("LBC", "Liquid-based cytology preservative"),
)
# (code, name, position, marked). The queues work a lower position first, so the most urgent
# comes first and the default, Routine, last.
PRIORITIES = (
    ("STAT", "STAT", 10, False),
    ("RUSH", "Rush", 20, False),
    ("ROUTINE", "Routine", 30, True),
)
# HL7 v2 table 0001 (Administrative Sex) codes, so a later message needs no map for them.
SEX_VALUES = (
    ("F", "Female", 10, False),
    ("M", "Male", 20, False),
    ("O", "Other", 30, False),
    ("U", "Unknown", 90, True),
)


@dataclass
class StarterResult:
    added: list = field(default_factory=list)  # (model, code)
    left_out: list = field(default_factory=list)  # (model, code, why)

    def added_messages(self):
        return [f"Loaded {len(self.added)} starter reference list records."] if self.added else []

    def left_out_messages(self):
        return [
            f"Left out the starter {model._meta.verbose_name} {code}: {why}"
            for model, code, why in self.left_out
        ]


def _rows():
    for code, name, kind, prefix in CASE_TYPES:
        yield CaseType, {"code": code, "name": name, "kind": kind, "prefix": prefix}
    for code, name in PROCEDURES:
        yield Procedure, {"code": code, "name": name}
    for code, name in FIXATIVES:
        yield Fixative, {"code": code, "name": name}
    for code, name, position, marked in PRIORITIES:
        yield Priority, {"code": code, "name": name, "position": position, "is_default": marked}
    for code, name, position, marked in SEX_VALUES:
        yield SexValue, {"code": code, "name": name, "position": position, "means_unknown": marked}


def _candidates():
    """The starter records whose code is free, as the load would add them: the mark is dropped
    from a record whose list has a marked record already."""
    for model, values in _rows():
        if model.objects.filter(code=values["code"]).exists():
            continue
        if model in MARKS:
            mark = MARKS[model][0]
            if values[mark] and model.objects.filter(**{mark: True}).exists():
                values = {**values, mark: False}
        yield model, model(**values)


def _refusal(obj):
    """Why the laboratory's lists refuse `obj` (an active record of the same name, a prefix in
    use), as messages; None when they accept it."""
    try:
        obj.full_clean()
    except ValidationError as exc:
        return "; ".join(exc.messages)
    return None


@transaction.atomic
def load_starter(*, actor, reason):
    """Add each starter record whose code is not taken yet, attributed to `actor` (an existing
    account) with `reason`. Returns a StarterResult."""
    result = StarterResult()
    for model in LIST_LOCKS:
        hold_list(model)  # no mark moves while the starter decides whether to mark
    for model, obj in _candidates():
        why = _refusal(obj)
        if why is None:
            try:
                with transaction.atomic():
                    obj.save()
                    record_event(
                        actor=actor,
                        action=f"{model._meta.model_name}.created",
                        obj=obj,
                        after=snapshot(obj),
                        reason=reason,
                    )
            except IntegrityError as exc:  # taken meanwhile by a change that did not wait
                why = str(exc).splitlines()[0]
        if why is None:
            result.added.append((model, obj.code))
        else:
            result.left_out.append((model, obj.code, why))
    return result


def load_for_setup(*, actor, reason):
    """setup_lab's call (accounts.setup.register_starter): what was added and left out."""
    result = load_starter(actor=actor, reason=reason)
    return result.added_messages(), result.left_out_messages()


def missing_starter():
    """Whether a load would add something: a starter record whose code is free and that the
    laboratory's lists accept. A record they refuse is not pending, so setup_lab does not ask for
    an administrator to load what would be left out again."""
    return any(_refusal(obj) is None for _model, obj in _candidates())
