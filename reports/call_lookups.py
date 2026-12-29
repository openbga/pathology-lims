"""Current choices for one case's call log, without contact endpoints."""

from django.http import Http404

from cases.models import Case
from cases.selectors import readable_cases
from core import access
from core.ids import whole_number
from core.lookups import Lookup, register, role_holders
from core.models import AccessKind

from .call_selectors import available_affiliations, available_contacts, logged, require_some_log


def _case_key(request):
    require_some_log(request.user)
    values = request.POST.getlist("case")
    case_id = whole_number(values[0]) if len(values) == 1 else None
    if not case_id or case_id > 2**63 - 1:
        raise Http404
    try:
        patient_id = (
            logged(request.user, readable_cases(request.user))
            .values_list("patient_id", flat=True)
            .get(pk=case_id)
        )
    except Case.DoesNotExist as exc:
        raise Http404 from exc
    access.note(request, AccessKind.RECORD, target=Case(pk=case_id), patient_id=patient_id)
    return case_id


def clinicians(request):
    return available_affiliations(request.user, _case_key(request))


def contacts(request):
    return available_contacts(request.user, _case_key(request))


def speakers(request):
    _case_key(request)
    return role_holders().only("first_name", "last_name")


def clinician_label(link):
    site = link.site.name if link.site_id else "Whole organization"
    return f"{link.clinician.display_name} · {site} (link {link.pk})"


def contact_label(contact):
    return f"{contact.name} (contact {contact.pk})"


def speaker_label(user):
    return f"{user.get_full_name() or 'Staff member'} (record {user.pk})"


register(
    Lookup(
        "call-clinicians",
        clinicians,
        ("clinician__family_name", "clinician__given_names", "site__name"),
        ("clinician__family_name", "clinician__given_names", "site__name", "pk"),
        label=clinician_label,
        post_search=True,
    )
)
register(
    Lookup(
        "call-contacts", contacts, ("name",), ("name", "pk"), label=contact_label, post_search=True
    )
)
register(
    Lookup(
        "call-speakers",
        speakers,
        ("first_name", "last_name"),
        ("last_name", "first_name", "pk"),
        label=speaker_label,
        post_search=True,
    )
)
