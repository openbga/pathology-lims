"""Synthetic reviews through the ordinary action and workload checks."""

from django.contrib.auth.models import Permission

from accounts.models import User
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cytology.models import RescreenPolicy
from cytology.primary import primary_state
from cytology.rescreen import (
    decide_rescreen,
    draw_pending,
    record_rescreen,
    rescreen_state,
    review,
    set_rescreen_policy,
)


def authorize(user):
    user.user_permissions.add(
        Permission.objects.get(
            codename=RESCREEN_CYTOLOGY_CAPABILITY, content_type__app_label="accounts"
        )
    )
    return user


def configure(admin, percent=10):
    return set_rescreen_policy(
        actor=admin, percent=percent, expected_revision=0, reason="Example selection policy."
    )


def draw(user, case):
    return draw_pending(
        actor=user, case_id=case.pk, expected_group=review(user, case.pk).expected_group
    )


def rescreen_form(user, case, interpretation=None, **changes):
    reading = review(user, case.pk)
    action = changes.get("action", "rescreen")
    evidence = {
        "rescreen": reading.evidence,
        "correct": reading.correction_evidence,
        "void": reading.void_evidence,
    }[action]
    interpretation_id = interpretation.pk if interpretation else None
    if interpretation is None and action != "void":
        interpretation_id = primary_state(case.pk).effective_interpretation_id
    return (
        dict(
            actor=user,
            case_id=case.pk,
            evidence=evidence,
            interpretation_id=interpretation_id,
            reason="Example review update." if reading.results else "",
        )
        | changes
    )


def rescreen(user, case, interpretation=None, **changes):
    return record_rescreen(**rescreen_form(user, case, interpretation, **changes))


def decide(user, case, interpretation=None, **changes):
    reading = review(user, case.pk)
    args = dict(
        actor=user,
        case_id=case.pk,
        evidence=reading.decision_evidence,
        interpretation_id=(interpretation or reading.result.interpretation).pk,
        reason="Example review decision.",
    )
    return decide_rescreen(**(args | changes))


def complete_review(make_user, case, *, reviewer=None):
    """Retain ordinary release fixtures, including the laboratory's original signing route."""
    if not RescreenPolicy.objects.exists():
        configure(make_user("rescreen-policy-admin", "admin"))
    if reviewer is None:
        reviewer = User.objects.filter(username="independent-reviewer").first()
        if reviewer is None:
            reviewer = authorize(make_user("independent-reviewer", "billing"))
    if rescreen_state(case.pk).stage == "draw":
        draw(reviewer, case)
    if rescreen_state(case.pk).stage == "waiting":
        return rescreen(reviewer, case)
    return None
