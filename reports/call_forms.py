"""The call log records specific, completed exchanges. Its forms never keep typing."""

from django import forms
from django.utils import timezone

from cases.days import laboratory_zone
from core.lookups import RemoteSelect, role_holders

from . import observation_time
from .call_lookups import clinician_label, contact_label, speaker_label
from .call_models import FINDING_LIMIT, MESSAGE_LIMIT, REASON_LIMIT, CallMethod
from .call_selectors import available_affiliations, available_contacts
from .content import call_log_html_time
from .delivery_forms import CheckboxInput, ReviewedForm

OMIT_IDENTIFIERS = "Leave out patient names and identifiers, clinician names and contact details."
ORDINARY = "ordinary"
TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f %Z %z"


class FindingForm(ReviewedForm):
    description = forms.CharField(
        label="Finding description",
        max_length=FINDING_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=f"Give a short description to distinguish this finding. {OMIT_IDENTIFIERS}",
    )


class ResultFlagForm(ReviewedForm):
    result_id = forms.TypedChoiceField(
        label="Result",
        coerce=int,
        help_text="Choose the latest result of a test. It needs no review first. The flag names "
        "the test and the specimen, never the value.",
        error_messages={"invalid_choice": "Choose a result from the list."},
    )

    def __init__(self, *args, results, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["result_id"].choices = [
            ("", "Choose a result"),
            *((row["pk"], _result_label(row)) for row in results),
        ]


class ChangeReasonForm(ReviewedForm):
    reason = forms.CharField(
        label="Reason",
        max_length=REASON_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=f"Kept as written in the history. {OMIT_IDENTIFIERS}",
    )


class ClinicianField(forms.ModelChoiceField):
    def label_from_instance(self, link):
        return clinician_label(link)


class ContactField(forms.ModelChoiceField):
    def label_from_instance(self, contact):
        return contact_label(contact)


class SpeakerField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        return speaker_label(user)


def call_time(instant):
    """Use the exact local time and offset for both text and the HTML timestamp."""
    local = timezone.localtime(instant, laboratory_zone())
    return {
        "datetime": call_log_html_time(local),
        "exact": local.isoformat(timespec="microseconds"),
        "label": local.strftime(TIME_FORMAT),
    }


def _result_label(row):
    local = timezone.localtime(row["recorded_at"], laboratory_zone())
    return f"{row['description']} · recorded {local:%Y-%m-%d %H:%M %Z}"


def _finding_label(entry):
    when = call_time(entry["recorded_at"])["label"]
    return f"Finding {entry['sequence']} · {entry['description']} · {when}"


class CommunicationForm(ChangeReasonForm):
    finding_id = forms.ChoiceField(
        label="About",
        help_text="Choose Ordinary communication or the exact finding discussed. To link more "
        "than one recipient to a finding, record each exchange separately.",
    )
    speaker_id = SpeakerField(
        label="Told by",
        queryset=role_holders(),
        empty_label="Choose the person who spoke",
        widget=RemoteSelect("call-speakers"),
        help_text="Choose the staff member who spoke. The log also records you as the recorder.",
        error_messages={"invalid_choice": "Choose an active laboratory staff member."},
    )
    affiliation_id = ClinicianField(
        label="Clinician told",
        queryset=None,
        empty_label="Choose a clinician",
        widget=RemoteSelect("call-clinicians"),
        required=False,
        help_text="Choose one clinician or one client contact serving this organization and site.",
        error_messages={"invalid_choice": "Choose an active clinician serving this order."},
    )
    contact_id = ContactField(
        label="Client contact told",
        queryset=None,
        empty_label="Choose a client contact",
        widget=RemoteSelect("call-contacts"),
        required=False,
        error_messages={"invalid_choice": "Choose an active client contact serving this order."},
    )
    method = forms.ChoiceField(
        label="Method",
        choices=[("", "Choose a method"), *CallMethod.choices],
    )
    occurred_at = observation_time.time_field(
        label="Communication time",
        help_text="Enter when you reached the recipient. Include seconds. You can use the exact "
        "flag time for an exchange that happened at that instant.",
    )
    occurrence = forms.ChoiceField(
        label="Which occurrence?",
        help_text="The clock showed this time twice. Choose when the exchange took place.",
    )
    use_flag_time = forms.BooleanField(
        label="Use the finding’s exact flag time",
        required=False,
        widget=CheckboxInput,
        help_text="Uses the linked finding’s time, including fractions of a second. "
        "Leave Communication time blank when using this choice.",
    )
    message = forms.CharField(
        label="What was communicated",
        max_length=MESSAGE_LIMIT,
        widget=forms.Textarea(attrs={"rows": 4, "autocomplete": "off"}),
        help_text=OMIT_IDENTIFIERS,
    )
    read_back = forms.TypedChoiceField(
        label="Read back",
        choices=[("", "Choose an answer"), ("yes", "Yes"), ("no", "No")],
        coerce=lambda value: value == "yes",
        help_text="Choose whether the recipient read back what you told them.",
    )
    field_order = [
        "finding_id",
        "speaker_id",
        "affiliation_id",
        "contact_id",
        "method",
        "occurred_at",
        "occurrence",
        "use_flag_time",
        "message",
        "read_back",
        "reason",
    ]

    def __init__(self, *args, reader, review, **kwargs):
        super().__init__(*args, **kwargs)
        case_id = review.case["pk"]
        self.fields["affiliation_id"].queryset = available_affiliations(reader, case_id)
        self.fields["contact_id"].queryset = available_contacts(reader, case_id)
        for name in ("speaker_id", "affiliation_id", "contact_id"):
            self.fields[name].widget.lookup_body = {"case": str(case_id)}

        self.prior = review.prior
        self.flag_times = {str(row["pk"]): row["recorded_at"] for row in review.findings}
        if self.prior:
            del self.fields["finding_id"]
            self.initial.update(
                {
                    key: self.prior[key]
                    for key in (
                        "speaker_id",
                        "affiliation_id",
                        "contact_id",
                        "method",
                        "occurred_at",
                        "message",
                    )
                }
            )
            self.initial["read_back"] = "yes" if self.prior["read_back"] else "no"
            exact_time_available = self.prior["finding_time"] is not None
        else:
            del self.fields["reason"]
            self.initial["speaker_id"] = reader.pk
            self.fields["finding_id"].choices = [
                ("", "Choose what was discussed"),
                (ORDINARY, "Ordinary communication"),
                *((str(row["pk"]), _finding_label(row)) for row in review.findings),
            ]
            exact_time_available = bool(review.findings)

        if exact_time_available:
            self.fields["occurred_at"].required = False
        else:
            del self.fields["use_flag_time"]
        observation_time.clock_choice(self, "occurred_at")

    def clean(self):
        data = super().clean()
        if not ({"affiliation_id", "contact_id"} & self.errors.keys()) and (
            bool(data.get("affiliation_id")) == bool(data.get("contact_id"))
        ):
            self.add_error("affiliation_id", "Choose one clinician or one client contact.")
        if self.prior:
            if "finding_id" in self.data:
                self.add_error(
                    None, "To change the linked finding, void this entry and record it again."
                )
            data["finding_id"] = self.prior["finding_id"]
            flag_time = self.prior["finding_time"]
        else:
            choice = data.get("finding_id")
            data["finding_id"] = int(choice) if choice in self.flag_times else None
            flag_time = self.flag_times.get(choice)
        if data.get("use_flag_time"):
            if flag_time is None:
                self.add_error(
                    "use_flag_time", "Choose a significant finding to use its flag time."
                )
            elif data.get("occurred_at"):
                self.add_error(
                    "occurred_at", "Leave this blank to use the finding’s exact flag time."
                )
            else:
                data["occurred_at"] = flag_time
        elif not data.get("occurred_at") and not self.has_error("occurred_at"):
            self.add_error("occurred_at", "Enter when the communication took place.")
        else:
            previous = self.prior["occurred_at"] if self.prior else None
            observation_time.exact_time(data, "occurred_at", previous)
        return data
