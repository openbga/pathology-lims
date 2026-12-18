"""Look-ups of the laboratory's set-up: case types, procedures, fixatives, priorities, stains and
client organizations. None carries patient information, so no setting gates them beyond assistant
access itself.

Each applies the rule of the page that shows the same records: every staff role reads Reference
data (catalog.views) and Clients (clients.views). Each list comes in pages in the order its page
shows, and each row carries the address of its page. A stain's note and marker details, and a
client's contacts, addresses and internal notes, are text people wrote and are not returned.
"""

from accounts.roles import require_staff
from catalog.models import CaseType, Fixative, Priority, Procedure, Stain
from clients.models import Client

from .models import Disclosure
from .schema import Field, Result, Tool, page

SETUP = Disclosure.SETUP
RETIRED = {
    "include_retired": {
        "type": "boolean",
        "default": False,
        "description": "Also list retired records, which stay on the records that used them.",
    }
}


def _rows(context, arguments, model, row):
    require_staff(context.user)
    query = model.objects.order_by(*model._meta.ordering)
    if not arguments["include_retired"]:
        query = query.filter(is_active=True)
    records, next_offset = page(query, arguments["offset"], arguments["limit"])
    return Result([row(context, record) for record in records], next_offset=next_offset)


def _case_types(context, arguments):
    return _rows(
        context,
        arguments,
        CaseType,
        lambda context, record: {
            "code": record.code,
            "name": record.name,
            "kind": record.get_kind_display(),
            "prefix": record.prefix,
            "active": record.is_active,
            "url": context.url("catalog:case-type-detail", record.pk),
        },
    )


def _procedures(context, arguments):
    return _rows(
        context,
        arguments,
        Procedure,
        lambda context, record: {
            "code": record.code,
            "name": record.name,
            "active": record.is_active,
            "url": context.url("catalog:procedure-detail", record.pk),
        },
    )


def _fixatives(context, arguments):
    return _rows(
        context,
        arguments,
        Fixative,
        lambda context, record: {
            "code": record.code,
            "name": record.name,
            "active": record.is_active,
            "url": context.url("catalog:fixative-detail", record.pk),
        },
    )


def _priorities(context, arguments):
    return _rows(
        context,
        arguments,
        Priority,
        lambda context, record: {
            "code": record.code,
            "name": record.name,
            "default": record.is_default,
            "active": record.is_active,
            "url": context.url("catalog:priority-detail", record.pk),
        },
    )


def _stains(context, arguments):
    return _rows(
        context,
        arguments,
        Stain,
        lambda context, record: {
            "code": record.code,
            "name": record.name,
            "kind": record.get_kind_display(),
            "needs_control": record.needs_control,
            "default": record.is_default,
            "active": record.is_active,
            "url": context.url("catalog:stain-detail", record.pk),
        },
    )


def _clients(context, arguments):
    return _rows(
        context,
        arguments,
        Client,
        lambda context, record: {
            "name": record.name,
            "code": record.account_number,
            "active": record.is_active,
            "url": context.url("clients:client-detail", record.pk),
        },
    )


def _fields(**extra):
    return {
        "code": Field("Code", SETUP),
        "name": Field("Name", SETUP),
        **extra,
        "active": Field("Active", SETUP, "boolean"),
        "url": Field("Page in the application", SETUP),
    }


TOOLS = (
    Tool(
        "list_case_types",
        "List case types",
        "List the kinds of case the laboratory accessions, with the kind of work and the prefix "
        "of their case numbers, by name.",
        RETIRED,
        _fields(kind=Field("Kind of work", SETUP), prefix=Field("Case number prefix", SETUP)),
        _case_types,
        many=True,
        order="name",
    ),
    Tool(
        "list_procedures",
        "List procedures",
        "List the procedures by which a specimen part is obtained, by name.",
        RETIRED,
        _fields(),
        _procedures,
        many=True,
        order="name",
    ),
    Tool(
        "list_fixatives",
        "List fixatives",
        "List the fixatives a specimen part can arrive in, by name.",
        RETIRED,
        _fields(),
        _fixatives,
        many=True,
        order="name",
    ),
    Tool(
        "list_priorities",
        "List priorities",
        "List the priorities in the laboratory's order, with the one a new case gets by default.",
        RETIRED,
        _fields(default=Field("Default for a new case", SETUP, "boolean")),
        _priorities,
        many=True,
        order="the laboratory's order",
    ),
    Tool(
        "list_stains",
        "List stains",
        "List the stains and procedures performed on blocks and slides, by name, with whether "
        "each run needs a control slide and which one a new block gets by default.",
        RETIRED,
        _fields(
            kind=Field("Kind of stain", SETUP),
            needs_control=Field("Needs a control slide", SETUP, "boolean"),
            default=Field("Default for a new block", SETUP, "boolean"),
        ),
        _stains,
        many=True,
        order="name",
    ),
    Tool(
        "list_client_organizations",
        "List client organizations",
        "List the organizations that send work to the laboratory, by name, with the "
        "laboratory's account code for each.",
        RETIRED,
        {
            "name": Field("Name", SETUP),
            "code": Field("Account code", SETUP),
            "active": Field("Active", SETUP, "boolean"),
            "url": Field("Page in the application", SETUP),
        },
        _clients,
        many=True,
        order="name",
    ),
)
