"""What a histology form says when it is drawn again after a save that did not go through (the
staining and checking forms and the microtomy forms).

A form posted and not saved, whether a field is to be corrected or the service refused it, is drawn
again from one reading taken after the attempt. Everything the page shows comes from that reading:
the case's status, the slide or block, the next number, the stain options, the rows of a whole-case
form and the claims the form carries (a slide's revision, the next number, a stain's revision, a
case's send-backs). So does every message about the records as they are now. The service's refusal
adds only what was wrong with the entries, as its errors on the form's fields. Its account of the
records it found changed is not repeated, because they may have changed again since it decided, and
the reading says what they are now. When the reading shows nothing that explains the refusal, the
page says the records changed while the save was made.

A form whose step is no longer possible (a slide rejected or cut again, a block withdrawn, a case
that is not ready for review or is sent back already) is drawn retired: without its button, with
the entries as typed. A retired send-back form carries no claim, so it is never saved, even when
the case becomes ready again; the person opens the form again to see the case as it is then.
"""

from django.core.exceptions import NON_FIELD_ERRORS

from core.ids import whole_number

from .forms import refresh_stain
from .microtomy import NUMBERS_MOVED, stain_changed

CHANGED_WHILE_SAVING = (
    "Nothing was saved: {what} changed while you were saving. The page shows {it} as it is now; "
    "check, then save again."
)


def input_errors(form, exc, *, skip=()):
    """Put the refusal's errors about the entries on the form, each once, and return whether it
    also refused because of the state of the records (an error about no entry). Errors named in
    `skip` are left out: the page says them itself from its reading (a stain changed meanwhile).
    An error about an entry the form has no field for (the rows of a whole-case form) is shown at
    the top of the form."""
    state = False
    if not hasattr(exc, "error_dict"):
        return True
    for name, errors in exc.message_dict.items():
        if name == NON_FIELD_ERRORS:
            state = True
            continue
        if name in skip:
            continue
        field = name if name in form.fields else None
        shown = form.errors.get(field or NON_FIELD_ERRORS, [])
        for error in errors:
            if error not in shown:
                form.add_error(field, error)
    return state


def fresh_stain(data, prefix=""):
    """The posted entries with the stain option at the stain's current revision when the stain was
    changed after the page showed it, and that revision (histology.forms.refresh_stain); an
    unstained cut takes no stain, so its posted stain is never reported."""
    kind = data.get(f"{prefix}-kind" if prefix else "kind")
    if kind == "unstained":
        return data, None
    return refresh_stain(data, prefix)


def say_stain_changed(form, changed):
    """The stain moved to a revision the person has not seen: said on the field, unless the field
    already has an error to correct."""
    if changed is not None and "stain" not in form.errors:
        form.add_error("stain", stain_changed(changed))


def numbers_moved(label, where, first, posted):
    """The next number moved since the form was drawn: what it is now (`first`), and what the form
    showed when that is a number."""
    shown = whole_number(posted or "")
    if shown is None:
        return (
            f"Slides were added to {label} meanwhile: its next slide is now {where}-{first}. "
            "Check the numbers written on your slides; nothing was saved."
        )
    return NUMBERS_MOVED.format(source=label, next=f"{where}-{first}", shown=f"{where}-{shown}")


def changed_while_saving(what, it):
    return CHANGED_WHILE_SAVING.format(what=what, it=it)
