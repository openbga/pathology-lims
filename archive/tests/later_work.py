"""Lend, bring back and dispose of a synthetic signed case's blocks and slides, for the tests of the
work that may need them afterwards."""

import datetime

from django.db import connection
from django.utils import timezone

from archive import disposals, loans
from archive.models import Condition
from cases.days import laboratory_date

BORROWER = "Example Teaching Hospital"


def today():
    return laboratory_date(timezone.now())


def new_loan(actor, case):
    loan = loans.request_loan(
        actor=actor,
        case_number=case.number,
        requester="Example Oncology Group",
        purpose="Second opinion",
        needed_by=today(),
    )
    return loans.authorize_loan(
        actor=actor,
        loan_id=loan.pk,
        expected_revision=loan.revision,
        borrower=BORROWER,
        authorization="Signed form",
        due_on=today() + datetime.timedelta(days=30),
    )


def lend(actor, case, *identifiers, loan=None):
    loan = loan or new_loan(actor, case)
    for identifier in identifiers:
        loans.send_item(actor=actor, loan_id=loan.pk, identifier=identifier)
    return loan


def bring_back(actor, loan, *identifiers, condition=Condition.AS_SENT):
    for identifier in identifiers:
        loans.return_item(
            actor=actor,
            loan_id=loan.pk,
            identifier=identifier,
            condition=condition,
            note="" if condition == Condition.AS_SENT else "Synthetic note",
        )


def authorize(actor, case):
    return disposals.authorize_disposal(actor=actor, case_ids=[case.pk], method="Incineration")


def record(actor, disposal):
    disposal.refresh_from_db()
    return disposals.record_disposal(
        actor=actor,
        disposal_id=disposal.pk,
        expected_revision=disposal.revision,
        disposed_on=today(),
    )


def dispose(authorizer, bench, case):
    return record(bench, authorize(authorizer, case))


def before_the_rules(change):
    """Run `change` as the release before migration 0007 allowed it, without its triggers."""
    tables = {
        "archive_release_loan": "archive_loanitem",
        "archive_release_disposal": "archive_disposal",
        "archive_work_order": "further_work_order",
        "archive_work_step": "further_work_event",
        "archive_work_dispatch": "referrals_dispatchline",
        "archive_work_return": "consultations_returnline",
    }

    def switch(word):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            for trigger, table in tables.items():
                cursor.execute(f"ALTER TABLE {table} {word} TRIGGER {trigger}")
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")

    switch("DISABLE")
    try:
        return change()
    finally:
        switch("ENABLE")
