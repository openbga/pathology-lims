"""Fresh evidence from the same history a staff member reads."""

from custody.selectors import history
from custody.services import create_location, handover, update_location


def location(actor, code="BENCH", kind="bench"):
    return create_location(actor=actor, code=code, name=f"Synthetic {code}", kind=kind)


def edit(actor, place, **changes):
    return update_location(
        **(
            dict(
                actor=actor,
                location_id=place.pk,
                expected_revision=place.revision,
                name=place.name,
                kind=place.kind,
                is_active=place.is_active,
                reason="Changed the demonstration setup.",
            )
            | changes
        )
    )


def scope(case, item):
    return dict(case_id=case.pk, kind=item._meta.model_name, item_id=item.pk)


def moves(actor, case, item, destination, receiver=None, *, correction=False, reason=""):
    selected = scope(case, item)
    page = history(actor, **selected)
    return dict(
        actor=actor,
        **selected,
        token=page.correction_token if correction else page.token,
        destination_id=destination and destination.pk,
        receiver_id=receiver and receiver.pk,
        correction=correction,
        reason=reason,
    )


def move(*args, **kwargs):
    return handover(**moves(*args, **kwargs))
