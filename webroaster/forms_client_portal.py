from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password

from .models import Client


class ClientPortalAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label="Contact email or login ID",
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )

    def clean(self):
        identifier = (self.cleaned_data.get("username") or "").strip()
        password = self.cleaned_data.get("password")
        if not identifier or not password:
            raise forms.ValidationError(
                "Enter your client contact email/login ID and password.",
                code="invalid_login",
            )

        User = get_user_model()
        client_users = User.objects.filter(
            is_active=True,
            is_staff=False,
            is_superuser=False,
            client_access__isnull=False,
            client_access__is_active=True,
        ).distinct()
        username_matches = list(client_users.filter(username__iexact=identifier)[:2])
        if len(username_matches) == 1:
            user = username_matches[0]
        else:
            email_matches = list(client_users.filter(email__iexact=identifier)[:2])
            if len(email_matches) != 1:
                raise forms.ValidationError(
                    "Enter your client contact email/login ID and password.",
                    code="invalid_login",
                )
            user = email_matches[0]

        if not user.check_password(password):
            raise forms.ValidationError(
                "Enter your client contact email/login ID and password.",
                code="invalid_login",
            )
        self.confirm_login_allowed(user)
        self.user_cache = user
        return self.cleaned_data


class ClientPortalForgotPasswordForm(forms.Form):
    email = forms.EmailField(
        label="Client contact email",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )


class ClientPortalCredentialsForm(forms.Form):
    temporary_password = forms.CharField(
        label="Temporary password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    confirm_temporary_password = forms.CharField(
        label="Confirm temporary password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_temporary_password(self):
        password = self.cleaned_data["temporary_password"]
        validate_password(password)
        return password

    def clean(self):
        cleaned_data = super().clean()
        temporary_password = cleaned_data.get("temporary_password")
        confirmation = cleaned_data.get("confirm_temporary_password")
        if temporary_password and confirmation and temporary_password != confirmation:
            self.add_error("confirm_temporary_password", "The passwords did not match.")
        return cleaned_data


class ClientPortalAccountForm(ClientPortalCredentialsForm):
    client = forms.ModelChoiceField(
        label="Client record",
        queryset=Client.objects.none(),
        help_text="The client contact email will be used for portal sign-in.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = Client.objects.exclude(
            email__isnull=True,
        ).exclude(email__exact="").order_by("client_name")
        self.order_fields(["client", "temporary_password", "confirm_temporary_password"])

    def clean_client(self):
        client = self.cleaned_data["client"]
        if not (client.email or "").strip():
            raise forms.ValidationError("Add a contact email to this client before creating portal credentials.")
        return client
