"""Demonstration seed for client organizations, sites, contacts and portal accounts
(core.seeding). Synthetic data only: names use "Example" or "Synthetic", emails end in
.example.invalid, phone numbers are 555-01xx. Everything is written through the audited services.

The organizations cover the kinds of client that send work to a pathology laboratory: a
dermatology practice, a gastroenterology practice with an endoscopy suite, a women's health
clinic, a community hospital with two sites that belongs to a health system, a referring
laboratory and an inactive former client. demo_client sees its whole organization;
demo_client_site is narrowed to the hospital's surgery center, with a last day
(PORTAL_LAST_DAYS). No patients: there is no patient record yet.

The starter identifier schemes (clients.setup), and ordering clinicians at those organizations:
family names begin "Example-", so they read as invented wherever they are shown, and identifier
values cannot be real ones (national provider numbers begin with 0, registration numbers with
DEMO-). Two clinicians at different clients share a client's own number, confirmed as different
people; one identifier written wrongly was deactivated and the right one added; one clinician has
retired.
"""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from accounts.grant_ends import later_today
from accounts.models import User

from .clinicians import (
    DuplicateIdentifier,
    add_affiliation,
    add_identifier,
    create_clinician,
    update_clinician,
    update_identifier,
)
from .models import Client, ClientContact, ClientSite, IdentifierScheme
from .services import (
    add_contact,
    create_client,
    create_site,
    hold_directory,
    set_portal_access,
    update_client,
)
from .setup import load_starter_schemes

# The staff account the seed acts as: a role that manages client organizations and clinicians.
SEED_ACTOR = "demo_client_services"
# The account the starter identifier schemes are attributed to: the role that keeps them.
SCHEME_ACTOR = "demo_supervisor"

# (organization fields, parent account code or None,
#  sites: ((code, name, kind, phone), ...),
#  contacts: ((name, role, email, phone, responsibilities, site codes), ...))
DEMO_CLIENTS = (
    (
        {
            "name": "Example Dermatology Associates",
            "account_number": "EXDERM",
            "organization_type": "physician_practice",
            "specialty": "Dermatology",
            "email": "office@derm.example.invalid",
            "phone": "555-0100",
            "address_line1": "100 Example Street",
            "city": "Exampleville",
            "region": "NY",
            "postal_code": "00000",
            "notes": "Synthetic dermatology practice for demonstration.",
        },
        None,
        (
            ("MAIN", "Main office", "office", "555-0102"),
            ("NORTH", "Northside office", "office", "555-0103"),
        ),
        (
            (
                "Synthetic Practice Manager",
                "Practice manager",
                "manager@derm.example.invalid",
                "",
                ["ordering", "results"],
                (),
            ),
            (
                "Synthetic Billing Coordinator",
                "Billing",
                "billing@derm.example.invalid",
                "555-0101",
                ["billing"],
                ("MAIN",),
            ),
        ),
    ),
    (
        {
            "name": "Example Digestive Health Practice",
            "account_number": "EXGI",
            "organization_type": "physician_practice",
            "specialty": "Gastroenterology",
            "email": "office@gi.example.invalid",
            "phone": "555-0110",
            "address_line1": "12 Sample Avenue",
            "city": "Sampletown",
            "region": "PA",
            "postal_code": "00000",
            "notes": "Synthetic gastroenterology practice with its own endoscopy suite.",
        },
        None,
        (("ENDO", "Endoscopy suite", "surgery_center", "555-0112"),),
        (
            (
                "Synthetic Office Manager",
                "Office manager",
                "office@gi.example.invalid",
                "555-0111",
                ["ordering", "results", "billing"],
                (),
            ),
            (
                "Synthetic Endoscopy Nurse Lead",
                "Endoscopy nurse lead",
                "endoscopy@gi.example.invalid",
                "555-0113",
                ["logistics"],
                ("ENDO",),
            ),
        ),
    ),
    (
        {
            "name": "Example Women's Health Clinic",
            "account_number": "EXWHC",
            "organization_type": "clinic",
            "specialty": "Women's health",
            "phone": "555-0120",
            "address_line1": "40 Example Road",
            "city": "Exampleville",
            "region": "NY",
            "postal_code": "00000",
            "notes": "Synthetic clinic that sends gynecological cytology and biopsies.",
        },
        None,
        (("CLINIC", "Clinic", "office", "555-0121"),),
        (
            (
                "Synthetic Clinic Coordinator",
                "Clinic coordinator",
                "coordinator@whc.example.invalid",
                "555-0122",
                ["ordering", "results"],
                (),
            ),
        ),
    ),
    (
        {
            "name": "Example Health System",
            "account_number": "EXHS",
            "organization_type": "hospital",
            "email": "contracts@health.example.invalid",
            "phone": "555-0130",
            "city": "Sampletown",
            "region": "PA",
            "notes": "Synthetic health system for demonstration; parent of Example Community "
            "Hospital.",
        },
        None,
        (),
        (),
    ),
    (
        {
            "name": "Example Community Hospital",
            "account_number": "EXCH",
            "organization_type": "hospital",
            "phone": "555-0131",
            "address_line1": "5 Example Boulevard",
            "city": "Sampletown",
            "region": "PA",
            "postal_code": "00000",
            "notes": "Synthetic small hospital whose surgical pathology the laboratory provides.",
        },
        "EXHS",
        (
            ("MAIN", "Main campus", "hospital", "555-0132"),
            ("SURG", "Outpatient surgery center", "surgery_center", "555-0133"),
        ),
        (
            (
                "Synthetic Surgical Services Coordinator",
                "Surgical services coordinator",
                "surgery@hospital.example.invalid",
                "555-0134",
                ["ordering", "logistics"],
                ("SURG",),
            ),
            (
                "Synthetic Health Information Office",
                "Health information management",
                "him@hospital.example.invalid",
                "555-0135",
                ["results", "general"],
                (),
            ),
        ),
    ),
    (
        {
            "name": "Example Reference Laboratory",
            "account_number": "EXREF",
            "organization_type": "referring_lab",
            "email": "sendouts@reflab.example.invalid",
            "phone": "555-0140",
            "city": "Exampleville",
            "region": "NY",
            "notes": "Synthetic laboratory that refers consultation and special-stain work.",
        },
        None,
        (("LAB", "Laboratory", "laboratory", "555-0141"),),
        (
            (
                "Synthetic Send-out Coordinator",
                "Send-out coordinator",
                "sendouts@reflab.example.invalid",
                "555-0142",
                ["ordering", "results", "quality"],
                (),
            ),
        ),
    ),
    (
        {"name": "Example Former Client", "account_number": "EXOLD", "city": "Exampleville"},
        None,
        (),
        (),
    ),
)
INACTIVE = "EXOLD"
# Portal accounts: (username, last name, email, account code, linked contact email, site codes or
# None for the whole organization). Each is "Demo" and its client's name, so staff can tell which
# one acted.
DEMO_PORTAL_ACCOUNTS = (
    (
        "demo_client",
        "Dermatology Associates",
        "client@derm.example.invalid",
        "EXDERM",
        "manager@derm.example.invalid",
        None,
    ),
    (
        "demo_client_site",
        "Community Hospital",
        "client@hospital.example.invalid",
        "EXCH",
        "surgery@hospital.example.invalid",
        ("SURG",),
    ),
)


# Portal accounts whose access has a last day, so many days after the seed's day
# (core.seeding.SeedContext.day): the demonstration, reset each day, shows an end to come.
PORTAL_LAST_DAYS = {"demo_client_site": 90}


# Ordering clinicians: (family name, given names, credentials, phone, fax, email, urgent contact,
# urgent contact note, organizations as ((account code, site code or None), ...), identifiers as
# ((scheme code, value), ...), whether still active). Invented, like every seeded record.
DEMO_CLINICIANS = (
    (
        "Example-Hale",
        "Avery",
        "MD",
        "555-0150",
        "555-0151",
        "ahale@derm.example.invalid",
        "phone",
        "Office line, weekdays 08:00 to 17:00",
        (("EXDERM", None),),
        (("NPN", "0000000101"), ("CLIENT", "D-07")),
        True,
    ),
    (
        "Example-Moreno",
        "Jordan",
        "PA-C",
        "555-0152",
        "",
        "jmoreno@derm.example.invalid",
        "email",
        "",
        (("EXDERM", "NORTH"),),
        (("CLIENT", "D-12"),),
        True,
    ),
    (
        "Example-Okafor",
        "Priya",
        "MD",
        "555-0153",
        "555-0154",
        "",
        "fax",
        "",
        (("EXGI", None), ("EXGI", "ENDO")),
        (("NPN", "0000000102"), ("REG", "DEMO-REG-4821")),
        True,
    ),
    (
        "Example-Lindqvist",
        "Samuel",
        "DO",
        "555-0155",
        "",
        "slindqvist@whc.example.invalid",
        "other",
        "Ask the clinic for the nurse line",
        (("EXWHC", None),),
        (("NPN", "0000000103"),),
        True,
    ),
    (
        "Example-Tanaka",
        "Mei",
        "MD",
        "555-0156",
        "555-0157",
        "mtanaka@hospital.example.invalid",
        "phone",
        "Through the hospital operator at any hour",
        (("EXCH", "SURG"), ("EXCH", "MAIN")),
        (("NPN", "0000000104"), ("CLIENT", "D-07")),
        True,
    ),
    (
        "Example-Novak",
        "Tomas",
        "MD",
        "555-0158",
        "",
        "tnovak@reflab.example.invalid",
        "email",
        "",
        (("EXREF", None),),
        (("REG", "DEMO-REG-5130"),),
        True,
    ),
    (
        "Example-Reyes",
        "Lucia",
        "MD",
        "555-0159",
        "",
        "",
        "",
        "",
        (("EXCH", "MAIN"),),
        (("NPN", "0000000105"),),
        False,
    ),
)
# An identifier written wrongly at first: (family name, scheme code, the wrong value). Recorded,
# then deactivated with a reason, before the right one is added.
DEMO_CORRECTED_IDENTIFIER = ("Example-Okafor", "REG", "DEMO-REG-4812")
DEMO_REASON = "Demonstration seed"


def seed_setup(ctx):
    """The starter identifier schemes, when the laboratory has none of their codes or names: a
    reset has lost them, and a laboratory's own schemes are never changed."""
    from accounts.models import User

    actor = User.objects.filter(username=SCHEME_ACTOR).first()
    if actor is None:
        return
    hold_actor(actor)
    created, skipped = load_starter_schemes(actor=actor, reason=DEMO_REASON)
    if ctx.stdout is not None and skipped:
        ctx.stdout.write(
            f"Left out {len(skipped)} starter identifier schemes the laboratory's own refuse."
        )


def portal_account_fields(username, last_name, email):
    """A demonstration portal account's name and address, as the seed creates it (and as
    seed_demo checks the published password against it before writing anything)."""
    # Each portal account is named after its client.
    return {"username": username, "email": email, "first_name": "Demo", "last_name": last_name}


def seed_records(ctx):
    actor = User.objects.get(username=SEED_ACTOR)
    ctx.created["clients"] = _seed_clients(actor)
    left_out = _seed_clinicians(actor, ctx.created["clients"])
    if ctx.stdout is not None and left_out:
        ctx.stdout.write(
            f"Left out {left_out} demonstration clinicians the laboratory's records refuse."
        )
    for username, last_name, email, account, contact_email, site_codes in DEMO_PORTAL_ACCOUNTS:
        client = Client.objects.filter(account_number=account).first()
        if client is None:
            # The database held other organizations before the seed, so it created none of its
            # own (_seed_clients): there is no demonstration organization to open a portal for.
            continue
        fields = portal_account_fields(username, last_name, email)
        portal_user, new = User.objects.get_or_create(
            username=fields.pop("username"), defaults={**fields, "client": client}
        )
        if new:
            portal_user.set_password(ctx.password)
            portal_user.save()
        if not hasattr(portal_user, "portal_access"):
            days = PORTAL_LAST_DAYS.get(username)
            set_portal_access(
                actor=actor,
                user_id=portal_user.pk,
                expected_client_id=client.pk,
                contact=ClientContact.objects.get(client=client, email=contact_email),
                whole_organization=site_codes is None,
                sites=list(ClientSite.objects.filter(client=client, code__in=site_codes or ())),
                last_day=(ctx.day or later_today()) + timedelta(days=days) if days else None,
            )


def _seed_clients(actor):
    """Create the synthetic client organizations once, through the audited services. Returns
    those created in this run by account code (none when they already existed)."""
    created = {}
    # The actor, then the directory lock, before deciding: a change creating organizations under
    # way is waited for and its organizations seen (clients.services.hold_directory).
    hold_actor(actor)
    hold_directory()
    if Client.objects.exists():
        return created
    for fields, parent_code, sites, contacts in DEMO_CLIENTS:
        parent = created[parent_code] if parent_code else None  # created above, in this run
        client = create_client(
            actor=actor, reason="Demonstration seed", parent=parent, account_owner=actor, **fields
        )
        created[fields["account_number"]] = client
        by_code = {}
        for code, name, kind, phone in sites:
            by_code[code] = create_site(
                actor=actor, client_id=client.pk, code=code, name=name, kind=kind, phone=phone
            )
        for name, role, email, phone, responsibilities, site_codes in contacts:
            add_contact(
                actor=actor,
                client_id=client.pk,
                name=name,
                role=role,
                email=email,
                phone=phone,
                responsibilities=responsibilities,
                sites=[by_code[code] for code in site_codes],
            )
        if fields["account_number"] == INACTIVE:
            update_client(
                actor=actor,
                client_id=client.pk,
                expected_revision=client.revision,
                reason="Demonstration seed: no longer a client",
                is_active=False,
            )
    return created


def _confirmed(call):
    """Run `call` (a function taking the confirmation keywords); when it finds an identifier
    another clinician holds, confirm the notice it issued and run it again, as a person ticking
    "save anyway" does."""
    try:
        return call()
    except DuplicateIdentifier as duplicate:
        return call(confirm_duplicates=True, confirmation=duplicate.confirmation)


def _seed_clinicians(actor, created):
    """Record the demonstration clinicians at the organizations this run created (`created`, by
    account code), each in its own savepoint through the audited services. A clinician whose
    organization, site or scheme is missing, or that the laboratory's records refuse, is left out.
    Returns how many were left out."""
    if not created:
        return 0
    schemes = {
        scheme.code: scheme
        for scheme in IdentifierScheme.objects.filter(
            kind=IdentifierScheme.Kind.CLINICIAN, is_active=True
        )
    }
    left_out = 0
    for (
        family,
        given,
        credentials,
        phone,
        fax,
        email,
        urgent,
        urgent_note,
        places,
        identifiers,
        active,
    ) in DEMO_CLINICIANS:
        try:
            with transaction.atomic():
                _seed_clinician(
                    actor,
                    created,
                    schemes,
                    details={
                        "family_name": family,
                        "given_names": given,
                        "credentials": credentials,
                        "phone": phone,
                        "fax": fax,
                        "email": email,
                        "urgent_contact": urgent,
                        "urgent_contact_note": urgent_note,
                        "notes": "Synthetic clinician for demonstration.",
                    },
                    places=places,
                    identifiers=identifiers,
                    active=active,
                )
        except ValidationError, KeyError:
            left_out += 1
    return left_out


def _place(created, code, site_code):
    client = created[code]
    site = ClientSite.objects.get(client=client, code=site_code) if site_code else None
    return client.pk, site.pk if site else None


def _seed_clinician(actor, created, schemes, *, details, places, identifiers, active):
    client_id, site_id = _place(created, *places[0])
    first = [(schemes[code], value) for code, value in identifiers[:1]]
    clinician = _confirmed(
        lambda **confirm: create_clinician(
            actor=actor,
            client_id=client_id,
            site_id=site_id,
            identifiers=first,
            reason=DEMO_REASON,
            **confirm,
            **details,
        )
    )
    for code, site_code in places[1:]:
        client_id, site_id = _place(created, code, site_code)
        add_affiliation(
            actor=actor, clinician_id=clinician.pk, client_id=client_id, site_id=site_id
        )
    wrong_family, wrong_scheme, wrong_value = DEMO_CORRECTED_IDENTIFIER
    for code, value in identifiers[1:]:
        if details["family_name"] == wrong_family and code == wrong_scheme:
            wrong = add_identifier(
                actor=actor, clinician_id=clinician.pk, scheme=schemes[code], value=wrong_value
            )
            update_identifier(
                actor=actor,
                identifier_id=wrong.pk,
                expected_revision=wrong.revision,
                reason="Demonstration seed: two digits transposed on the requisition",
                is_active=False,
            )
        _confirmed(
            lambda code=code, value=value, **confirm: add_identifier(
                actor=actor, clinician_id=clinician.pk, scheme=schemes[code], value=value, **confirm
            )
        )
    if not active:
        clinician.refresh_from_db()
        update_clinician(
            actor=actor,
            clinician_id=clinician.pk,
            expected_revision=clinician.revision,
            reason="Demonstration seed: retired from practice",
            is_active=False,
        )
