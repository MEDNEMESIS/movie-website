from django import forms

from .models import CopyrightComplaint, RightsRequest


class RegistrationConsentForm(forms.Form):
    marketing_emails = forms.BooleanField(required=False, label="Send me optional marketing emails.")

    def __init__(self, *args, documents=None, **kwargs):
        super().__init__(*args, **kwargs)
        for document in documents or []:
            self.fields[document.document_type.code] = forms.BooleanField(
                required=True,
                label=f"I accept the current {document.document_type.name} (v{document.version}).",
            )


class CookiePreferenceForm(forms.Form):
    analytics = forms.BooleanField(required=False)
    marketing = forms.BooleanField(required=False)


class AccountDeletionForm(forms.Form):
    confirmation = forms.CharField(
        label="Type DELETE to confirm",
        max_length=16,
        widget=forms.TextInput(attrs={"autocomplete": "off", "placeholder": "DELETE"}),
    )
    acknowledge = forms.BooleanField(
        required=True,
        label="I understand that account access will end and that limited records may be retained where required by law.",
    )

    def clean_confirmation(self):
        value = self.cleaned_data["confirmation"]
        if value != "DELETE":
            raise forms.ValidationError("Type DELETE exactly to confirm account deletion.")
        return value


class CopyrightComplaintForm(forms.ModelForm):
    website = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = CopyrightComplaint
        fields = [
            "complainant_name",
            "complainant_email",
            "role",
            "affected_work",
            "content_url",
            "original_work_url",
            "rights_details",
            "good_faith",
            "accurate",
            "authorized",
            "signature",
        ]
        labels = {
            "complainant_name": "Your full name",
            "complainant_email": "Your email address",
            "role": "Your relationship to the rights",
            "affected_work": "Film, series, translation or other affected work",
            "content_url": "Exact Fena Tulabe content URL",
            "original_work_url": "Original work or ownership evidence URL (optional)",
            "rights_details": "Ownership, licence or authority details",
            "good_faith": "I have a good-faith belief that the reported use is not authorised by the rights holder.",
            "accurate": "I state that the information in this complaint is accurate.",
            "authorized": "I am the rights holder or am authorised to act on the rights holder’s behalf.",
            "signature": "Type your full name as an electronic signature",
        }
        widgets = {
            "rights_details": forms.Textarea(attrs={"rows": 6}),
            "content_url": forms.URLInput(attrs={"placeholder": "https://…/details.html?id=…"}),
            "original_work_url": forms.URLInput(attrs={"placeholder": "https://…"}),
        }

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError("This submission could not be accepted.")
        return ""


class RightsRequestForm(forms.ModelForm):
    website = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = RightsRequest
        fields = ["name", "email", "kind", "payment_reference", "details"]
        labels = {
            "name": "Your full name",
            "email": "Your email address",
            "kind": "Request type",
            "payment_reference": "Payment reference, if relevant",
            "details": "How can we help?",
        }
        widgets = {
            "details": forms.Textarea(attrs={"rows": 6}),
            "payment_reference": forms.TextInput(attrs={"autocomplete": "off"}),
        }

    def clean_website(self):
        if self.cleaned_data.get("website"):
            raise forms.ValidationError("This submission could not be accepted.")
        return ""
