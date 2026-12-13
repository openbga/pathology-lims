"""Input for one protected original. File and number are never retained for redisplay."""

from django import forms
from django.utils.datastructures import MultiValueDict
from django.views.decorators.debug import sensitive_variables

from patients.forms import MessagesOnly

from .dispatch_forms import EvidenceForm, ExactScanInput, MultilineTextField, ReasonForm
from .dispatch_models import REASON_MAX
from .source_files import INVALID, discard_names
from .source_models import NUMBER_MAX


@sensitive_variables()
def without_private(data):
    """Leave only ordinary input for redisplay and request metadata."""
    safe = data.copy()
    safe.pop("report_number", None)
    safe.pop("upload", None)
    return safe


class PrivateFileInput(forms.FileInput):
    template_name = "django/forms/widgets/private_file.html"


class ReceiveForm(MessagesOnly, EvidenceForm):
    report_number = forms.CharField(
        label="Report number",
        max_length=NUMBER_MAX,
        strip=False,
        widget=ExactScanInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        help_text="Enter the number exactly as printed, including any leading zeroes.",
    )
    upload = forms.FileField(
        label="Original PDF",
        widget=PrivateFileInput(attrs={"accept": ".pdf,application/pdf"}),
        error_messages={"required": INVALID, "invalid": INVALID, "empty": INVALID},
    )
    laboratory_codes = MultilineTextField(
        label="Performing laboratory codes",
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off", "spellcheck": "false"}),
        help_text=(
            "Enter one code per line in the order listed on the original. "
            "Check the names and addresses below."
        ),
    )
    reason = MultilineTextField(
        label="Replacement reason",
        required=False,
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 2, "autocomplete": "off"}),
        help_text=(
            "Required for a replacement. Leave out patient identifiers and the report number."
        ),
    )
    patient_confirmed = forms.BooleanField(
        label="I checked the original against the patient now on this case.",
        required=False,
    )

    def __init__(self, *args, history, **kwargs):
        super().__init__(*args, **kwargs)
        discard_names(self.files)
        self.laboratories = {lab.code: lab.pk for lab in history.laboratories}
        self.fields["patient_confirmed"].required = history.patient_changed

    def clean(self):
        values = super().clean()
        if "upload" not in self.errors and (
            "upload" in self.data or len(self.files) != 1 or len(self.files.getlist("upload")) != 1
        ):
            self.add_error("upload", INVALID)
        if self.data.getlist("patient_confirmed") not in ([], ["on"]):
            self.add_error("patient_confirmed", "Confirm using the checkbox.")
        return values

    def clean_laboratory_codes(self):
        codes = self.cleaned_data["laboratory_codes"].split("\n")
        codes = [code.strip() for code in codes if code.strip()]
        if (
            not codes
            or len(set(codes)) != len(codes)
            or any(code not in self.laboratories for code in codes)
        ):
            raise forms.ValidationError("Enter each performing laboratory's active code once.")
        return [self.laboratories[code] for code in codes]

    def forget_private(self):
        """Call only after validation. Retain safe fields and ordinary inline errors."""
        self.data = without_private(self.data)
        self.files = MultiValueDict()
        self.cleaned_data.pop("report_number", None)
        self.cleaned_data.pop("upload", None)


class OriginalReasonForm(ReasonForm):
    reason = MultilineTextField(
        max_length=REASON_MAX,
        widget=forms.Textarea(attrs={"rows": 3, "autocomplete": "off"}),
        help_text=(
            "Kept in the original's history. Leave out patient identifiers and the report number."
        ),
    )


class ReviewForm(OriginalReasonForm):
    reviewed = forms.BooleanField(
        label="I checked the PDF against the patient now on this case.",
    )

    def clean_reviewed(self):
        if self.data.getlist("reviewed") != ["on"]:
            raise forms.ValidationError("Confirm using the checkbox.")
        return True
