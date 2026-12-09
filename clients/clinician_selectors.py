"""Reads of clinicians and identifier schemes that pages and other apps share: which schemes a form
offers, how staff find a clinician by name or identifier, and which clinicians work at an
organization.

These read; they check no role. The caller has checked the reader (accounts.roles.require_staff on
staff pages) before it shows what they return.
"""

from django.db.models import Prefetch, Q

from .models import (
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
    identifier_key,
)


def offered_schemes(current=None):
    """Active clinician identifier schemes, plus `current` (a scheme or its id) when retired."""
    condition = Q(is_active=True)
    if current is not None:
        condition |= Q(pk=getattr(current, "pk", current))
    return IdentifierScheme.objects.filter(
        condition, kind=IdentifierScheme.Kind.CLINICIAN
    ).order_by("name", "pk")


def with_details(queryset):
    """`queryset` of clinicians with each one's active identifiers (with their scheme, in the order
    they were added) prefetched as `active_identifiers`, and its active organization links (with
    organization and site, by organization name) as `active_affiliations`."""
    return queryset.prefetch_related(
        Prefetch(
            "identifiers",
            queryset=ClinicianIdentifier.objects.filter(is_active=True)
            .select_related("scheme")
            .order_by("pk"),
            to_attr="active_identifiers",
        ),
        Prefetch(
            "affiliations",
            queryset=ClinicianAffiliation.objects.filter(is_active=True)
            .select_related("client", "site")
            .order_by("client__name", "site__name", "pk"),
            to_attr="active_affiliations",
        ),
    )


def search_clinicians(queryset, text):
    """Clinicians of `queryset` whose family or given names contain every word of `text`, ignoring
    capitals, or who hold an identifier (active or not) whose matching key (identifier_key) equals
    the text's key: an identifier is found by its exact value only, however it is spaced or
    punctuated. Each clinician once."""
    text = (text or "").strip()
    if not text:
        return queryset
    by_name = Q()
    for word in text.split():
        by_name &= Q(family_name__icontains=word) | Q(given_names__icontains=word)
    condition = by_name
    key = identifier_key(text)
    if key:
        condition |= Q(
            pk__in=ClinicianIdentifier.objects.filter(value_key=key).values("clinician_id")
        )
    return queryset.filter(condition)


def client_clinicians(client):
    """The organization links of `client` (a Client or its id) for its page: the clinicians who
    work at it or one of its sites, active links of active clinicians first, then by name, with
    the clinician and site read along."""
    client_id = getattr(client, "pk", client)
    return (
        ClinicianAffiliation.objects.filter(client_id=client_id)
        .select_related("clinician", "site")
        .order_by(
            "-is_active",
            "-clinician__is_active",
            "clinician__family_name",
            "clinician__given_names",
            "clinician_id",
            "site__name",
            "pk",
        )
    )
