"""Every type of record the application audits is linked to its case or patient, or listed with the
reason why it names none."""

import pytest
from django.apps import apps

from access_review import activity
from access_review.records import WITHOUT_CASE, is_accounted_for, is_linked
from core.audit import record_event
from core.models import UserPreference

LABELS = {model._meta.label_lower for model in apps.get_models()}


def test_a_type_is_linked_or_listed_with_a_reason_never_both():
    assert WITHOUT_CASE.keys() <= LABELS
    assert not [label for label in WITHOUT_CASE if is_linked(label)]
    assert all(reason.strip() for reason in WITHOUT_CASE.values())


@pytest.mark.parametrize(
    "label",
    [
        "archive.disposal",
        "archive.filing",
        "archive.loan",
        "archive.loanitem",
        "billing.billingdetails",
        "billing.chargeexport",
        "billing.chargeline",
        "codes.codedvalue",
        "external_systems.caseidentifier",
        "external_systems.slideimage",
        "outages.paperreceipt",
        "outbound.outboundmessage",
        "portal_orders.portalorder",
        "reportable.queuedreport",
        "retention.retentionhold",
        "signout.secondreview",
    ],
)
def test_the_later_workflows_are_linked(label):
    assert label in LABELS and is_linked(label)


def test_a_join_for_reads_alone_does_not_link_changes():
    label = "intraoperative.entry"
    assert f"'{label}'" in activity.LINKS and not is_accounted_for(label)


@pytest.mark.django_db
def test_auditing_a_type_that_is_neither_fails_the_test_that_does_it(supervisor):
    """The guard of the repository's conftest.py, on a type the application does not audit."""
    preference = UserPreference(pk=1)
    assert not is_accounted_for(preference._meta.label_lower)
    with pytest.raises(AssertionError, match="core.userpreference is audited, but patient activ"):
        record_event(actor=supervisor, action="synthetic.test", obj=preference)
