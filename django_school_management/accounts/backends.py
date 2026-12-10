"""
Backend d'authentification personnalisé pour ECOLE_PRO_AFRICA.
Supporte l'authentification par:
- Email (standard)
- School Code (nouveau)
"""

from django.contrib.auth.backends import ModelBackend
from django.contrib.auth import get_user_model
from django.db.models import Q

User = get_user_model()


class SchoolCodeBackend(ModelBackend):
    """
    Backend d'authentification permettant la connexion via school_code.

    Cette authentification permet à un utilisateur de se connecter en utilisant
    le code de son école au lieu de son nom d'utilisateur/email.

    Flow:
    1. L'utilisateur entre son school_code et son mot de passe
    2. Le système trouve l'InstituteProfile correspondant au school_code
    3. Le système trouve les utilisateurs associés à cet institut
    4. Le système valide le mot de passe
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None:
            return None

        user = None

        # Vérifier si le username ressemble à un school_code
        # Les school codes ont généralement le format: XXX### (ex: ECD001)
        if self._is_school_code_format(username):
            # Rechercher par school_code
            try:
                from django_school_management.institute.models import InstituteProfile
                institute = InstituteProfile.objects.get(school_code__iexact=username)

                # Chercher les utilisateurs de cet institut par institute
                # L'authentification school_code doit correspondre à l'institut
                users_queryset = User.objects.filter(institute=institute)

                for user in users_queryset:
                    if user.check_password(password):
                        return user

            except InstituteProfile.DoesNotExist:
                return None
            except Exception:
                return None

        # Fallback vers authentification standard par email/username
        # Cette partie est gérée par le ModelBackend standard via allauth
        return None

    def _is_school_code_format(self, username):
        """
        Détermine si le nom d'utilisateur ressemble à un school_code.
        Format attendu: 3 lettres + 3 chiffres (ex: ECD001, SCH002)
        """
        if not username:
            return False
        if len(username) < 5:
            return False

        # Vérifier le format: lettres suivies de chiffres
        import re
        pattern = r'^[A-Za-z]{3}\d{3,}$'
        return bool(re.match(pattern, username))

    def get_user(self, user_id):
        try:
            return User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return None