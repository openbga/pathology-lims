"""The client organizations' figure on the dashboards (core.dashboards)."""

from core.dashboards import WORK, Figure, register

from .permissions import MANAGE_ROLES


def _without_active_contact(reading):
    """The client list's rows for Active and Contacts none (clients.views, its refine)."""
    from core.lists import filtered_rows

    from .views import LIST_FILTERS, client_rows

    return filtered_rows(client_rows(reading.reader), WITHOUT_CONTACT, **LIST_FILTERS)


WITHOUT_CONTACT = {"active": "yes", "contacts": "none"}


def register_figures():
    register(
        Figure(
            key="organizations_without_contact",
            label="Active organizations without an active contact",
            # As before role pages: the roles that keep client organizations, and administrators,
            # who also do that work.
            roles=("admin", *MANAGE_ROLES),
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
