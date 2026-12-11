"""The client organizations' figure on the dashboards (core.dashboards)."""

from core.dashboards import WORK, Figure, register


def _without_active_contact(reading):
    """The client list's rows for Active and Contacts none (clients.views, its refine)."""
    from core.lists import filtered_rows

    from .views import LIST_FILTERS, client_rows

    return filtered_rows(client_rows(reading.reader), WITHOUT_CONTACT, **LIST_FILTERS)


WITHOUT_CONTACT = {"active": "yes", "contacts": "none"}
WITHOUT_URGENT_CONTACT = {"active": "yes", "urgent": "none"}


def _without_urgent_contact(reading):
    """The clinician list's rows for Active and Urgent contact not recorded."""
    from core.lists import filtered_rows

    from .clinician_views import CLINICIAN_FILTERS, clinician_rows

    return filtered_rows(
        clinician_rows(reading.reader), WITHOUT_URGENT_CONTACT, **CLINICIAN_FILTERS
    )


def register_figures():
    register(
        Figure(
            key="organizations_without_contact",
            label="Active organizations without an active contact",
            # On the Accessioning and client services page alone (its own roadmap item).
            roles=("client_services",),
            section=WORK,
            area="clients",
            icon="building",
            unit="organization",
            definition="Active client organizations with no active contact. Add the people the "
            "laboratory deals with there.",
            rows=_without_active_contact,
            url="clients:client-list",
            params=WITHOUT_CONTACT,
            tone="warning",
        )
    )
    register(
        Figure(
            key="clinicians_without_urgent_contact",
            label="Clinicians without an urgent-findings contact",
            roles=("client_services",),
            section=WORK,
            area="clinicians",
            icon="telephone",
            unit="clinician",
            definition="Active ordering clinicians with no preferred contact for urgent findings "
            "recorded.",
            rows=_without_urgent_contact,
            url="clinicians:list",
            params=WITHOUT_URGENT_CONTACT,
            tone="warning",
        )
    )
