"""The accessioning form of a case that starts from a portal order (cases.views.accession_page), and
what it takes from the order. Everything is a starting value: staff correct it to what they
received, and the order keeps what the practice wrote."""

from django import forms
from django.views.decorators.debug import sensitive_variables

from cases.forms import MAX_FORM_PARTS, PARTS_PREFIX, AccessionPartForm, BaseParts
from catalog.models import CaseKind
from catalog.selectors import offered_case_types, offered_sex_values
from requisitions.forms import IntakeForm


class OrderPartForm(AccessionPartForm):
    @property
    def changed_data(self):
        """A specimen that did not arrive is a row staff cleared: the number of containers the
        order filled in does not make it a part."""
        names = super().changed_data
        return [] if names == ["containers"] else names


OrderParts = forms.formset_factory(
    OrderPartForm,
    formset=BaseParts,
    extra=0,
    min_num=1,
    max_num=MAX_FORM_PARTS,
    validate_max=True,
    absolute_max=MAX_FORM_PARTS,
)


class OrderIntakeForm(IntakeForm):
    patient_information_fields = (*IntakeForm.patient_information_fields, "submitter_reference")

    compared = forms.BooleanField(
        label="I compared the patient and the containers with the order",
        error_messages={
            "required": "Compare the patient and the containers with the order, then select this."
        },
        help_text="Record a difference as a requisition deficiency above.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        types = self.fields["case_type"]
        types.queryset = offered_case_types().filter(kind=CaseKind.SURGICAL)
        if not self.is_bound and types.queryset.count() == 1:
            self.initial.setdefault("case_type", types.queryset.get().pk)

    def not_carried_over(self, order):
        """What the order names that this form no longer offers, as (label, name): a site or a
        clinician deactivated since, which would otherwise be left blank without a word."""
        named = (
            ("site", order.site_id, order.site_name),
            ("ordering_clinician", order.ordering_clinician_id, order.clinician_name),
        )
        return [
            (self.fields[name].label, text)
            for name, pk, text in named
            if pk is not None and not self.fields[name].queryset.filter(pk=pk).exists()
        ]


@sensitive_variables()
def new_patient_from(order):
    """The new patient's fields as the practice wrote them, as a form posts them."""
    values = {"family_name": order.family_name, "given_names": order.given_names}
    if order.birth_date is not None:
        values["birth_date"] = order.birth_date.isoformat()
    if offered_sex_values().filter(pk=order.sex_id).exists():
        values["sex"] = order.sex_id
    return values


@sensitive_variables()
def initial_from(order):
    """The first values of the case: the patient to find and the request."""
    return {
        **new_patient_from(order),
        "patient_lookup": order.patient_identifier,
        "site": order.site_id,
        "ordering_clinician": order.ordering_clinician_id,
        "submitter_reference": order.submitter_reference,
        "requisition_codes": order.diagnosis_codes,
        "collected_on": order.collected_on,
        "collected_time": order.collected_time.strftime("%H:%M") if order.collected_time else None,
        "clinical_history": order.clinical_history,
        "clinical_diagnosis": order.clinical_diagnosis,
    }


def parts_from(order):
    """One part for each specimen of the order, as the part rows post them."""
    data = {
        f"{PARTS_PREFIX}-TOTAL_FORMS": str(len(order.specimens)),
        f"{PARTS_PREFIX}-INITIAL_FORMS": "0",
    }
    for index, row in enumerate(order.specimens):
        data[f"{PARTS_PREFIX}-{index}-site_text"] = row["source"]
        data[f"{PARTS_PREFIX}-{index}-laterality"] = row["laterality"]
        data[f"{PARTS_PREFIX}-{index}-containers"] = str(row["containers"])
    return data
