"""The copy picker names the exact organization link the staff member is selecting."""

from core.lookups import Lookup, register

from . import call_lookups  # noqa: F401 - register case-scoped call choices
from .delivery_selectors import active_affiliations


def affiliation_label(link):
    # Names need not be unique. Use the same stable references a signed copy carries.
    clinician = f"{link.clinician.display_name} (record {link.clinician_id})"
    organization = f"{link.client.name} (record {link.client_id})"
    site = f"{link.site.name} (record {link.site_id})" if link.site_id else "Whole organization"
    return f"{clinician} · {organization} · {site}"


register(
    Lookup(
        "report-affiliations",
        lambda request: active_affiliations(request.user),
        ("clinician__family_name", "clinician__given_names", "client__name", "site__name"),
        ("clinician__family_name", "clinician__given_names", "client__name", "site__name", "pk"),
        label=affiliation_label,
    )
)
