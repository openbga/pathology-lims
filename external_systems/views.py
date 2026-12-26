"""Staff pages: the register of external systems, for administrators; a case's Slide images page
with the forms that link a slide to its image and remove a link; and a case's Other system
identifiers page with the forms that add and remove one.

Every staff role that reads a case reads both of its pages. The people who cut, stain and check
slides change the links (external_systems.permissions), and those who accession cases change the
identifiers (cases.permissions); the services check again on the account as they hold it.
Each page is drawn from one reading, and each page of a case leaves an access record of the case.
No page shows a patient detail. A link opens in a new tab, straight from the reader's browser: the
application fetches nothing and does not send its own address along. The identifier pages wear
handles_patient_information: someone may type a patient's number there by mistake, and an error
report must not carry it.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from cases.models import Case
from cases.permissions import can_accession, require_accessioner
from cases.selectors import case_facts
from catalog.views import _contention, _errors
from core import access
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from core.models import AccessKind
from core.patient_information import handles_patient_information
from histology.selectors import case_slides

from . import services
from .forms import (
    IdentifierForm,
    IdentifierRemovalForm,
    ImageForm,
    ImageRemovalForm,
    SystemEditForm,
    SystemFilter,
    SystemForm,
)
from .permissions import can_link, require_keeper, require_linker
from .selectors import (
    active_systems,
    case_identifiers,
    case_schemes,
    identifier_history,
    image_history,
    systems,
    was_removed,
    with_images,
)

TITLE = "External systems"
RETIRED = (
    "This system is retired: no new link or identifier uses it, and its image links do not open."
)
IMAGES = ("Slide images", "external_systems:images")
IDENTIFIERS = ("Other system identifiers", "external_systems:identifiers")
COLUMNS = {"name": "name", "address": "address", "links": "links", "is_active": "is_active"}


def _save(form, call):
    """Whether `call` saved the valid form; its refusal is shown on the form."""
    try:
        call(form.cleaned_data)
    except ValidationError as exc:
        _errors(form, exc)
    except DatabaseError as exc:
        _contention(form, exc)
    else:
        return True
    return False


@transaction.non_atomic_requests  # one_reading opens its own transaction
@login_required
@require_GET
def system_list(request):
    with one_reading():
        reader = reading_account(request)
        return list_response(
            request,
            queryset=systems(reader),
            columns=COLUMNS,
            default_sort="name",
            form_class=SystemFilter,
            search_fields=("name", "address"),
            template="external_systems/system_list.html",
            title=TITLE,
            placeholder="Name or address",
            inline=("active",),
            extra=menu_reading(request, reader),
        )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def system_form(request, pk=None):
    require_keeper(request.user)
    form_class = SystemForm if pk is None else SystemEditForm
    form = form_class(request.POST) if request.method == "POST" else None

    def save(data):
        if pk is None:
            services.create_system(actor=request.user, **data)
        else:
            services.update_system(actor=request.user, system_id=pk, **data)

    if form is not None and form.is_valid() and _save(form, save):
        messages.success(
            request,
            f"{form.cleaned_data['name']} added." if pk is None else "Changes recorded.",
        )
        return redirect("external_systems:list")
    with one_reading():
        reader = reading_account(request)
        system = None
        if pk is not None:
            system = systems(reader).filter(pk=pk).first()
            if system is None:
                raise Http404("No such external system.")
        roles = menu_reading(request, reader)
    if form is None:
        form = form_class(
            initial={
                "name": system.name,
                "address": system.address,
                "is_active": system.is_active,
                "expected_revision": system.revision,
            }
            if system
            else None
        )
    elif (
        system is not None
        and form.data.get("expected_revision") != str(system.revision)
        and services.CHANGED not in form.non_field_errors()
    ):
        form.add_error(None, services.CHANGED)
    title = "Edit external system" if system else "New external system"
    list_url = reverse("external_systems:list")
    return render(
        request,
        "external_systems/system_form.html",
        {
            **roles,
            "page_title": title,
            "submit_label": "Save changes" if system else "Create external system",
            "form": form,
            "object": system,
            "retired_notice": RETIRED,
            "crumbs": [(TITLE, list_url), (title, None)],
            "cancel_url": list_url,
        },
    )


def _page_url(case_pk):
    return reverse("external_systems:images", args=[case_pk])


def _case_reading(request, case_pk, *, clinical=False):
    """The reader and the case's facts, read together. A clinical case has no slides, so only the
    identifiers pages open for one (`clinical`)."""
    reader = reading_account(request)
    facts = case_facts(reader, case_pk, clinical=clinical)
    if facts is None:
        raise Http404("No such case.")
    return reader, facts


def _reading(request, case_pk):
    """The reader, the case's facts and its slides with their links, read together."""
    reader, facts = _case_reading(request, case_pk)
    return reader, facts, with_images(case_slides(reader, case_pk))


def _crumbs(facts, page, current=None):
    """`page`: the case's page (IMAGES or IDENTIFIERS); `current`: a form opened from it."""
    title, route = page
    crumbs = [
        ("Cases", reverse("cases:list")),
        (facts.number, reverse("cases:detail", args=[facts.pk])),
    ]
    if current is None:
        return [*crumbs, (title, None)]
    return [*crumbs, (title, reverse(route, args=[facts.pk])), (current, None)]


def _only(queryset):
    """The one record a form can choose for the reader, or None."""
    found = list(queryset[:2])
    return found[0].pk if len(found) == 1 else None


def _note(request, facts):
    access.note(request, AccessKind.RECORD, target=Case(pk=facts.pk), patient_id=facts.patient_pk)


@transaction.non_atomic_requests
@login_required
@require_GET
def case_images(request, case_pk):
    with one_reading():
        reader, facts, slides = _reading(request, case_pk)
        linker = can_link(reader)
        context = {
            "page_title": f"Slide images of {facts.number}",
            "crumbs": _crumbs(facts, IMAGES),
            "case": facts,
            "slides": slides,
            "can_link": linker,
            "can_add": linker and active_systems().exists(),
            "history": image_history(slides),
            **menu_reading(request, reader),
        }
    _note(request, facts)
    return render(request, "external_systems/case_images.html", context)


def _image_form(
    request,
    case_pk,
    *,
    title,
    find,
    form_class,
    initial,
    call,
    done,
    submit_label,
    linked,
    gone=lambda slides: False,
):
    """An action form on one slide of the case. `find(slides)` gives the slide, or None. `linked`:
    whether the action needs a slide that has a link, or one that has none. `gone(slides)`: whether
    a colleague removed the link meanwhile."""
    require_linker(request.user)
    form = form_class(request.POST) if request.method == "POST" else None
    if form is not None and form.is_valid() and _save(form, call):
        messages.success(request, done)
        return redirect(_page_url(case_pk))
    with one_reading():
        reader, facts, slides = _reading(request, case_pk)
        require_linker(reader)
        slide = find(slides)
        if slide is None:
            if not gone(slides):
                raise Http404("No such slide or image link.")
            messages.info(request, services.ALREADY_REMOVED)
            return redirect(_page_url(case_pk))
        if form is None:
            if slide.image and not linked:
                messages.info(request, services.ONE_LINK)
                return redirect(_page_url(case_pk))
            form = form_class(initial=initial())
        title = title.format(slide=slide.code)
        context = {
            "page_title": title,
            "crumbs": _crumbs(facts, IMAGES, title),
            "case": facts,
            "slide": slide,
            "form": form,
            "cancel_url": _page_url(case_pk),
            "submit_label": submit_label,
            **menu_reading(request, reader),
        }
    _note(request, facts)
    return render(request, "external_systems/image_form.html", context)


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def image_add(request, case_pk, slide_pk):
    return _image_form(
        request,
        case_pk,
        title="Link an image to slide {slide}",
        find=lambda slides: next((slide for slide in slides if slide.pk == slide_pk), None),
        form_class=ImageForm,
        initial=lambda: {"system": _only(active_systems())},
        call=lambda data: services.add_image(
            actor=request.user,
            case_id=case_pk,
            slide_id=slide_pk,
            system_id=data["system"].pk,
            address=data["address"],
        ),
        done="Image linked. Open it to check that it shows this slide.",
        submit_label="Link image",
        linked=False,
    )


@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def image_remove(request, case_pk, image_pk):
    return _image_form(
        request,
        case_pk,
        title="Remove image link from slide {slide}",
        find=lambda slides: next(
            (slide for slide in slides if slide.image and slide.image.pk == image_pk), None
        ),
        form_class=ImageRemovalForm,
        initial=lambda: None,
        call=lambda data: services.remove_image(
            actor=request.user, case_id=case_pk, image_id=image_pk, reason=data["reason"]
        ),
        done="Image link removed. It stays in the image history.",
        submit_label="Remove image link",
        linked=True,
        gone=lambda slides: was_removed(slides, image_pk),
    )


@handles_patient_information
@transaction.non_atomic_requests
@login_required
@require_GET
def identifiers(request, case_pk):
    with one_reading():
        reader, facts = _case_reading(request, case_pk, clinical=True)
        recorded = case_identifiers(case_pk)
        keeper = can_accession(reader)
        # What has to be set up before one can be added, or "".
        missing = ""
        if keeper and not active_systems().exists():
            missing = "An administrator needs to add the other system in External systems first."
        elif keeper and not case_schemes().exists():
            missing = (
                "A laboratory supervisor needs to add an identifier scheme used for cases, such "
                "as Order number, in Identifier schemes first."
            )
        context = {
            "page_title": f"Other system identifiers of {facts.number}",
            "crumbs": _crumbs(facts, IDENTIFIERS),
            "case": facts,
            "identifiers": [row for row in recorded if row.removed_at is None],
            "can_change": keeper,
            "missing": missing,
            "history": identifier_history(recorded),
            **menu_reading(request, reader),
        }
    _note(request, facts)
    return render(request, "external_systems/case_identifiers.html", context)


def _identifier_form(
    request, case_pk, *, title, form_class, call, done, submit_label, identifier_pk=None
):
    """Add an identifier to the case, or remove the one given."""
    require_accessioner(request.user)
    page_url = reverse("external_systems:identifiers", args=[case_pk])
    form = form_class(request.POST) if request.method == "POST" else None
    if form is not None and form.is_valid() and _save(form, call):
        messages.success(request, done)
        return redirect(page_url)
    with one_reading():
        reader, facts = _case_reading(request, case_pk, clinical=True)
        require_accessioner(reader)
        identifier = None
        if identifier_pk is not None:
            recorded = {row.pk: row for row in case_identifiers(case_pk)}
            identifier = recorded.get(identifier_pk)
            if identifier is None:
                raise Http404("No such identifier.")
            if identifier.removed_at is not None:
                messages.info(request, services.IDENTIFIER_REMOVED)
                return redirect(page_url)
        if form is None:
            form = form_class(
                initial={"system": _only(active_systems()), "scheme": _only(case_schemes())}
                if identifier is None
                else None
            )
        context = {
            "page_title": title,
            "crumbs": _crumbs(facts, IDENTIFIERS, title),
            "case": facts,
            "identifier": identifier,
            "form": form,
            "cancel_url": page_url,
            "submit_label": submit_label,
            **menu_reading(request, reader),
        }
    _note(request, facts)
    return render(request, "external_systems/identifier_form.html", context)


@handles_patient_information
@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def identifier_add(request, case_pk):
    return _identifier_form(
        request,
        case_pk,
        title="Add an identifier from another system",
        form_class=IdentifierForm,
        call=lambda data: services.add_identifier(
            actor=request.user,
            case_id=case_pk,
            system_id=data["system"].pk,
            scheme_id=data["scheme"].pk,
            value=data["value"],
        ),
        done="Identifier added.",
        submit_label="Add identifier",
    )


@handles_patient_information
@transaction.non_atomic_requests
@login_required
@require_http_methods(["GET", "POST"])
def identifier_remove(request, case_pk, identifier_pk):
    return _identifier_form(
        request,
        case_pk,
        title="Remove an identifier from another system",
        form_class=IdentifierRemovalForm,
        call=lambda data: services.remove_identifier(
            actor=request.user,
            case_id=case_pk,
            identifier_id=identifier_pk,
            reason=data["reason"],
        ),
        done="Identifier removed. It stays in the identifier history.",
        submit_label="Remove identifier",
        identifier_pk=identifier_pk,
    )
