"""What the reference lists offer to the records that use them: accessioning (a case's type and
priority, a part's procedure and fixative, a clinical part's specimen type), patients (their sex)
and histology (the stains ordered on blocks and slides, each made against a stain revision).

A retired record is not offered for a new record, but stays chosen on a record that already
names it, so saving that record's other details keeps it: pass it as `current`. Whether a record
chosen anew is active is decided again by the caller's service, which holds the chosen row FOR
SHARE under its own locks (catalog.services gives the lock order).
"""

from dataclasses import dataclass

from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, Subquery

from .models import (
    MARKER_KINDS,
    CaseType,
    Fixative,
    MarkerChoiceRevision,
    MarkerPanelMember,
    MarkerPanelRevision,
    Priority,
    Procedure,
    SexValue,
    SpecimenType,
    Stain,
    StainRevision,
)
from .revisions import FrozenStain, frozen, latest_revision


def _offered(model, current):
    condition = Q(is_active=True)
    if current is not None:
        condition |= Q(pk=getattr(current, "pk", current))
    return model.objects.filter(condition)


def offered_case_types(current=None):
    """Active case types by name, plus `current` (a CaseType or its id) when it is retired. A case
    number starts with the type's `prefix`."""
    return _offered(CaseType, current).order_by("name", "pk")


def offered_procedures(current=None):
    """Active procedures by name, plus `current` (a Procedure or its id) when it is retired."""
    return _offered(Procedure, current).order_by("name", "pk")


def offered_fixatives(current=None):
    """Active fixatives by name, plus `current` (a Fixative or its id) when it is retired."""
    return _offered(Fixative, current).order_by("name", "pk")


def offered_specimen_types(current=None):
    """Active specimen types by name, plus `current` (a SpecimenType or its id) when it is
    retired."""
    return _offered(SpecimenType, current).order_by("name", "pk")


def offered_priorities(current=None):
    """Active priorities in the laboratory's order, plus `current` (a Priority or its id) when it
    is retired."""
    return _offered(Priority, current).order_by("position", "name", "pk")


def offered_sex_values(current=None):
    """Active sex values in the laboratory's order, plus `current` (a SexValue or its id) when it
    is retired."""
    return _offered(SexValue, current).order_by("position", "name", "pk")


def default_priority():
    """The priority a new case starts with, or None when the laboratory has marked none. The
    marked priority is always active (a database check)."""
    return Priority.objects.filter(is_default=True).first()


def ahead_of_default(path="priority"):
    """On a queryset whose rows reach a priority by `path` (an ORM path, "priority" on Case): the
    rows whose priority comes before the default priority in the laboratory's order (a lower
    position). Worked out in the query from the default as it is marked, so a count and the list
    it opens read the same default. None of them while no priority is the default."""
    default = Priority.objects.filter(is_default=True).values("position")[:1]
    return Q(**{f"{path}__position__lt": Subquery(default)})


def unknown_sex_value():
    """The sex value that means "not known or not stated", or None when the laboratory has marked
    none. The marked value is always active (a database check)."""
    return SexValue.objects.filter(means_unknown=True).first()


def offered_stains(current=None, kind=None):
    """Active stains by name, plus `current` (a Stain or its id) when it is retired; only those
    of `kind` (a StainKind value) when given."""
    queryset = _offered(Stain, current)
    if kind is not None:
        queryset = queryset.filter(kind=kind)
    return queryset.order_by("name", "pk")


def default_stain():
    """The stain ordered on a new block, or None when the laboratory has marked none. The marked
    stain is always active (a database check)."""
    return Stain.objects.filter(is_default=True).first()


def current_revision(stain):
    """The revision a slide or an order made now is made against: the stain's newest (a Stain or
    its id). Read it after holding the stain row FOR SHARE, so a change of the stain under way is
    waited for and its revision seen. Store the revision, never the stain alone."""
    return latest_revision(stain)


def stain_as_frozen(revision):
    """What `revision` (a StainRevision) froze, as catalog.revisions.FrozenStain: the code, name,
    kind, control slide and note a slide or an order shows."""
    return frozen(revision)


def current_marker_choice(choice):
    """Latest saved wording, including retirement. A result keeps this revision's key."""
    return (
        MarkerChoiceRevision.objects.filter(choice_id=getattr(choice, "pk", choice))
        .order_by("-sequence")
        .first()
    )


def offered_marker_choices(current=None):
    """For an edit keep the exact earlier selection, even after a rename or retirement."""
    offered = Q(choice__is_active=True, sequence=F("choice__revision"))
    if current is not None:
        offered |= Q(pk=getattr(current, "pk", current))
    return MarkerChoiceRevision.objects.filter(offered, is_active=True).order_by(
        "position", "name", "pk"
    )


def _latest_stain_id(stain_id):
    return Subquery(
        StainRevision.objects.filter(stain_id=stain_id).order_by("-sequence").values("pk")[:1]
    )


def offered_marker_stains():
    """Bind each offered revision's key and live retirement count in the panel form."""
    return (
        StainRevision.objects.filter(
            stain__is_active=True,
            stain__kind__in=MARKER_KINDS,
            pk=_latest_stain_id(OuterRef("stain_id")),
        )
        .annotate(retirements=F("stain__retirements"))
        .order_by("stain__name", "pk")
    )


def current_marker_panel(panel):
    """Latest saved panel, even if it or one of its members is no longer offered."""
    return (
        MarkerPanelRevision.objects.filter(panel_id=getattr(panel, "pk", panel))
        .order_by("-sequence")
        .first()
    )


@dataclass(frozen=True)
class PanelMember:
    position: int
    stain_revision: StainRevision
    stain: FrozenStain
    status: str

    @property
    def status_label(self):
        return {
            "current": "Current",
            "changed": "Changed. Review the current revision.",
            "retired": "Retired. Remove or replace this marker.",
            "restored": "Active again. Review this marker before using the panel.",
        }[self.status]


def marker_panel_members(panel_revision):
    """Compare each immutable member with the live list in one reading."""
    rows = (
        MarkerPanelMember.objects.filter(
            panel_revision_id=getattr(panel_revision, "pk", panel_revision)
        )
        .select_related("stain_revision__stain")
        .annotate(latest_id=_latest_stain_id(OuterRef("stain_revision__stain_id")))
    )
    members = []
    for row in rows:
        revision = row.stain_revision
        stain = revision.stain
        if not stain.is_active:
            status = "retired"
        elif revision.pk != row.latest_id or stain.kind not in MARKER_KINDS:
            status = "changed"
        elif row.retirements != stain.retirements:
            status = "restored"
        else:
            status = "current"
        members.append(PanelMember(row.position, revision, frozen(revision), status))
    return tuple(members)


def offered_marker_panels():
    """Offer a panel only as a whole. Load its saved members in display order."""
    stale = MarkerPanelMember.objects.filter(panel_revision_id=OuterRef("pk")).exclude(
        stain_revision_id__in=offered_marker_stains().values("pk"),
        retirements=F("stain_revision__stain__retirements"),
    )
    return (
        MarkerPanelRevision.objects.alias(roster_size=Count("members"))
        .filter(
            ~Exists(stale),
            is_active=True,
            panel__is_active=True,
            sequence=F("panel__revision"),
            roster_size=F("member_count"),
        )
        .order_by("name", "pk")
        .prefetch_related(
            Prefetch("members", queryset=MarkerPanelMember.objects.select_related("stain_revision"))
        )
    )


def gynecology_authority_people():
    """People offered a grant or with a saved decision, after the keeper check."""
    from accounts.models import User

    from .models import GynecologyAuthority
    from .permissions import direct_cytotechnologists

    current_decision = GynecologyAuthority.objects.filter(user_id=OuterRef("pk")).order_by(
        "-sequence"
    )
    eligible = direct_cytotechnologists().filter(pk=OuterRef("pk"))
    return (
        User.objects.only("id", "username", "first_name", "last_name")
        .annotate(
            release_eligible=Exists(eligible),
            release_sequence=Subquery(current_decision.values("sequence")[:1]),
            release_granted=Subquery(current_decision.values("granted")[:1]),
        )
        .filter(Q(release_eligible=True) | Q(release_sequence__isnull=False))
    )
