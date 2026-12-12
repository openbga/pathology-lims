"""Only a snippet's owner or shared keeper reads its management record and history."""

from django.db.models import OuterRef, Q, Subquery

from accounts.roles import expand_roles
from histology.permissions import GROSS_ROLES
from signout.permissions import is_pathologist, own_roles

from .models import Scope, Snippet, SnippetRevision, Target
from .permissions import require_management


def manageable(user):
    scopes = require_management(user)
    allowed = Q(pk__in=[])
    if Scope.PERSONAL in scopes:
        allowed |= Q(owner_id=user.pk)
    if Scope.SHARED in scopes:
        allowed |= Q(owner__isnull=True)
    return Snippet.objects.filter(allowed)


def with_current(queryset):
    latest = SnippetRevision.objects.filter(snippet_id=OuterRef("pk")).order_by("-sequence")
    return queryset.annotate(
        current_sequence=Subquery(latest.values("sequence")[:1]),
        current_retired=Subquery(latest.values("retired")[:1]),
    )


def editor_snippets(user, targets, *, procedure_id=None):
    """The literal choices for a narrative editor whose caller has checked writing access.

    Shared gross entries scoped to a procedure match only the part's procedure, even if the
    procedure has since been retired in Reference data. Personal wins over matched shared
    procedure, which wins over shared entries with no procedure.
    """
    roles = own_roles(user)
    pathologist = is_pathologist(roles)
    permitted = {Target.DIAGNOSIS, Target.MICROSCOPIC, Target.COMMENT} if pathologist else set()
    if expand_roles(roles).intersection(GROSS_ROLES):
        permitted.add(Target.GROSS)
    targets = permitted.intersection(targets)
    if not targets:
        return {}

    scopes = Q(owner__isnull=True)
    if pathologist:
        scopes |= Q(owner_id=user.pk)
    procedures = Q(procedure__isnull=True)
    if procedure_id is not None and Target.GROSS in targets:
        procedures |= Q(target=Target.GROSS, procedure_id=procedure_id)

    latest = SnippetRevision.objects.filter(snippet_id=OuterRef("pk")).order_by("-sequence")
    candidates = (
        with_current(Snippet.objects.filter(scopes, procedures, target__in=targets))
        .filter(current_retired=False)
        .annotate(current_text=Subquery(latest.values("text")[:1]))
        .values_list("target", "code", "current_text")
        .order_by("code", "owner_id", "procedure_id")
    )
    result = {}
    # PostgreSQL's ascending ordering puts nulls last: own non-null owner first, then shared.
    # For the shared rows the matched non-null procedure sorts before the null procedure.
    for target, code, text in candidates:
        result.setdefault(target, {}).setdefault(code, text)
    return result
