"""What can be imported and exported: one kind of file each for client organizations, clinicians,
case types, procedures, fixatives and stains.

A kind names its columns, finds the record a row is about, shows a record as the cells of a row,
and saves a row through the services its pages use, which check the role, validate, lock and audit
(clients.services, clients.clinicians, catalog.services). A cell is compared with the record's own
cell, so an exported file changes nothing when it is imported again.

Left out of the files, and named on the import page: an organization's account owner (accounts
differ between installations), its sites and contacts; a clinician's site (the file links the
organization as a whole); and the mark of the default stain. An import adds a clinician's
identifiers and organizations and never takes one away.
"""

from collections import Counter
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db.models.functions import Lower

from catalog import services as catalog
from catalog.models import CaseKind, CaseType, Fixative, Procedure, Stain, StainKind
from catalog.permissions import can_keep_catalog, require_catalog_keeper
from clients import clinicians, services
from clients.clinician_selectors import with_details
from clients.models import (
    Client,
    Clinician,
    ClinicianIdentifier,
    IdentifierScheme,
    OrganizationType,
    UrgentContact,
    identifier_key,
)
from clients.permissions import (
    can_keep_clinicians,
    can_manage_clients,
    require_client_manager,
    require_clinician_keeper,
)
from codes.loading import has_control
from jobs.locks import share_lock

from .csvfile import join_values, split_values

YES, NO = "yes", "no"
FLAGS = {"yes": YES, "true": YES, "no": NO, "false": NO}
LINES = dict.fromkeys(map(ord, "\n\t\u2028\u2029"), " ")
KEY, NEW, OPTIONAL = "key", "new", "optional"


@dataclass(frozen=True)
class Column:
    name: str
    help: str
    need: str = OPTIONAL  # KEY finds the record; NEW must be given for a new record
    field: str = ""  # the service's argument, when it is not the column's name
    choices: type | None = None
    flag: bool = False
    many: bool = False
    lines: bool = False  # may hold several lines
    capitals: bool = False
    caseless: bool = False  # capitals make no difference

    @property
    def argument(self):
        return self.field or self.name

    @property
    def format(self):
        if self.flag:
            return f"{YES} or {NO}"
        if self.choices:
            return "One of: " + ", ".join(self.choices.values)
        if self.many:
            return "One or more, separated by ;"
        return "Text"

    @property
    def requirement(self):
        if self.need == KEY:
            return "Required; finds the record"
        if self.need == NEW:
            return "Required for a new record"
        if self.flag:
            return "Optional; blank keeps it as it is"
        if self.many:
            return "Optional; adds, never removes"
        return "Optional; blank clears it"

    def read(self, text):
        """The cell in the one form it is compared and saved in, or a ValidationError."""
        if self.many:
            return split_values(text)
        if self.flag and text:
            if text.casefold() not in FLAGS:
                raise ValidationError(f"Give {YES} or {NO}.")
            return FLAGS[text.casefold()]
        if self.choices and text:
            for value, label in self.choices.choices:
                if text.casefold() in (value.casefold(), label.casefold()):
                    return value
            raise ValidationError(f"Choose one of: {', '.join(self.choices.values)}.")
        return text.upper() if self.capitals else text

    def check(self, cell):
        """Refuse a control character or, in a detail of one line, a line break in a cell about
        to be saved. A cell that is as the record has it is not checked."""
        text = " ".join(cell) if self.many else cell
        if self.lines:
            text = text.translate(LINES)
        if has_control(text):
            raise ValidationError(f"{self.name}: Remove the line break or control character.")

    def same(self, cell, before):
        return cell.casefold() == before.casefold() if self.caseless else cell == before

    def show(self, value):
        """A record's value as its cell."""
        if self.flag:
            return YES if value else NO
        return (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()

    def argument_value(self, cell):
        return cell == YES if self.flag else cell


ACTIVE = Column(
    "active",
    "Whether the record is offered for new work. A new record is active unless this says no.",
    field="is_active",
    flag=True,
)


def _arguments(columns, cells):
    return {
        column.argument: column.argument_value(cells[column.name])
        for column in columns
        if column.name in cells and not column.many
    }


def _create(columns, cells):
    """Arguments of a create service (every field, a missing one blank) and whether the new record
    is then made inactive: a service creates only active records."""
    values = _arguments(columns, {column.name: "" for column in columns} | cells)
    values.pop("is_active")
    return values, cells.get("active") == NO


class Kind:
    """What most kinds share."""

    left_out = ""  # why a record is not in the export

    def hold_related(self, rows):
        """Lock what must be locked before the rows' own records; the ids of further records of
        this kind to lock together with them."""
        return ()

    def prior(self, record, column, cell):
        """The record's value as the review shows it beside a new one."""
        return cell

    def named(self, column, cell):
        """A new cell as the review shows it."""
        return cell

    def twin(self, cells):
        """Why a new record may be one that exists, or ""."""
        return ""

    def replaced(self, record, cells):
        """Why the changes of a record may be meant for another one, or ""."""
        return ""


class ReferenceList(Kind):
    """A reference list whose records are found by their code. The database allows one active
    record of a name."""

    can, require = staticmethod(can_keep_catalog), staticmethod(require_catalog_keeper)

    def __init__(self, slug, title, noun, model, create, update, record_id, columns, example):
        self.slug, self.title, self.noun, self.model = slug, title, noun, model
        self.create, self.update, self.record_id = create, update, record_id
        code = Column(
            "code",
            "The laboratory's short code. It never changes once saved.",
            need=KEY,
            capitals=True,
        )
        name = Column("name", "The name staff see.", need=NEW)
        self.columns = (code, name, *columns, ACTIVE)
        self.example = example
        self.list_route = f"catalog:{noun.replace(' ', '-')}-list"

    def hold(self):
        catalog.hold_list(self.model)

    def label(self, cells):
        return cells["code"]

    def marks(self, cells):
        return [cells["code"]]

    def find(self, cells):
        return self.model.objects.filter(code=cells["code"]).values_list("pk", flat=True).first()

    def cells(self, record):
        return {
            column.name: column.show(getattr(record, column.argument)) for column in self.columns
        }

    def records(self):
        """Retired records first: a name one of them shares with an active record is then free
        again when the file is imported elsewhere."""
        return self.model.objects.order_by("is_active", "code"), 0

    def save(self, actor, record, cells, reason):
        if record is not None:
            self._update(actor, record, reason, **_arguments(self.columns, cells))
            return
        values, retire = _create(self.columns, cells)
        record = self.create(actor=actor, reason=reason, **values)
        if retire:
            self._update(actor, record, reason, is_active=False)

    def _update(self, actor, record, reason, **data):
        self.update(
            actor=actor,
            expected_revision=record.revision,
            reason=reason,
            **{self.record_id: record.pk},
            **data,
        )


def _organization(code):
    """The organization with this account code, letter case ignored, or None."""
    found = list(Client.objects.filter(account_number__iexact=code).exclude(account_number="")[:2])
    if len(found) > 1:
        raise ValidationError(
            f"Two organizations have the account code {code}, written with different capitals. "
            "Change one of them first."
        )
    return found[0] if found else None


def _known_organization(code):
    found = _organization(code)
    if found is None:
        raise ValidationError(f"No client organization has the account code {code}.")
    return found


class Organizations(Kind):
    slug, title, noun = "organizations", "Client organizations", "client organization"
    model, list_route = Client, "clients:client-list"
    can, require = staticmethod(can_manage_clients), staticmethod(require_client_manager)
    left_out = "without an account code"
    columns = (
        Column(
            "account_code",
            "The laboratory's short code for the organization. Capitals do not matter.",
            need=KEY,
            field="account_number",
        ),
        Column("name", "The organization's name.", need=NEW),
        Column("organization_type", "What kind of client it is.", choices=OrganizationType),
        Column("specialty", "The clinical specialty it mainly sends work for."),
        Column(
            "parent_account_code",
            "The account code of the organization it belongs to: one recorded already, or in an "
            "earlier row.",
            field="parent",
            caseless=True,
        ),
        Column("email", "The organization's shared email address."),
        Column("phone", "Main phone."),
        Column("address_line1", "Street address."),
        Column("address_line2", "Suite, building or PO box."),
        Column("city", "City."),
        Column("region", "State, province or region."),
        Column("postal_code", "Postal code."),
        Column("country", "Country."),
        Column("notes", "Internal notes. Not shown to the client.", lines=True),
        ACTIVE,
    )
    example = {
        "account_code": "EXAMPLE01",
        "name": "Example Template Clinic",
        "organization_type": "clinic",
        "email": "frontdesk@template.example.invalid",
        "phone": "555-0199",
        "address_line1": "1 Example Street",
        "city": "Exampleville",
        "notes": "Invented example row. Replace it.",
        "active": YES,
    }

    def hold(self):
        services.hold_directory()

    def hold_related(self, rows):
        """The parents the rows name and those above them, which saving a parent locks: with the
        rows' own, all are locked in one ascending order, as a sign-out locks organizations."""
        codes = {cells.get("parent_account_code", "").lower() for cells in rows} - {""}
        coded = Client.objects.annotate(code=Lower("account_number")).filter(code__in=codes)
        above, level = set(), set(coded.values_list("pk", flat=True))
        while level:
            above |= level
            parents = Client.objects.filter(pk__in=level, parent__isnull=False)
            level = set(parents.values_list("parent_id", flat=True)) - above
        return above

    def label(self, cells):
        return cells["account_code"]

    def marks(self, cells):
        return [cells["account_code"].casefold()]

    def find(self, cells):
        return getattr(_organization(cells["account_code"]), "pk", None)

    def cells(self, record):
        cells = {
            column.name: column.show(getattr(record, column.argument))
            for column in self.columns
            if column.name != "parent_account_code"
        }
        # A parent without an account code cannot be named: its cell is blank, and a blank cell
        # leaves it.
        cells["parent_account_code"] = record.parent.account_number if record.parent_id else ""
        return cells

    def prior(self, record, column, cell):
        if column.name == "parent_account_code" and record.parent_id and not cell:
            return f"{record.parent.name} (no account code)"
        return cell

    def named(self, column, cell):
        if column.name == "parent_account_code" and cell:
            return f"{cell} ({_known_organization(cell).name})"
        return cell

    def twin(self, cells):
        if Client.objects.filter(name__iexact=cells.get("name", "")).exists():
            return "Another client organization already has this name."
        return ""

    def records(self):
        """Every organization with an account code, parents before the organizations in them."""
        found = Client.objects.select_related("parent").order_by("name", "pk")
        waiting = [row for row in found if row.account_number]
        left_out = len(found) - len(waiting)
        ordered, placed = [], set()
        coded = {row.pk for row in waiting}
        while waiting:
            ready = [r for r in waiting if r.parent_id not in coded or r.parent_id in placed]
            if not ready:  # a loop the services never save
                ready = waiting
            ordered += ready
            placed.update(row.pk for row in ready)
            waiting = [row for row in waiting if row.pk not in placed]
        return ordered, left_out

    def save(self, actor, record, cells, reason):
        if cells.get("parent_account_code"):
            cells = {
                **cells,
                "parent_account_code": _known_organization(cells["parent_account_code"]),
            }
        if record is not None:
            data = _arguments(self.columns, cells)
        else:
            data, deactivate = _create(self.columns, cells)
        if "parent" in data:
            data["parent"] = data["parent"] or None
        if record is None:
            record = services.create_client(actor=actor, reason=reason, **data)
            if not deactivate:
                return
            data = {"is_active": False}
        services.update_client(
            actor=actor,
            client_id=record.pk,
            expected_revision=record.revision,
            reason=reason,
            **data,
        )


HELD_ELSEWHERE = (
    "Another active clinician holds one of these identifiers under the same scheme. Add or "
    "reactivate it on the clinician's page, where you can confirm it is a different clinician."
)


class Clinicians(Kind):
    slug, title, noun = "clinicians", "Clinicians", "clinician"
    model, list_route = Clinician, "clinicians:list"
    can, require = staticmethod(can_keep_clinicians), staticmethod(require_clinician_keeper)
    left_out = "without an active identifier"
    columns = (
        Column(
            "identifiers",
            "The code of an identifier scheme, a colon and the identifier, such as NPN:0000000000.",
            need=KEY,
            many=True,
        ),
        Column("family_name", "Family name.", need=NEW),
        Column("given_names", "Given names."),
        Column("credentials", "As written after the name, such as MD."),
        Column(
            "account_codes",
            "The account codes of the client organizations the clinician works at. A new clinician "
            "needs one.",
            many=True,
        ),
        Column("phone", "Phone."),
        Column("fax", "Fax."),
        Column("email", "Email."),
        Column(
            "urgent_contact",
            "How to reach the clinician first about an urgent finding.",
            choices=UrgentContact,
        ),
        Column("urgent_contact_note", "When or how to reach them."),
        Column(
            "notes",
            "Kept in the history as written. Leave out names, contact details and patient details.",
            lines=True,
        ),
        ACTIVE,
    )
    example = {
        "identifiers": "NPN:0000000000",
        "family_name": "Example",
        "given_names": "Pat",
        "credentials": "MD",
        "account_codes": "EXAMPLE01",
        "phone": "555-0198",
        "urgent_contact": "phone",
        "notes": "Invented example row. Replace it.",
        "active": YES,
    }

    def hold(self):
        services.hold_directory()  # account codes stay as they are read
        clinicians.hold_identifiers()

    def hold_related(self, rows):
        """The organizations the rows name, before their clinicians: the order the clinicians'
        own pages lock them in."""
        codes = {code.lower() for cells in rows for code in cells.get("account_codes", ())}
        found = Client.objects.annotate(code=Lower("account_number")).filter(code__in=codes - {""})
        share_lock(Client, list(found.values_list("pk", flat=True)))
        return ()

    def label(self, cells):
        return join_values(cells["identifiers"])

    def _parsed(self, cells):
        """[(scheme code, value)] of the row's identifiers."""
        pairs = []
        for written in cells["identifiers"]:
            code, colon, value = written.partition(":")
            if not colon or not identifier_key(value):
                raise ValidationError(
                    f"identifiers: write {written} as the scheme's code, a colon and the "
                    "identifier."
                )
            pairs.append((clinicians.normalise_code(code), value.strip()))
        return pairs

    def marks(self, cells):
        return [(code, identifier_key(value)) for code, value in self._parsed(cells)]

    def _scheme(self, code):
        scheme = IdentifierScheme.objects.filter(
            kind=IdentifierScheme.Kind.CLINICIAN, code=code
        ).first()
        if scheme is None:
            raise ValidationError(
                f"identifiers: no identifier scheme for clinicians has the code {code}."
            )
        return scheme

    def find(self, cells):
        """The clinician who holds most of the row's identifiers. Of several who hold as many (a
        client's own number that another client gave too), the one the row names. Being active
        does not decide: the row may be about the other one."""
        held = Counter()
        for code, value in dict.fromkeys(self._parsed(cells)):
            held.update(
                ClinicianIdentifier.objects.filter(
                    is_active=True, scheme=self._scheme(code), value_key=identifier_key(value)
                ).values_list("clinician_id", flat=True)
            )
        most = max(held.values(), default=0)
        best = [pk for pk, count in held.items() if count == most]
        if len(best) > 1:
            name = {
                f"{column}__iexact": cells[column]
                for column in ("family_name", "given_names")
                if column in cells
            }
            named = Clinician.objects.filter(pk__in=best, **name).values_list("pk", flat=True)
            best = list(named) if cells.get("family_name") else []
            if len(best) != 1:
                raise ValidationError(
                    "identifiers: more than one clinician holds these identifiers. Give the name "
                    "as it is recorded, or change these clinicians on their own pages."
                )
        return best[0] if best else None

    def cells(self, record):
        if not hasattr(record, "active_identifiers"):
            record = with_details(Clinician.objects.filter(pk=record.pk)).get()
        cells = {
            column.name: column.show(getattr(record, column.argument))
            for column in self.columns
            if not column.many
        }
        cells["identifiers"] = [
            f"{held.scheme.code}:{held.value}" for held in record.active_identifiers
        ]
        cells["account_codes"] = list(
            dict.fromkeys(
                link.client.account_number
                for link in record.active_affiliations
                if link.client.account_number
            )
        )
        return cells

    def adds(self, column, cell, current):
        """The values of a cell that the clinician does not have yet."""
        if column.name == "identifiers":

            def key(written):
                code, _, value = written.partition(":")
                return clinicians.normalise_code(code), identifier_key(value)
        else:
            key = str.casefold
        have = {key(value) for value in current}
        new = {key(value): value for value in cell}
        return [value for name, value in new.items() if name not in have]

    def named(self, column, cell):
        if column.name == "account_codes":
            return join_values(f"{code} ({_known_organization(code).name})" for code in cell)
        return join_values(cell) if column.many else cell

    def twin(self, cells):
        if Clinician.objects.filter(
            family_name__iexact=cells.get("family_name", ""),
            given_names__iexact=cells.get("given_names", ""),
        ).exists():
            return "Another clinician already has this name."
        return ""

    def replaced(self, record, cells):
        names = [name for name in ("family_name", "given_names") if cells.get(name)]
        kept = any(cells[name].casefold() == getattr(record, name).casefold() for name in names)
        if cells.get("family_name") and not kept:
            return "The clinician who holds these identifiers has another name."
        return ""

    def records(self):
        held = ClinicianIdentifier.objects.filter(is_active=True).values("clinician_id")
        found = Clinician.objects.filter(pk__in=held).order_by("family_name", "given_names", "pk")
        return with_details(found), Clinician.objects.exclude(pk__in=held).count()

    def save(self, actor, record, cells, reason):
        try:
            self._save(actor, record, cells, reason)
        except clinicians.DuplicateIdentifier:
            raise ValidationError(HELD_ELSEWHERE) from None

    def _save(self, actor, record, cells, reason):
        pairs = [
            (self._scheme(code), value)
            for code, value in (self._parsed(cells) if "identifiers" in cells else ())
        ]
        clients = [_known_organization(code) for code in cells.get("account_codes", ())]
        if record is None:
            if not clients:
                raise ValidationError(
                    {"account_codes": "Give an organization for a new clinician."}
                )
            details, deactivate = _create(self.columns, cells)
            record = clinicians.create_clinician(
                actor=actor,
                client_id=clients.pop(0).pk,
                identifiers=pairs,
                reason=reason,
                **details,
            )
            pairs = []
            details = {"is_active": False} if deactivate else {}
        else:
            details = _arguments(self.columns, cells)
        # Links and identifiers are added to an active clinician only: a reactivation comes before
        # them and a deactivation after them.
        last = {"is_active": False} if details.get("is_active") is False else {}
        first = {name: value for name, value in details.items() if name not in last}
        if first:
            record = self._update(actor, record, reason, first)
        for client in clients:
            clinicians.add_affiliation(
                actor=actor, clinician_id=record.pk, client_id=client.pk, reason=reason
            )
        for scheme, value in pairs:
            clinicians.add_identifier(
                actor=actor, clinician_id=record.pk, scheme=scheme, value=value, reason=reason
            )
        if last:
            self._update(actor, record, reason, last)

    def _update(self, actor, record, reason, data):
        return clinicians.update_clinician(
            actor=actor,
            clinician_id=record.pk,
            expected_revision=record.revision,
            reason=reason,
            **data,
        )


CASE_TYPES = ReferenceList(
    "case-types",
    "Case types",
    "case type",
    CaseType,
    catalog.create_case_type,
    catalog.update_case_type,
    "case_type_id",
    (
        Column("kind", "The kind of work its cases are.", need=NEW, choices=CaseKind),
        Column(
            "prefix",
            "One to three capital letters that start its case numbers. Never changes once a case "
            "uses it.",
            need=NEW,
            capitals=True,
        ),
    ),
    {"code": "EXAMPLE", "name": "Example case type", "kind": "surgical", "prefix": "EX"},
)
PROCEDURES = ReferenceList(
    "procedures",
    "Procedures",
    "procedure",
    Procedure,
    catalog.create_procedure,
    catalog.update_procedure,
    "procedure_id",
    (),
    {"code": "EXAMPLE", "name": "Example procedure"},
)
FIXATIVES = ReferenceList(
    "fixatives",
    "Fixatives",
    "fixative",
    Fixative,
    catalog.create_fixative,
    catalog.update_fixative,
    "fixative_id",
    (),
    {"code": "EXAMPLE", "name": "Example fixative"},
)
STAINS = ReferenceList(
    "stains",
    "Stains",
    "stain",
    Stain,
    catalog.create_stain,
    catalog.update_stain,
    "stain_id",
    (
        Column("kind", "What kind of stain or procedure it is.", need=NEW, choices=StainKind),
        Column("needs_control", "Whether each run needs a control slide.", flag=True),
        Column("note", "Note for staff. Do not name a patient.", lines=True),
        Column("clone", "For ihc and ish only. Leave out patient details."),
        Column("supplier", "For ihc and ish only. Leave out patient details."),
        Column(
            "protocol_note",
            "Staff note for ihc and ish only. Leave out patient details.",
            lines=True,
        ),
    ),
    {"code": "EXAMPLE", "name": "Example stain", "kind": "special", "needs_control": YES},
)
KINDS = (Organizations(), Clinicians(), CASE_TYPES, PROCEDURES, FIXATIVES, STAINS)
BY_SLUG = {kind.slug: kind for kind in KINDS}


def allowed_kinds(user):
    """The kinds this account may import and export: those whose records it keeps."""
    return [kind for kind in KINDS if kind.can(user)]
