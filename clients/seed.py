"""Demonstration seed for client organizations, sites, contacts and portal accounts
(core.seeding). Synthetic data only: names use "Example" or "Synthetic", emails end in
.example.invalid, phone numbers are 555-01xx. Everything is written through the audited services.

The organizations cover the kinds of client that send work to a pathology laboratory: a
dermatology practice, a gastroenterology practice with an endoscopy suite, a women's health
clinic, a community hospital with two sites that belongs to a health system, a referring
laboratory and an inactive former client. demo_client sees its whole organization;
demo_client_site is narrowed to the hospital's surgery center, with a last day
(PORTAL_LAST_DAYS). No patients: there is no patient record in the frame.
"""

from datetime import timedelta

from accounts.acting import hold_actor
from accounts.grant_ends import later_today
from accounts.models import User

from .models import Client, ClientContact, ClientSite
from .services import (
    add_contact,
    create_client,
    create_site,
    hold_directory,
    set_portal_access,
    update_client,
)

# The staff account the seed acts as: a role that manages client organizations.
SEED_ACTOR = "demo_client_services"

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


def seed_setup(ctx):
    """Nothing to configure."""


def portal_account_fields(username, last_name, email):
    """A demonstration portal account's name and address, as the seed creates it (and as
    seed_demo checks the published password against it before writing anything)."""
    # Each portal account is named after its client.
    return {"username": username, "email": email, "first_name": "Demo", "last_name": last_name}


def seed_records(ctx):
    actor = User.objects.get(username=SEED_ACTOR)
    ctx.created["clients"] = _seed_clients(actor)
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
