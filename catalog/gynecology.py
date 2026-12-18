"""Laboratory choices and personal authority for gynecologic screening.

Case workflows authorize the read before using offered, hold_choices or authority_for.
For release, hold all accounts in gate order, the author's authority, then choices by
parent id before locking case records. Catalog writers never lock a case.
"""

import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import F, Func

from accounts.acting import hold_actors
from accounts.models import User
from core.audit import record_event
from core.pdf import RenderError, UnprintableText, check_printable
from jobs.locks import share_lock

from . import services
from .models import GynecologyAuthority, GynecologyChoice, GynecologyChoiceRevision
from .permissions import direct_cytotechnologists, require_catalog_keeper


def _active():
    return GynecologyChoiceRevision.objects.filter(
        is_active=True, choice__is_active=True, sequence=F("choice__revision")
    )


def offered(kind):
    """Current active revisions in the laboratory's display order."""
    return _active().filter(kind=kind).order_by("position", "wording", "pk")


def hold_choices(ids, *, compatible=False):
    """Resolve revision ids under shared locks on all parents.

    A new selection requires the exact current revision. At release, compatible=True
    allows edits to order and release permission. Direct release still needs permission
    on both the selected revision and the head. The caller checks the required kinds.
    """
    services._writable()
    try:
        ids = tuple(ids)
    except TypeError:
        services._changed_selection()
    if not all(services._revision_id(pk) for pk in ids):
        services._changed_selection()
    requested = set(ids)
    revisions = GynecologyChoiceRevision.objects.filter(pk__in=requested)
    share_lock(GynecologyChoice, revisions.values_list("choice_id", flat=True))
    if compatible:
        # Use the same test for intervening edits as the screening and release projections.
        heads = dict(
            revisions.values_list("pk", Func(F("pk"), function="catalog_gynecology_effective"))
        )
    else:
        heads = {pk: pk for pk in requested}
    rows = _active().in_bulk(heads.values())
    if heads.keys() != requested or any(pk not in rows for pk in heads.values()):
        services._changed_selection()
    return {pk: rows[head] for pk, head in heads.items()}


def _values(data):
    services._typed(GynecologyChoice, data)
    status = data.get("is_unsatisfactory")
    if status is not None and not isinstance(status, bool):
        raise ValidationError({"is_unsatisfactory": "Choose Unclassified, Yes or No."})
    if "wording" in data:
        data["wording"] = unicodedata.normalize("NFC", data["wording"].strip())
        try:
            check_printable([("Wording", data["wording"])])
        except UnprintableText:
            raise ValidationError(
                {"wording": "Use characters that the report can print."}
            ) from None
        except RenderError:
            raise ValidationError("The report fonts could not be checked. Try again.") from None
    return data


@transaction.atomic
def create_choice(
    *,
    actor,
    kind,
    code,
    wording,
    position=0,
    is_negative=False,
    allow_release=False,
    requires_correlation=False,
    is_unsatisfactory=None,
    reason="",
):
    actor = services._held_keeper(actor)
    values = _values(
        {
            "kind": kind,
            "code": code,
            "wording": wording,
            "position": position,
            "is_negative": is_negative,
            "allow_release": allow_release,
            "requires_correlation": requires_correlation,
            "is_unsatisfactory": is_unsatisfactory,
        }
    )
    return services._create(GynecologyChoice, actor, values, reason)


@transaction.atomic
def update_choice(*, actor, choice_id, expected_revision, reason, **changes):
    actor = services._held_keeper(actor)
    if not services._revision_id(choice_id):
        services._changed_selection()
    if "kind" in changes:
        raise ValidationError("A choice stays in its original list.")
    return services._update(
        GynecologyChoice,
        actor,
        choice_id,
        expected_revision,
        _values(changes),
        services._reason(reason),
    )


def authority_for(user_id, lock=False):
    """Latest personal decision, even if the author lost their role or was deactivated.

    Existence of a grant alone says nothing about the account's current eligibility.
    Lock the subject even while no decision exists to exclude a concurrent first grant.
    """
    if not services._revision_id(user_id):
        services._changed_selection()
    if lock:
        services._writable()
        share_lock(User, [user_id])
    return GynecologyAuthority.objects.filter(user_id=user_id).order_by("-sequence").first()


def candidates(actor):
    """Only keepers may list the people eligible to receive a new grant."""
    require_catalog_keeper(actor)
    current = User.objects.filter(pk=actor.pk).first()
    if current is None:
        raise PermissionDenied
    require_catalog_keeper(current)
    return direct_cytotechnologists()


def _decision_facts(decision):
    return {
        "user_id": decision.user_id,
        "sequence": decision.sequence,
        "previous_id": decision.previous_id,
        "granted": decision.granted,
    }


@transaction.atomic
def decide_authority(*, actor, user_id, expected_revision, granted, reason):
    """Append one grant or withdrawal. A first decision has expected_revision zero."""
    require_catalog_keeper(actor)
    services._writable()
    if not services._revision_id(user_id):
        services._changed_selection()
    services._flag(granted, "granted")
    reason = services._reason(reason)
    people = {row.pk: row for row in hold_actors([actor, User(pk=user_id)])}
    current = people.get(actor.pk)
    if current is None:
        raise PermissionDenied
    require_catalog_keeper(current)
    # NO KEY UPDATE serializes decisions and excludes a release's FOR SHARE. It remains
    # compatible with another keeper's acting account held FOR KEY SHARE.
    if not User.objects.select_for_update(no_key=True).filter(pk=user_id).exists():
        services._changed_selection()
    previous = authority_for(user_id)
    sequence = previous.sequence if previous else 0
    if type(expected_revision) is not int or expected_revision != sequence:
        raise ValidationError("The decision changed. Reload and review this person's authority.")
    if granted == bool(previous and previous.granted):
        raise ValidationError("This person already has that release setting.")
    if granted and not direct_cytotechnologists().filter(pk=user_id).exists():
        raise ValidationError({"user": "Choose an active cytotechnologist."})

    # Reserve the id so the immutable decision and event can name each other at insertion.
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [GynecologyAuthority._meta.db_table]
        )
        pk = cursor.fetchone()[0]
    decision = GynecologyAuthority(
        pk=pk,
        user_id=user_id,
        sequence=sequence + 1,
        previous=previous,
        granted=granted,
        created_by=current,
        reason=reason,
    )
    event = record_event(
        actor=current,
        action="gynecologyauthority.granted" if granted else "gynecologyauthority.withdrawn",
        obj=decision,
        before=_decision_facts(previous) if previous else None,
        after=_decision_facts(decision),
        reason=reason,
    )
    decision.audit_event = event
    decision.created_at = event.occurred_at
    decision.save(force_insert=True)
    return decision
