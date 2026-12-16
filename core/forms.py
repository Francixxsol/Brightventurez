from django import forms
from django.contrib.auth.models import User
import re
from django.contrib.auth.password_validation import validate_password
from .models import SellRequest, UserProfile  # ✅ Correct model import


class RegisterForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput)
    password2 = forms.CharField(widget=forms.PasswordInput, label="Confirm Password")
    phone = forms.CharField(
        max_length=16,
        label="Phone Number",
        widget=forms.TextInput(attrs={"placeholder": "080XXXXXXXX", "inputmode": "tel", "autocomplete": "tel"}),
    )

    field_order = ["username", "email", "phone", "password", "password2"]

    class Meta:
        model = User
        fields = ["username", "email", "password"]

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not email:
            raise forms.ValidationError("An email address is required.")
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_phone(self):
        raw = re.sub(r"[\s\-()]", "", self.cleaned_data.get("phone", ""))
        if raw.startswith("+234"):
            raw = "0" + raw[4:]
        elif raw.startswith("234"):
            raw = "0" + raw[3:]
        if not re.fullmatch(r"0[789][01][0-9]{8}", raw):
            raise forms.ValidationError("Enter a valid Nigerian mobile number, e.g. 08031234567.")
        if UserProfile.objects.filter(phone=raw).exists():
            raise forms.ValidationError("This phone number is already registered.")
        return raw

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        password2 = cleaned_data.get("password2")
        if password != password2:
            raise forms.ValidationError("Passwords do not match")
        if password:
            temp_user = User(username=cleaned_data.get("username") or "", email=cleaned_data.get("email") or "")
            try:
                validate_password(password, temp_user)
            except forms.ValidationError as exc:
                self.add_error("password", exc)
        return cleaned_data


class SellDataRequestForm(forms.ModelForm):
    class Meta:
        model = SellRequest  # ✅ changed from DataTransaction
        fields = ["network", "amount", "phone_number"]  # ✅ match SellRequest fields

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["network"].widget.attrs.update({"class": "form-control"})
        self.fields["amount"].widget.attrs.update({"class": "form-control"})
        self.fields["phone_number"].widget.attrs.update({"class": "form-control"})
