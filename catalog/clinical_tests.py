"""Changes to clinical tests and their result fields, and the versions they freeze.

Each change holds the acting account, checks its role on that reading, locks the test, rechecks
the revision the form was drawn from and records an attributed audit event in one transaction.
When what the test is changes, the change also writes the test's next ClinicalTestVersion.
Retiring or restoring a test alone writes none. Retiring or restoring a result field does, because
a version holds the active fields.

Lock order: the acting account, the test FOR UPDATE, then FOR SHARE the sections, specimen types
and units the change names or the version will hold, each list in ascending id. A change to one of
those records (catalog.services) locks that record only, so the two never deadlock.

A record chosen anew must be active. One the test or field names already stays when its other
details change. A version keeps the names its section and specimen types had when it was saved: a
rename writes no version, and the next save of the test writes one that holds the new name.
"""

import unicodedata

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from core.audit import record_event
from jobs.locks import share_lock

from . import services
from .clinical_models import (
    CHOICE_LENGTH_MAX,
    CHOICES_MAX,
    DECIMALS_MAX,
    ClinicalSection,
    ClinicalTest,
    ClinicalTestVersion,
    ResultField,
    ResultKind,
    SpecimenType,
    Unit,
    one_printed_line,
    without_joiners,
)
from .models import POSITION_MAX
from .permissions import require_catalog_keeper
from .revisions import checksum

FORMAT = "pl.clinical-test/1"
TEST_CHANGED = services.CHANGED[ClinicalTest]
FIELD_CHANGED = "This result field changed. Reload and review the current record."
TEST_RETIRED = "This clinical test is retired. Restore it before changing its result fields."
UNIT_HELD = (
    "This field has active reference intervals in its unit. Retire them before changing the unit."
)
POSITION_STEP = 10


# What a test is


def content(test):
    """The test and its active result fields, read by the caller under the test's lock."""
    section = test.section
    return {
        "format": FORMAT,
        "test": {
            "id": test.pk,
            "code": test.code,
            "name": test.name,
            "section": {"id": section.pk, "code": section.code, "name": section.name},
            "specimen_types": [
                {"id": row.pk, "code": row.code, "name": row.name, "container": row.container}
                for row in test.specimen_types.order_by("pk")
            ],
            "fields": [
                {
                    "id": row.pk,
                    "code": row.code,
                    "name": row.name,
                    "kind": row.kind,
                    "unit": row.unit
                    and {"id": row.unit.pk, "code": row.unit.code, "symbol": row.unit.symbol},
                    "decimals": row.decimals,
                    "choices": row.choices,
                    "position": row.position,
                }
                for row in test.fields.filter(is_active=True)
                .select_related("unit")
                .order_by("position", "pk")
            ],
        },
    }


def latest_version(test):
    """The test's newest version. A test has one from the change that added it."""
    return test.versions.order_by("-sequence").first()


def _freeze(test, actor, reason):
    """Write the next version when what the test is differs from its newest. Returns the newest."""
    data, latest = content(test), latest_version(test)
    if latest is not None and latest.data == data:
        return latest
    return ClinicalTestVersion.objects.create(
        test=test,
        sequence=latest.sequence + 1 if latest else 1,
        data=data,
        data_sha256=checksum(data),
        reason=reason,
        created_by=actor,
    )


def _test_state(test, version):
    """What the audit keeps of a test. Codes name the section and the specimen types: they never
    change, and the history can show them without looking anything up."""
    return {
        "code": test.code,
        "name": test.name,
        "section": test.section.code,
        "specimen_types": list(test.specimen_types.order_by("code").values_list("code", flat=True)),
        "is_active": test.is_active,
        "revision": test.revision,
        "version": version.sequence if version else None,
    }


def _field_state(field, version):
    """A retired unit and the one that replaced it can share a symbol, so the unit is kept with its
    code too. Neither ever changes."""
    return {
        "test": field.test.code,
        "code": field.code,
        "name": field.name,
        "kind": field.kind,
        "unit": f"{field.unit.symbol} ({field.unit.code})" if field.unit else None,
        "decimals": field.decimals,
        "choices": field.choices,
        "position": field.position,
        "is_active": field.is_active,
        "revision": field.revision,
        "version": version.sequence if version else None,
    }


# Locks and input


def _ids(model, records):
    if not isinstance(records, (list, tuple, set, frozenset)) and not hasattr(records, "values"):
        raise ValidationError(f"Choose entries from the {services.NOUNS[model]} list.")
    return {services._record_id(model, record) for record in records}


def _held(model, ids, name, keep=()):
    """The records with these ids as read under a shared lock, by id. Each must exist, and be
    active unless the test or field names it already (`keep`)."""
    share_lock(model, ids)
    found = model.objects.in_bulk(ids)
    if len(found) != len(ids):
        raise ValidationError({name: "Choose from the list."})
    for pk in sorted(ids):
        if not found[pk].is_active and pk not in keep:
            raise ValidationError({name: f"{found[pk].name} is retired. Choose an active one."})
    return found


def _hold_units(test, *, chosen=None, current=None):
    """The units a version of `test` will hold, and the one the change chooses. The chosen one must
    be active unless the field being changed has it already (`current`): another field that still
    uses a retired unit does not offer it again."""
    used = set(
        test.fields.filter(is_active=True, unit__isnull=False).values_list("unit_id", flat=True)
    )
    ids = used | ({chosen} if chosen is not None else set())
    return _held(Unit, ids, "unit", keep=(used - {chosen}) | {current})


def _lock_test(test_id):
    pk = services._record_id(ClinicalTest, test_id)
    return ClinicalTest.objects.select_for_update().filter(pk=pk).first()


def _given_name(value):
    name = services._text("name", value).strip()
    if name and not without_joiners(name).strip():
        raise ValidationError({"name": "Give a name that can be seen."})
    try:
        one_printed_line(without_joiners(name))
    except ValidationError as error:
        raise ValidationError({"name": error.messages}) from None
    return name


def _number(name, value, largest):
    if not services._whole(value) or not 0 <= value <= largest:
        raise ValidationError({name: f"Give a whole number from 0 to {largest}."})
    return value


def clean_choices(values):
    """The choices of a field in their order, as they will be shown: each on one line, not empty,
    and different from the others whatever its capitals."""
    if not isinstance(values, (list, tuple)) or len(values) > CHOICES_MAX:
        raise ValidationError({"choices": f"Give at most {CHOICES_MAX} choices."})
    choices, seen = [], set()
    for value in values:
        label = services._text("choices", value).strip()
        plain = without_joiners(label).strip()
        if not plain:
            raise ValidationError({"choices": "Remove the empty choice."})
        if len(label) > CHOICE_LENGTH_MAX:
            raise ValidationError(
                {"choices": f"Use at most {CHOICE_LENGTH_MAX} characters for each choice."}
            )
        try:
            one_printed_line(plain)
        except ValidationError as error:
            raise ValidationError({"choices": error.messages}) from None
        key = unicodedata.normalize("NFC", plain).casefold()
        if key in seen:
            raise ValidationError({"choices": f"{label} is on the list more than once."})
        seen.add(key)
        choices.append(label)
    return choices


def check_kind(field):
    """Say beside each field what its result type needs or does not take. The database checks the
    same (resultfield_kind_details)."""
    errors = {}
    if field.kind == ResultKind.NUMERIC:
        if field.decimals is None:
            errors["decimals"] = "Give the decimal places a number is reported with."
        elif field.decimals > DECIMALS_MAX:
            errors["decimals"] = f"Give a whole number from 0 to {DECIMALS_MAX}."
    else:
        if field.unit_id is not None:
            errors["unit"] = "Only a number has a unit."
        if field.decimals is not None:
            errors["decimals"] = "Only a number has decimal places."
    if field.kind == ResultKind.CHOICE and not field.choices:
        errors["choices"] = "Give at least one choice."
    if field.kind != ResultKind.CHOICE and field.choices:
        errors["choices"] = "Only a choice from a list has choices."
    if errors:
        raise ValidationError(errors)


# Tests


@transaction.atomic
def create_test(*, actor, code, name, section, specimen_types, reason=""):
    """Add a test with its first version. Its result fields are added one at a time."""
    actor = services._held_keeper(actor)
    reason = services._optional_reason(reason)
    section_id = services._record_id(ClinicalSection, section)
    type_ids = _ids(SpecimenType, specimen_types)
    if not type_ids:
        raise ValidationError({"specimen_types": "Choose at least one specimen type."})
    section = _held(ClinicalSection, {section_id}, "section")[section_id]
    types = _held(SpecimenType, type_ids, "specimen_types")
    test = ClinicalTest(
        code=services.normalise_code(services._text("code", code)),
        name=_given_name(name),
        section=section,
    )
    test.full_clean()
    services._save_unique(test)
    test.specimen_types.set(types.values())
    version = _freeze(test, actor, reason)
    record_event(
        actor=actor,
        action="clinicaltest.created",
        obj=test,
        after=_test_state(test, version),
        reason=reason,
    )
    return test


@transaction.atomic
def update_test(*, actor, test_id, expected_revision, reason, **data):
    """Change a test's name, section, specimen types or status. Its code never changes."""
    require_catalog_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = services._reason(reason)
    expected_revision = services._expected_revision(expected_revision)
    unknown = set(data) - {"name", "section", "specimen_types", "is_active"}
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    actor = services._held_keeper(actor)
    test = _lock_test(test_id)
    if test is None or test.revision != expected_revision:
        raise ValidationError(TEST_CHANGED)
    before = _test_state(test, latest_version(test))
    current_types = set(test.specimen_types.values_list("pk", flat=True))
    section_id, type_ids = test.section_id, current_types
    if "section" in data:
        section_id = services._record_id(ClinicalSection, data["section"])
    if "specimen_types" in data:
        type_ids = _ids(SpecimenType, data["specimen_types"])
        if not type_ids:
            raise ValidationError({"specimen_types": "Choose at least one specimen type."})
    test.section = _held(ClinicalSection, {section_id}, "section", keep={test.section_id})[
        section_id
    ]
    types = _held(SpecimenType, type_ids, "specimen_types", keep=current_types)
    _hold_units(test)
    if "name" in data:
        test.name = _given_name(data["name"])
    if "is_active" in data:
        test.is_active = services._flag(data["is_active"], "is_active")
    test.full_clean()
    test.revision += 1
    services._save_unique(test)
    test.specimen_types.set(types.values())
    changed = {
        name
        for name, value in _test_state(test, None).items()
        if name not in ("revision", "version") and value != before[name]
    }
    if changed == {"is_active"}:
        version = latest_version(test)
    else:
        version = _freeze(test, actor, reason)
        if not changed and version.sequence == before["version"]:
            raise ValidationError(services.NO_CHANGE)
    record_event(
        actor=actor,
        action="clinicaltest.updated",
        obj=test,
        before=before,
        after=_test_state(test, version),
        reason=reason,
    )
    return test


# Result fields


def next_position(test):
    """Where a new field goes unless someone says otherwise: after the test's last."""
    last = test.fields.aggregate(last=Max("position"))["last"]
    return min((last or 0) + POSITION_STEP, POSITION_MAX)


def _open_test(test_id):
    """The test locked for a change to its fields, with its section and specimen types held."""
    test = _lock_test(test_id)
    if test is None:
        raise ValidationError("Choose a clinical test from the list.")
    if not test.is_active:
        raise ValidationError(TEST_RETIRED)
    share_lock(ClinicalSection, [test.section_id])
    share_lock(SpecimenType, test.specimen_types.values_list("pk", flat=True))
    return test


def _save_field(field):
    check_kind(field)
    field.full_clean()
    services._save_unique(field)


@transaction.atomic
def add_field(
    *,
    actor,
    test_id,
    code,
    name,
    kind,
    unit=None,
    decimals=None,
    choices=(),
    position=None,
    reason="",
):
    """Add a result field to an active test and write the test's next version."""
    actor = services._held_keeper(actor)
    reason = services._optional_reason(reason)
    test = _open_test(test_id)
    unit_id = services._record_id(Unit, unit) if unit is not None else None
    units = _hold_units(test, chosen=unit_id)
    field = ResultField(
        test=test,
        code=services.normalise_code(services._text("code", code)),
        name=_given_name(name),
        kind=services._text("kind", kind),
        unit=units.get(unit_id),
        decimals=None if decimals is None else _number("decimals", decimals, DECIMALS_MAX),
        choices=clean_choices(choices),
        position=next_position(test)
        if position is None
        else _number("position", position, POSITION_MAX),
    )
    _save_field(field)
    version = _freeze(test, actor, reason)
    record_event(
        actor=actor,
        action="resultfield.created",
        obj=field,
        after=_field_state(field, version),
        reason=reason,
    )
    return field


@transaction.atomic
def update_field(*, actor, field_id, expected_revision, reason, **data):
    """Change a field's name, unit, decimal places, choices, order or status. Its test, code and
    result type never change. The test's next version is written unless the field is and stays
    retired, which changes nothing a version holds."""
    require_catalog_keeper(actor)
    reason = services._reason(reason)
    expected_revision = services._expected_revision(expected_revision)
    unknown = set(data) - {"name", "unit", "decimals", "choices", "position", "is_active"}
    if unknown:
        raise TypeError(f"Unexpected fields: {', '.join(sorted(unknown))}")
    pk = field_id.pk if isinstance(field_id, ResultField) else field_id
    if not services._revision_id(pk):
        raise ValidationError(FIELD_CHANGED)
    actor = services._held_keeper(actor)
    # A field never moves to another test, so this unlocked reading names the test to lock.
    test_id = ResultField.objects.filter(pk=pk).values_list("test_id", flat=True).first()
    if test_id is None:
        raise ValidationError(FIELD_CHANGED)
    test = _open_test(test_id)
    field = ResultField.objects.select_for_update().get(pk=pk)
    if field.revision != expected_revision:
        raise ValidationError(FIELD_CHANGED)
    field.test = test
    before = _field_state(field, latest_version(test))
    unit_id = field.unit_id
    if "unit" in data:
        unit_id = services._record_id(Unit, data["unit"]) if data["unit"] is not None else None
    # An interval is added or retired under the test's lock too (catalog.reference_intervals).
    if unit_id != field.unit_id and field.reference_intervals.filter(is_active=True).exists():
        raise ValidationError({"unit": UNIT_HELD})
    field.unit = _hold_units(test, chosen=unit_id, current=field.unit_id).get(unit_id)
    if "name" in data:
        field.name = _given_name(data["name"])
    if "decimals" in data:
        decimals = data["decimals"]
        field.decimals = None if decimals is None else _number("decimals", decimals, DECIMALS_MAX)
    if "choices" in data:
        field.choices = clean_choices(data["choices"])
    if "position" in data:
        field.position = _number("position", data["position"], POSITION_MAX)
    if "is_active" in data:
        field.is_active = services._flag(data["is_active"], "is_active")
    if _field_state(field, None) == {**before, "version": None}:
        raise ValidationError(services.NO_CHANGE)
    field.revision += 1
    _save_field(field)
    version = _freeze(test, actor, reason)
    record_event(
        actor=actor,
        action="resultfield.updated",
        obj=field,
        before=before,
        after=_field_state(field, version),
        reason=reason,
    )
    return field
