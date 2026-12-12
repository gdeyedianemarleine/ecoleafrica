"""
Backend d'authentification personnalisé pour ECOLE_PRO_AFRICA.
Supporte :
- Authentification en 2 étapes : (code unique 4 chiffres ou alternatif + email/username + mot de passe)
  avec vérification d'appartenance à l'établissement (User.institute ou UserSchoolMembership, sauf superuser).
- Authentification directe par school_code + mot de passe (rétrocompatibilité).
"""

import re

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q

from .views_school_auth import resolve_school_by_code, user_belongs_to_school

User = get_user_model()


class SchoolCodeBackend(ModelBackend):
    """
    Backend d'authentification permettant la connexion via code unique d'établissement
    (en 2 étapes avec vérification d'appartenance, ou rétrocompatibilité directe).
    """

    def user_can_authenticate(self, user):
        # Séparation stricte des espaces : un superuser ne se connecte
        # JAMAIS via l'espace école (voir SuperAdminBackend pour l'inverse).
        if getattr(user, 'is_superuser', False):
            return False
        return super().user_can_authenticate(user)

    def authenticate(
        self,
        request,
        username=None,
        password=None,
        email=None,
        school_code=None,
        **kwargs,
    ):
        if password is None:
            return None

        # 1. Authentification en 2 étapes explicite (school_code + email/username + password)
        if school_code:
            institute, _, error_msg, _ = resolve_school_by_code(school_code)
            if error_msg or institute is None:
                return None

            identifier = (email or username or "").strip()
            if not identifier:
                return None

            candidates = User.objects.filter(
                Q(email__iexact=identifier) | Q(username__iexact=identifier)
            )
            for user in candidates:
                if user.check_password(password) and self.user_can_authenticate(user):
                    if user_belongs_to_school(user, institute):
                        return user
            return None

        # 2. Authentification directe par school_code (ex: login='ECD001')
        if username and self._is_school_code_format(username):
            institute, _, error_msg, _ = resolve_school_by_code(username)
            if error_msg or institute is None:
                return None

            users_queryset = User.objects.filter(institute=institute)
            for user in users_queryset:
                if user.check_password(password) and self.user_can_authenticate(user):
                    return user

        # Fallback vers allauth.account.auth_backends.AuthenticationBackend / ModelBackend
        return None

    def _is_school_code_format(self, username):
        if not username or len(username) < 5:
            return False
        pattern = r"^[A-Za-z]{3}\d{3,}$"
        return bool(re.match(pattern, username))

    def get_user(self, user_id):
        # Restauration de session volontairement neutre : la séparation
        # des espaces est appliquée à l'authentification (ci-dessus),
        # au formulaire école et par SpaceSeparationMiddleware.
        try:
            return User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return None


class SuperAdminBackend(ModelBackend):
    """
    Backend réservé à l'espace Super-Admin (multi-établissements) :
    seuls les comptes `is_superuser=True` peuvent s'y authentifier.
    Aucun compte école (même administrateur d'établissement) n'est accepté.
    """

    def user_can_authenticate(self, user):
        if not getattr(user, 'is_superuser', False):
            return False
        return bool(getattr(user, 'is_active', True))

    def authenticate(self, request, username=None, password=None,
                     email=None, **kwargs):
        if password is None:
            return None
        identifier = (email or username or '').strip()
        if not identifier:
            return None
        candidates = User.objects.filter(
            Q(email__iexact=identifier) | Q(username__iexact=identifier)
        )
        for user in candidates:
            if user.check_password(password) and self.user_can_authenticate(user):
                return user
        return None

    def get_user(self, user_id):
        try:
            return User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return None
