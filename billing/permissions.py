"""Billing staff (and administrators, through their operational roles) record a case's bill-to
party and coverage, checked again in billing.services on the account as the change holds it. The
member numbers, subscriber details and authorization reference are patient information: only an
account that also holds Can view patient information sees or changes them
(core.patient_information.may_view). Every staff role sees whether a case has details."""

from accounts.roles import has_role, require_role

BILLING_ROLES = ("billing",)


def can_bill(user):
    return has_role(user, *BILLING_ROLES)


def require_biller(user):
    require_role(user, *BILLING_ROLES)
