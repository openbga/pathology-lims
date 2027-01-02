"""Laboratory profile forms. core.lab_profile applies the same rules again when saving."""

from django import forms

from accounts.confirmation import ConfirmIdentity
from accounts.roles import ROLE_LABELS, ROLES

from .forms import REASON_HELP
from .lab_profile import (
    CALL_LOG_REASON_MAX,
    CASE_DELAY_RANGE,
    FIXATIVE_LIMIT_RANGE,
    IDENTITY_FIELDS,
    INTRAOPERATIVE_REPORT_RANGE,
    MAX_LOGO_SIDE,
    MIN_LOGO_SIDE,
    ORAL_LIMIT_RANGE,
    PORTAL_ORDER_LIMIT_RANGE,
    SEND_OUT_REPORT_LIMIT_RANGE,
    UNOPENED_REPORT_LIMIT_RANGE,
)
from .models import (
    CASE_DELAY_MAX_DAYS,
    FIXATIVE_LIMIT_MAX_HOURS,
    INTRAOPERATIVE_REPORT_MAX_MINUTES,
    MAX_LOGO_BYTES,
    ORAL_LIMIT_MAX_DAYS,
    PORTAL_ORDER_LIMIT_MAX_DAYS,
    SEND_OUT_REPORT_LIMIT_MAX_DAYS,
    UNOPENED_REPORT_LIMIT_MAX_DAYS,
    CallLogPlacement,
    Lab,
    LabCertificate,
)
from .widgets import TelInput

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class GroupedForm:
    groups = ()

    def grouped(self):
        return [(legend, [self[name] for name in names]) for legend, names in self.groups]


class LabIdentityForm(GroupedForm, forms.ModelForm):
    """Address and contact details, shown to staff and on the client portal."""

    groups = (
        ("Address", ["address_line1", "address_line2", "city", "region", "postal_code", "country"]),
        ("Contact details", ["phone", "email", "website"]),
    )

    class Meta:
        model = Lab
        fields = list(IDENTITY_FIELDS)
        help_texts = {
            "address_line1": "Optional. The laboratory's street address as clients should see it.",
            "region": "Optional. The state, province or region, as clients should see it.",
            "phone": "Optional. As clients should see it, for example 555-0100.",
            "email": "Optional. An address clients can write to.",
            "website": "Optional. The full address, starting with https:// or http://.",
        }
        widgets = {"phone": TelInput(), "website": forms.URLInput()}


class LabLogoForm(GroupedForm, forms.Form):
    """Upload the laboratory's logo, shown on the profile and the client portal."""

    logo = forms.FileField(
        label="Logo image",
        widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg"}),
        help_text=(
            f"A PNG or JPEG file of at most {MAX_LOGO_BYTES // 1024} KiB, each side between "
            f"{MIN_LOGO_SIDE} and {MAX_LOGO_SIDE} pixels, in RGB or greyscale colour. The file is "
            "kept exactly as uploaded."
        ),
    )
    groups = (("Logo", ["logo"]),)


class LabCertificateForm(GroupedForm, forms.ModelForm):
    """Add or change one certificate as the laboratory records it."""

    groups = (
        ("Certificate", ["authority", "program", "number"]),
        ("Validity", ["valid_from", "valid_until"]),
        ("Listing", ["position"]),
    )

    class Meta:
        model = LabCertificate
        fields = [
            "authority",
            "program",
            "number",
            "valid_from",
            "valid_until",
            "position",
        ]
        help_texts = {
            "authority": "The body that issued the certificate, as written on it.",
            "program": "Optional. The program or scope named on the certificate.",
            "number": "The certificate number or laboratory ID the authority assigned.",
            "valid_from": "Optional. Leave blank when the certificate states no start date.",
            "valid_until": "Optional. Leave blank when the certificate states no end date.",
            "position": "Certificates are listed in this order, lowest first.",
        }
        widgets = {"valid_from": DATE, "valid_until": DATE}


class LabContactForm(GroupedForm, forms.Form):
    """Record, change or clear the security contact or the privacy contact
    (core.lab_profile.save_contact), with a reason. `expected_revision` is the contact's revision
    the form showed: a change saved in between refuses this one."""

    name = forms.CharField(
        label="Name or office",
        max_length=160,
        required=False,
        help_text="The person or office, for example Information Security Office. Required "
        "when any other detail is given.",
    )
    title = forms.CharField(
        label="Title or role",
        max_length=160,
        required=False,
        help_text="Optional. As your laboratory names the role.",
    )
    email = forms.EmailField(label="Email", max_length=254, required=False, help_text="Optional.")
    phone = forms.CharField(
        label="Phone",
        max_length=40,
        required=False,
        widget=TelInput(),
        help_text="Optional. For example 555-0100.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text="Kept with the change in the laboratory profile's history.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = ((None, ["name", "title", "email", "phone", "reason"]),)


def _limit_field(name, maximum, unit, error):
    field = Lab._meta.get_field(name)
    return forms.IntegerField(
        label=field.verbose_name,
        required=False,
        min_value=1,
        max_value=maximum,
        help_text=field.help_text,
        error_messages=dict.fromkeys(("invalid", "min_value", "max_value"), error),
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "unit": unit}),
    )


class TimeLimitForm(GroupedForm, forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text=REASON_HELP + " Leave out patient information.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )


class FixativeLimitForm(TimeLimitForm):
    fixative_limit_hours = _limit_field(
        "fixative_limit_hours", FIXATIVE_LIMIT_MAX_HOURS, "hours", FIXATIVE_LIMIT_RANGE
    )
    groups = (
        ("Time limit", ["fixative_limit_hours"]),
        ("Reason for the change", ["reason"]),
    )


class OralAuthorizationLimitForm(TimeLimitForm):
    oral_authorization_limit_days = _limit_field(
        "oral_authorization_limit_days", ORAL_LIMIT_MAX_DAYS, "days", ORAL_LIMIT_RANGE
    )
    groups = (
        ("Time limit", ["oral_authorization_limit_days"]),
        ("Reason for the change", ["reason"]),
    )


class CaseDelayForm(TimeLimitForm):
    case_delay_days = _limit_field("case_delay_days", CASE_DELAY_MAX_DAYS, "days", CASE_DELAY_RANGE)
    groups = (
        ("Time limit", ["case_delay_days"]),
        ("Reason for the change", ["reason"]),
    )


class IntraoperativeReportLimitForm(TimeLimitForm):
    intraoperative_report_minutes = _limit_field(
        "intraoperative_report_minutes",
        INTRAOPERATIVE_REPORT_MAX_MINUTES,
        "minutes",
        INTRAOPERATIVE_REPORT_RANGE,
    )
    groups = (
        ("Time limit", ["intraoperative_report_minutes"]),
        ("Reason for the change", ["reason"]),
    )


class PortalOrderLimitForm(TimeLimitForm):
    portal_order_limit_days = _limit_field(
        "portal_order_limit_days", PORTAL_ORDER_LIMIT_MAX_DAYS, "days", PORTAL_ORDER_LIMIT_RANGE
    )
    groups = (
        ("Time limit", ["portal_order_limit_days"]),
        ("Reason for the change", ["reason"]),
    )


class UnopenedReportLimitForm(TimeLimitForm):
    unopened_report_limit_days = _limit_field(
        "unopened_report_limit_days",
        UNOPENED_REPORT_LIMIT_MAX_DAYS,
        "days",
        UNOPENED_REPORT_LIMIT_RANGE,
    )
    groups = (
        ("Time limit", ["unopened_report_limit_days"]),
        ("Reason for the change", ["reason"]),
    )


class SendOutReportLimitForm(TimeLimitForm):
    send_out_report_limit_days = _limit_field(
        "send_out_report_limit_days",
        SEND_OUT_REPORT_LIMIT_MAX_DAYS,
        "days",
        SEND_OUT_REPORT_LIMIT_RANGE,
    )
    groups = (
        ("Time limit", ["send_out_report_limit_days"]),
        ("Reason for the change", ["reason"]),
    )


class CallLogPlacementForm(GroupedForm, forms.Form):
    call_log_placement = forms.ChoiceField(
        label="Call log on reports",
        choices=CallLogPlacement.choices,
        error_messages={
            "required": "Choose where to print the call log.",
            "invalid_choice": "Choose where to print the call log.",
        },
    )
    reason = forms.CharField(
        label="Reason",
        max_length=CALL_LOG_REASON_MAX,
        help_text=REASON_HELP + " Leave out patient information.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    groups = (
        ("Placement", ["call_log_placement"]),
        ("Reason for the change", ["reason"]),
    )


class SessionLimitsForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Set one audience's session limits (core.session_limits.save_limits), with a reason.
    `expected_revision` is the limits' revision the form showed: a change saved in between
    refuses this one. The bounds are checked again when saving. Saving asks the person to
    confirm it is them (accounts.confirmation)."""

    inactivity_minutes = forms.IntegerField(
        label="Sign out after no activity for",
        min_value=5,
        max_value=60,
        help_text="Minutes, from 5 to 60. Opening a page, saving or Stay signed in counts as "
        "activity; reading or typing on a page does not.",
        error_messages={
            "min_value": "Choose from 5 to 60 minutes.",
            "max_value": "Choose from 5 to 60 minutes.",
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    maximum_hours = forms.IntegerField(
        label="Longest session",
        min_value=1,
        max_value=24,
        help_text="Hours, from 1 to 24, counted from sign-in whatever the activity.",
        error_messages={
            "min_value": "Choose from 1 to 24 hours.",
            "max_value": "Choose from 1 to 24 hours.",
        },
        widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text="Kept with the change in the history on Security settings.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = ((None, ["inactivity_minutes", "maximum_hours", "reason"]),)


ROLE_CHOICES = [(role, ROLE_LABELS[role]) for role in ROLES]


class SecondFactorRuleForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Set who must have a second sign-in factor (core.second_factor.save_rule), with a reason.
    `expected_revision` is the rule's revision the form showed: a change saved in between refuses
    this one. The roles are checked again when saving. Saving asks the person to confirm it is
    them (accounts.confirmation)."""

    staff = forms.BooleanField(
        label="Every staff account",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="Every account that is not a client portal account, whatever its role.",
    )
    roles = forms.MultipleChoiceField(
        label="Staff with these roles",
        choices=ROLE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Administrators do the work of every role, so choosing any role includes them.",
    )
    patient_information = forms.BooleanField(
        label="Staff who can view patient information",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="Staff accounts granted Can view patient information, themselves or through any "
        "of their groups, with or without a role.",
    )
    admin_console = forms.BooleanField(
        label="Accounts that can open the admin console",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="Accounts with staff status in the admin console, superusers among them.",
    )
    portal = forms.BooleanField(
        label="Client portal accounts",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text="Kept with the change in the history on Security settings.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        (
            "Accounts that must have one",
            ["staff", "roles", "patient_information", "admin_console", "portal"],
        ),
        ("Reason for the change", ["reason"]),
    )


class RevealConfirmationRuleForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Turn on or off the confirmation before the first reveal of patient information in a session
    (core.reveal_confirmation.save_rule), with a reason. `expected_revision` is the rule's revision
    the form showed: a change saved in between refuses this one. Saving asks the person to confirm
    it is them (accounts.confirmation)."""

    first_reveal = forms.BooleanField(
        label="Confirm it is you before the first reveal in a session",
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="Staff who can view patient information confirm it is them before they first "
        "reveal a patient's details in each session: their password and, where they have an "
        "authenticator app, a code from it or a recovery code (an account without a password "
        "gives the code alone). Later reveals in that session are not asked.",
    )
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        help_text="Kept with the change in the history on Security settings.",
        widget=forms.Textarea(attrs={"rows": 2, "class": "form-control"}),
    )
    expected_revision = forms.IntegerField(widget=forms.HiddenInput, min_value=0)
    groups = (
        ("Revealing patient information", ["first_reveal"]),
        ("Reason for the change", ["reason"]),
    )


class ConfirmBeforeRevealForm(ConfirmIdentity, GroupedForm, forms.Form):
    """Confirm it is you before revealing patient information (core.reveal_confirmation): the
    confirmation's fields only, and the page to return to."""

    next = forms.CharField(required=False, widget=forms.HiddenInput)
    groups = ()

    def _ask(self, state):
        super()._ask(state)
        # Nothing is saved here: the messages for a field left empty say what it is for.
        from accounts.confirmation import CODE_FIELD, PASSWORD_FIELD

        if PASSWORD_FIELD in self.fields:
            self.fields[PASSWORD_FIELD].error_messages["required"] = (
                "Enter your password to confirm it is you."
            )
        if CODE_FIELD in self.fields:
            self.fields[CODE_FIELD].error_messages["required"] = (
                "Enter a code from your authenticator app, or a recovery code, to confirm it is "
                "you."
            )
        if self.confirm_refused:
            self.confirm_refused = (
                "Your account has no password to confirm it is you, so you cannot reveal "
                "patient information while your laboratory asks for this. Set a password on "
                "Change password first."
            )

    def confirmation_help(self):
        password, code = self.confirm_with or (False, False)
        asked = (
            "your password and a code from your authenticator app (or a recovery code)"
            if password and code
            else "a code from your authenticator app (or a recovery code)"
            if code
            else "your password"
        )
        return (
            f"Enter {asked}. Once you have confirmed, you are not asked again before a reveal "
            "until you sign out or your session ends."
        )
