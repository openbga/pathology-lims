"""Directory choices for an accession, shared by lookup responses and form validation."""

from clients.models import ClientSite, Clinician
from core.ids import whole_number
from core.lookups import Lookup, register

from .permissions import require_accessioner


def sites_for(client_id):
    return ClientSite.objects.filter(client_id=client_id, client__is_active=True, is_active=True)


def clinicians_for(client_id):
    return Clinician.objects.filter(
        affiliations__client_id=client_id,
        affiliations__client__is_active=True,
        affiliations__is_active=True,
        is_active=True,
    ).distinct()


def _for_organization(selector):
    def options(request):
        require_accessioner(request.user)
        return selector(whole_number(request.GET.get("client")))

    return options


register(Lookup("case-sites", _for_organization(sites_for), ("name", "code"), ("name", "pk")))
register(
    Lookup(
        "case-clinicians",
        _for_organization(clinicians_for),
        ("family_name", "given_names"),
        ("family_name", "given_names", "pk"),
        label=lambda row: row.sort_name,
    )
)
