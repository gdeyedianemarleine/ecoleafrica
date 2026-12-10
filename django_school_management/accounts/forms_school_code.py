"""
Formulaires d'authentification avec support school_code
"""

from allauth.account.forms import LoginForm
from django import forms
from django.utils.translation import gettext_lazy as _

from .services.auth import SchoolCodeAuthService


class SchoolCodeAuthenticationForm(LoginForm):
    """
    Formulaire d'authentification personnalisé compatible avec django-allauth
    qui supporte la connexion par :
    - Email / nom d'utilisateur + mot de passe (standard)
    - school_code + mot de passe
    """

    error_messages = {
        **LoginForm.error_messages,
        "email_password_mismatch": _(
            "Identifiants incorrects (email ou code école)."
        ),
        "username_password_mismatch": _(
            "Identifiants incorrects (email ou code école)."
        ),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["login"] = forms.CharField(
            label=_("Email / Code école"),
            widget=forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("Entrez votre email ou code école"),
                    "autofocus": True,
                }
            ),
            help_text=_(
                "Vous pouvez vous connecter avec votre email ou votre code école (ex: ECD001)"
            ),
        )
        if "password" in self.fields:
            self.fields["password"].label = _("Mot de passe")
            self.fields["password"].widget.attrs.update(
                {
                    "class": "form-control",
                    "placeholder": _("Entrez votre mot de passe"),
                }
            )

    def clean_login(self):
        login = super().clean_login()
        if login and SchoolCodeAuthService._is_school_code_format(login):
            from django_school_management.institute.models import InstituteProfile

            if not InstituteProfile.objects.filter(school_code__iexact=login).exists():
                raise forms.ValidationError(_("Ce code école n'existe pas."))
        return login

    def user_credentials(self):
        login = self.cleaned_data["login"]
        password = self.cleaned_data["password"]

        if SchoolCodeAuthService._is_school_code_format(login):
            return {"username": login, "password": password}

        if self._is_login_email(login):
            return {"email": login, "password": password}

        return {"username": login, "password": password}
