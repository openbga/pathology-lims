"""Present the consultation branch of the ordinary accession form."""

from django.core.exceptions import ValidationError

from cases.forms import PARTS_PREFIX, quiet_formset
from cases.models import designator_for
from cases.services import PartError
from clients.models import Client
from core.concurrency import one_reading

from . import intake, selectors
from .forms import (
    GROUPS_PREFIX,
    ITEMS_PREFIX,
    MAX_GROUPS,
    MAX_ITEMS,
    Groups,
    Items,
    receipt_matches,
    sign_receipt,
)
from .models import ReceiptKind


def has_branch_entries(data, outside):
    """A type switch needs explicit consent when it would discard an entered row."""
    prefixes = (GROUPS_PREFIX, ITEMS_PREFIX) if outside else (PARTS_PREFIX,)
    defaults = {
        "containers": "1",
        "part_sequence": "1",
    }
    for key, value in data.items():
        if not key.startswith(tuple(f"{prefix}-" for prefix in prefixes)):
            continue
        if not value or key.endswith(
            ("-TOTAL_FORMS", "-INITIAL_FORMS", "-MIN_NUM_FORMS", "-MAX_NUM_FORMS")
        ):
            continue
        name = key.rsplit("-", 1)[-1]
        if value != defaults.get(name):
            return True
    return outside and any(data.get(key) for key in ("diagnosis", "location_revision"))


def clear_review(data):
    for name in ("receipt_shown", "party_shown", "confirm_receipt"):
        data.pop(name, None)


def redraw_rows(data):
    """Add or remove a row without validating another part of the receipt."""
    clear_review(data)
    group_count = Groups(data, prefix=GROUPS_PREFIX).total_form_count()
    if "add_outside_group" in data and 1 <= group_count < MAX_GROUPS:
        data[f"{GROUPS_PREFIX}-TOTAL_FORMS"] = str(group_count + 1)
        return GROUPS_PREFIX, group_count, "site_text"
    if "remove_outside_group" in data and 1 < group_count <= MAX_GROUPS:
        data[f"{GROUPS_PREFIX}-TOTAL_FORMS"] = str(group_count - 1)
        return GROUPS_PREFIX, group_count - 2, "site_text"
    if "add_outside_item" in data:
        count = Items(data, prefix=ITEMS_PREFIX, group_count=group_count).total_form_count()
        if 1 <= count < MAX_ITEMS:
            data[f"{ITEMS_PREFIX}-TOTAL_FORMS"] = str(count + 1)
            if group_count == 1:
                data[f"{ITEMS_PREFIX}-{count}-part_sequence"] = "1"
            return ITEMS_PREFIX, count, "kind"
    return None


def formsets(data=None, *, quietly=False):
    groups = Groups(data, prefix=GROUPS_PREFIX)
    items = Items(
        data,
        prefix=ITEMS_PREFIX,
        group_count=groups.total_form_count(),
        initial=[{"part_sequence": 1}] if data is None else None,
    )
    if quietly:
        quiet_formset(groups)
        quiet_formset(items)
    return groups, items


def add_focus(form, field):
    form.fields[field].widget.attrs.update({"autofocus": True, "data-outside-focus": True})


def focus_error(form, groups, items):
    if form.errors:
        return
    for child in (*groups.forms, *items.forms):
        for field in child.visible_fields():
            if field.errors:
                add_focus(child, field.name)
                return
    if items.forms and all(item.cleaned_data.get("DELETE") for item in items):
        add_focus(items.forms[0], "DELETE")


def draw(groups, items, focus=None):
    for position, group in enumerate(groups, start=1):
        group.designator = designator_for(position)
    for position, item in enumerate(items, start=1):
        item.position = position
    if focus:
        prefix, index, name = focus
        rows = groups if prefix == GROUPS_PREFIX else items
        if 0 <= index < len(rows.forms):
            add_focus(rows.forms[index], name)
    return {
        "formset": groups,
        "outside_items": items,
        "can_add_group": groups.total_form_count() < MAX_GROUPS,
        "can_remove_group": groups.total_form_count() > 1,
        "can_add_item": items.total_form_count() < MAX_ITEMS,
    }


def values(user, form, groups, items, errors):
    """Validate the real roster and bind the source party the accessioner actually saw."""
    groups_valid = groups.is_valid()
    items_valid = items.is_valid()
    focus_error(form, groups, items)
    if not groups_valid or not items_valid:
        form.data = form.data.copy()
        clear_review(form.data)
    if not items_valid:
        form.add_error(None, "Check the received items below.")
    if not form.is_valid() or not groups_valid or not items_valid:
        return None, None, None

    rows = [group.row() for group in groups]
    active_items = [item for item in items if not item.cleaned_data.get("DELETE")]
    location = form.cleaned_data["location_revision"]
    words = {
        "location_revision": location.pk,
        "diagnosis": form.cleaned_data["diagnosis"],
        "items": [item.row() for item in active_items],
    }
    try:
        # A confirmed token must be the exact party drawn on the review. The service compares it
        # with the current directory again while holding the directory rows.
        confirmed = form.cleaned_data["confirm_receipt"] and form.cleaned_data["receipt_shown"]
        if confirmed:
            party_token = form.cleaned_data["party_shown"]
            party = selectors.read_party(user, party_token)
            if receipt_matches(user, form, {**words, "party": party}, rows):
                return rows, {**words, "party": party}, None
        with one_reading():
            party_token = form.party_token(user, form.client.pk)
            party = selectors.read_party(user, party_token)
            client = Client.objects.get(pk=party["client_id"])
            site = form.fields["site"].queryset.filter(pk=party["site_id"]).first()
            clinician = selectors.referring_clinicians(
                user, party["client_id"], party["site_id"]
            ).get(pk=party["clinician_id"])
        shown = sign_receipt(user, form, {**words, "party": party}, rows)
        intake.prepare({**words, "party": party}, [row.copy() for row in rows])
    except PartError as exc:
        errors(groups.forms[exc.index], exc.error)
    except intake.ItemError as exc:
        errors(active_items[exc.index], exc.error)
    except ValidationError as exc:
        errors(form, exc)
    else:
        if form.cleaned_data["receipt_shown"] and not form.cleaned_data["confirm_receipt"]:
            form.add_error("confirm_receipt", "Confirm that you reviewed the outside receipt.")
        form.data = form.data.copy()
        form.data.update({"receipt_shown": shown, "party_shown": party_token})
        form.data.pop("confirm_receipt", None)
        add_focus(form, "confirm_receipt")
        return (
            None,
            None,
            {
                "location": location,
                "client": client.name,
                "site": site.name if site else "",
                "clinician": clinician.sort_name,
                "rows": [
                    {
                        "position": item.key,
                        "group": designator_for(values["part_sequence"]),
                        "kind": ReceiptKind(values["kind"]).label,
                        "parent": values["parent_key"],
                        "unmarked": values["unmarked"],
                        "stain": item.stains.get(values["stain_revision"]),
                    }
                    for item, values in zip(active_items, words["items"], strict=True)
                ],
            },
        )

    form.data = form.data.copy()
    clear_review(form.data)
    focus_error(form, groups, items)
    return None, None, None


def item_error(formset, exc, errors):
    active = [item for item in formset if not item.cleaned_data.get("DELETE")]
    errors(active[exc.index], exc.error)
