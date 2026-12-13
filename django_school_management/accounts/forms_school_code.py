"""
Formulaires d'authentification en 2 étapes avec support code unique d'établissement
(4 chiffres conservant les zéros initiaux ou code alternatif) — ECOLE PRO AFRICA.
Compatible 100% avec `allauth.account.views.LoginView` et `allauth.account.forms.LoginForm`.
"""

from allauth.account.forms import LoginForm
from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from .services.auth import SchoolCodeAuthService
from .views_school_auth import (
    LOGIN_MAX_ATTEMPTS,
    LOGIN_WINDOW_SECONDS,
    SESSION_SCHOOL_CODE_KEY,
    _log_audit,
    check_rate_limit,
    get_client_ip,
    is_parent_at,
    get_selected_school_from_session,
    normalize_school_code,
    reset_rate_limit,
    resolve_school_by_code,
    set_selected_school_in_session,
    user_belongs_to_school,
)


class SchoolCodeAuthenticationForm(LoginForm):
    """
    Formulaire d'authentification personnalisé compatible avec django-allauth.

    Supporte :
    - Étape 1 -> Étape 2 : code établissement validé (4 chiffres ou alternatif) +
      email/nom d'utilisateur + mot de passe, avec contrôle d'appartenance à
      l'établissement sélectionné (User.institute ou UserSchoolMembership).
      Les Super-Administrateurs y sont strictement refusés (espace séparé).
    - Limitation de débit anti brute-force sur les tentatives de connexion.
    - Rétrocompatibilité totale avec les anciens comptes existants.
    """

    school_code = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"id": "id_school_code"}),
    )

    error_messages = {
        **LoginForm.error_messages,
        "email_password_mismatch": _(
            "Identifiants incorrects. Vérifiez votre email ou identifiant et votre mot de passe."
        ),
        "username_password_mismatch": _(
            "Identifiants incorrects. Vérifiez votre identifiant et votre mot de passe."
        ),
        "school_mismatch": _(
            "Ce compte n'est pas rattaché à l'établissement %(school)s (%(code)s)."
        ),
        "rate_limited": _(
            "Trop de tentatives de connexion. Veuillez patienter quelques minutes."
        ),
        "superuser_forbidden": _(
            "Ce compte est un compte Super-Administrateur. "
            "Veuillez utiliser l'espace Super-Admin dédié pour vous connecter."
        ),
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.selected_school = get_selected_school_from_session(self.request)
        self.selected_access_code = None
        self.auth_step = 2 if self.selected_school else 1
        self.temporary = getattr(settings, 'TEMPORARY_SCHOOL_DATABASE', False)
        if self.temporary:
            from django_school_management.institute.models import InstituteProfile
            self.unconfigured = not InstituteProfile.objects.filter(active=True).exists()

        if self.selected_school:
            from django_school_management.school_modules.models import SchoolAccessCode

            self.selected_access_code = SchoolAccessCode.objects.filter(
                institute=self.selected_school
            ).first()
            if not self.is_bound:
                display_code = (
                    self.selected_access_code.access_code
                    if self.selected_access_code
                    else normalize_school_code(self.selected_school.school_code or "")
                )
                self.fields["school_code"].initial = display_code

        self.fields["login"] = forms.CharField(
            label=_("Identifiant ou Email"),
            widget=forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": _("ex. nom@ecole.com ou identifiant"),
                    "autocomplete": "username",
                }
            ),
            help_text=_("Saisissez votre adresse email ou votre nom d'utilisateur."),
        )
        if "password" in self.fields:
            self.fields["password"].label = _("Mot de passe")
            self.fields["password"].widget.attrs.update(
                {
                    "class": "form-control",
                    "placeholder": _("Entrez votre mot de passe"),
                    "autocomplete": "current-password",
                }
            )

    def clean_school_code(self):
        code = normalize_school_code(self.cleaned_data.get("school_code") or "")
        if not code:
            session = getattr(self.request, "session", None)
            if session is not None:
                code = normalize_school_code(session.get(SESSION_SCHOOL_CODE_KEY) or "")

        if code:
            institute, access_code_obj, error_msg, _ = resolve_school_by_code(code)
            if error_msg or institute is None:
                raise forms.ValidationError(error_msg)
            self.selected_school = institute
            self.selected_access_code = access_code_obj
            set_selected_school_in_session(self.request, institute, access_code_obj)
            return (
                access_code_obj.access_code
                if access_code_obj
                else normalize_school_code(institute.school_code or code)
            )

        return ""

    def clean_login(self):
        login_val = super().clean_login()
        if login_val and SchoolCodeAuthService._is_school_code_format(login_val):
            institute, _, error_msg, _ = resolve_school_by_code(login_val)
            if error_msg or institute is None:
                raise forms.ValidationError(error_msg)
        return login_val

    def user_credentials(self):
        login_val = self.cleaned_data["login"]
        password = self.cleaned_data["password"]

        if SchoolCodeAuthService._is_school_code_format(login_val):
            return {"username": login_val, "password": password}

        if self._is_login_email(login_val):
            return {"email": login_val, "password": password}

        return {"username": login_val, "password": password}

    def clean(self):
        # Limitation anti brute-force par IP + identifiant
        if self.request is not None:
            client_ip = get_client_ip(self.request)
            allowed, _ = check_rate_limit(
                "login",
                client_ip,
                max_attempts=LOGIN_MAX_ATTEMPTS,
                window_seconds=LOGIN_WINDOW_SECONDS,
                increment=True,
            )
            if not allowed:
                raise forms.ValidationError(self.error_messages["rate_limited"])

        cleaned_data = super().clean()
        if self._errors or not getattr(self, "user", None):
            return cleaned_data

        # Séparation stricte des espaces : un Super-Administrateur ne se
        # connecte jamais depuis l'espace école (et réciproquement).
        if getattr(self.user, "is_superuser", False):
            if self.request is not None:
                _log_audit(
                    self.request,
                    self.user,
                    "CONNEXION_REFUSEE_ESPACE_SUPERADMIN",
                )
            self.user = None
            raise forms.ValidationError(
                self.error_messages["superuser_forbidden"]
            )

        # Vérification d'appartenance à l'établissement sélectionné
        if self.selected_school is not None and not self.user.is_superuser:
            if not user_belongs_to_school(self.user, self.selected_school):
                school = self.selected_school
                code_str = (
                    self.selected_access_code.access_code
                    if self.selected_access_code
                    else normalize_school_code(school.school_code or "")
                )
                if self.request is not None:
                    _log_audit(
                        self.request,
                        self.user,
                        f"CONNEXION_REFUSEE_AUTRE_ECOLE:{school.pk}",
                    )
                self.user = None
                raise forms.ValidationError(
                    self.error_messages["school_mismatch"]
                    % {
                        "school": school.name,
                        "code": code_str,
                    }
                )

        if is_parent_at(self.user, self.selected_school or self.user.institute):
            self.user = None
            raise forms.ValidationError("Utilisez l’espace Parents avec le matricule de votre enfant.")

        # Connexion réussie : réinitialiser le compteur anti brute-force et journaliser
        if self.request is not None:
            reset_rate_limit("login", get_client_ip(self.request))
            if self.selected_school is None and getattr(self.user, "institute", None):
                if self.user.institute.active:
                    set_selected_school_in_session(self.request, self.user.institute)
            _log_audit(
                self.request,
                self.user,
                f"CONNEXION_REUSSIE:{self.selected_school.pk if self.selected_school else 'GLOBAL'}",
            )

        return cleaned_data
