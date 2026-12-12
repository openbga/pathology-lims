"""What a histology form says when it is drawn again after a save that did not go through (the
staining and checking forms and the microtomy forms).

A form posted and not saved, whether a field is to be corrected or the service refused it, is drawn
again from one reading taken after the attempt. Everything the page shows comes from that reading:
the case's status, the slide or block, the next number, the stain options, the rows of a whole-case
form and the claims the form carries (a slide's revision, the next number, a stain's revision, a
case's send-backs). So does every message about the records as they are now. The form keeps
the service's field errors and any advice to retry after a clock refusal. The records may have
changed again since the service checked them. When the fresh reading no longer explains a
refusal about the state of a record, the page says it changed while the save was made.

The reading after the attempt checks the reader's role again, as the first reading did: a page
offers an action only to an account that may take it on the reading the page is drawn from. A
claim the page wrote that comes back missing or malformed is said to be incomplete or out of date,
never a colleague's change. The service's stain errors are about the catalog's state, so the stain
field says what the reading shows instead: changed (the option moved to the current revision) or
no longer offered.

A form whose step is no longer possible (a slide rejected or cut again, a block withdrawn, a block
or part with the most slides it can have, a case that is not ready for review or is sent back
already) is drawn retired: without its button or a number to write on a slide, with the entries as
typed. A retired send-back form carries no claim, so it is never saved, even when the case becomes
ready again; and the claims a send-back form carries change with every change of the case's
grossing, gross photographs, blocks and slides (histology.checking.histology_work), so posting an
earlier page again, as a browser reload does, is refused once the case has changed. A whole-case
form whose rows are incomplete or do not match its row count is never saved, its rows kept.
"""

from django.core.exceptions import NON_FIELD_ERRORS, ValidationError

from core.ids import whole_number

from .forms import STAIN_CHOICE, stain_choice
from .microtomy import MAX_SLIDE_NUMBER, NUMBERS_MOVED, STAIN_NOT_OFFERED, stain_changed

CHANGED_WHILE_SAVING = (
    "Nothing was saved: {what} changed while you were saving. The page shows what is there now: "
    "check it, then save again."
)
INCOMPLETE = (
    "This form is incomplete or out of date: nothing was saved. Check {what}, then save again."
)
FULL = (
    "{where} has {most} slides, the most a block or part can have: no further slide can be "
    "recorded on it."
)

# Errors of the services about the state of the records rather than an entry: the stain chosen
# changed or was retired (histology.microtomy._revision), and the numbers left on a block or part
# (NUMBERS_FULL, NUMBERS_KEPT). The page says them from its own reading.
STATE_FIELDS = ("stain",)
CAPACITY = "A block or part has at most"
REJECTED_PART = "This specimen part was rejected. It takes no further work."


def input_errors(form, exc):
    """Put the refusal's errors about the entries on the form, each once, and return whether it
    also refused because of the state of the records: an error about no entry, or about the stain
    (STATE_FIELDS), which the page says itself from its reading (stain_now). An error about an
    entry the form has no field for (the rows of a whole-case form) is shown at the top of the
    form. A clock refusal describes the failed write and keeps its own retry advice."""
    if getattr(exc, "code", None) == "time_order":
        form.add_error(None, exc)
        return False
    if not hasattr(exc, "error_dict"):
        return True
    state = False
    for name, errors in exc.message_dict.items():
        if name == NON_FIELD_ERRORS or name in STATE_FIELDS:
            state = True
            continue
        if any(error.startswith(CAPACITY) for error in errors):
            # How many numbers are left depends on the records: the page says it from its
            # reading (histology.microtomy_views), not from the refusal.
            state = True
            errors = [error for error in errors if not error.startswith(CAPACITY)]
        field = name if name in form.fields else None
        shown = form.errors.get(field or NON_FIELD_ERRORS, [])
        for error in errors:
            if error not in shown:
                form.add_error(field, error)
    return state


def stain_now(data, prefix="", *, retired=False):
    """The posted entries with the stain option as the catalog holds the chosen stain in this
    reading, and what the page is to say of it. A stain changed since the page showed it is moved
    to its current revision, said so (histology.microtomy.stain_changed); a stain no longer
    offered, or one the catalog does not have, is said so. On a retired form (`retired`) the
    option is moved silently, and a stain no longer offered is named as the person's choice, since
    the list cannot show it. An unstained cut takes no stain, so nothing is said for it."""
    from catalog.models import Stain
    from catalog.selectors import current_revision, stain_as_frozen

    if data.get(f"{prefix}-kind" if prefix else "kind") == "unstained":
        return data, None
    name = f"{prefix}-stain" if prefix else "stain"
    found = STAIN_CHOICE.fullmatch(data.get(name) or "")
    if found is None:
        return data, None
    stain_id, shown = int(found[1]), int(found[2])
    revision = current_revision(stain_id)
    if revision is None:
        return data, None if retired else "Choose a stain from the list."
    if shown > revision.sequence:
        # A revision the catalog never issued for this stain: not a choice the page offered.
        return data, None if retired else "Choose a stain from the list."
    if not Stain.objects.filter(pk=stain_id, is_active=True).exists():
        frozen = stain_as_frozen(revision)
        if retired:
            return data, (
                f"Your stain choice, {frozen.name} ({frozen.code}), is no longer offered in the "
                "stain catalog."
            )
        return data, (
            f"{frozen.name} ({frozen.code}) is no longer offered in the stain catalog. "
            f"{STAIN_NOT_OFFERED}"
        )
    if revision.sequence != shown:
        data = data.copy()
        data[name] = stain_choice(stain_id, revision.sequence)
        return data, None if retired else stain_changed(revision)
    return data, None


def say_stain(form, message):
    """The stain field's message from the reading, unless the field already has an error to
    correct."""
    if message is not None and "stain" not in form.errors:
        form.add_error("stain", message)


def full(first):
    """Whether a block or part whose next number is `first` can take no further slide."""
    return first > MAX_SLIDE_NUMBER


def full_message(where):
    return FULL.format(where=where, most=MAX_SLIDE_NUMBER)


def claim_given(field, posted):
    """Whether a hidden claim was posted as the page writes it: a whole number its form field
    accepts (`field`, the form class's field)."""
    if whole_number(posted or "", max_digits=19) is None:
        return False
    try:
        field.clean(posted)
    except ValidationError:
        return False
    return True


def numbers_moved(label, where, first, posted):
    """The next number moved since the form was drawn (`posted`, a whole number): what it is now."""
    return NUMBERS_MOVED.format(source=label, next=f"{where}-{first}", shown=f"{where}-{posted}")


def incomplete(what):
    return INCOMPLETE.format(what=what)


def changed_while_saving(what):
    return CHANGED_WHILE_SAVING.format(what=what)


def clear_errors(form):
    """A retired form's errors taken away: nothing is left to correct on it."""
    for name in list(form.errors):
        del form.errors[name]


def retire_drawn(form, message):
    """An unbound form drawn on a page whose step is not possible (a GET), made a retired form:
    its initial entries shown, no claim (its hidden fields left empty), `message` saying why, and
    no error on a field."""
    data = {
        name: "" if field.widget.is_hidden else form[name].value()
        for name, field in form.fields.items()
    }
    bound = type(form)(
        {name: "" if value is None else str(value) for name, value in data.items()},
        **getattr(form, "retire_kwargs", {}),
    )
    bound.is_valid()
    clear_errors(bound)
    bound.add_error(None, message)
    return bound
