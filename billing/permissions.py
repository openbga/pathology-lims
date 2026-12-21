"""Billing staff (and administrators, through their operational roles) record a case's bill-to
party and coverage, and make, add, review and void its charge lines, checked again in the services
on the account as the change holds it. The member numbers, subscriber details and authorization
reference are patient information: only an account that also holds Can view patient information
sees or changes them (core.patient_information.may_view), and only such a billing account exports
charge lines, whose file holds patient and coverage details. Every staff role sees whether a case
has details.

The charge rules are kept by the reference lists' keepers (catalog.permissions: supervisors, and
administrators through their operational roles); billing staff and the keepers read them."""

from accounts.roles import PATIENT_CAPABILITY, has_role, require_capability, require_role
from catalog.permissions import KEEPER_ROLES, can_keep_catalog, require_catalog_keeper
from core.patient_information import may_view

BILLING_ROLES = ("billing",)
# Who reads the charge rules and the charge lines: billing staff, and the rules' keepers.
CHARGE_READERS = (*BILLING_ROLES, *KEEPER_ROLES)


def can_bill(user):
    return has_role(user, *BILLING_ROLES)


def require_biller(user):
    require_role(user, *BILLING_ROLES)


def can_keep_rules(user):
    return can_keep_catalog(user)


def require_rule_keeper(user):
    require_catalog_keeper(user)


def can_read_charges(user):
    return has_role(user, *CHARGE_READERS)


def require_charge_reader(user):
    require_role(user, *CHARGE_READERS)


def can_export(user):
    return can_bill(user) and may_view(user)


def require_exporter(user):
    require_biller(user)
    require_capability(user, PATIENT_CAPABILITY)
