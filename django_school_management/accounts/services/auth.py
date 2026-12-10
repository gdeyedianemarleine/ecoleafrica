from django.contrib.auth.models import Group
from django.contrib.auth import authenticate, login
from django.contrib.auth import get_user_model

User = get_user_model()

from django_school_management.accounts.constants import (
    ProfileApprovalStatusEnum,
    AccountTypesEnum,
)
from django_school_management.accounts.models import (
    CommonUserProfile,
    CustomGroup,
)
from django_school_management.accounts.request_context import (
    RequestUserContext,
)


class SchoolCodeAuthService:
    """
    Service pour gérer l'authentification par school_code.
    Permet aux utilisateurs de s'authentifier avec leur code école.
    """

    @staticmethod
    def _is_school_code_format(username):
        """
        Détermine si le nom d'utilisateur ressemble à un school_code.
        Format attendu: 3 lettres + 3 chiffres (ex: ECD001, SCH002)
        """
        import re
        if not username:
            return False
        if len(username) < 5:
            return False

        # Vérifier le format: lettres suivies de chiffres
        pattern = r'^[A-Za-z]{3}\d{3,}$'
        return bool(re.match(pattern, username))

    @staticmethod
    def authenticate_by_school_code(school_code, password, request=None):
        """
        Authentifie un utilisateur via son school_code et mot de passe.

        Args:
            school_code: Le code de l'école (ex: ECD001)
            password: Le mot de passe de l'utilisateur
            request: L'objet request HTTP (optionnel)

        Returns:
            User: L'utilisateur authentifié, ou None si l'authentification échoue
        """
        if not school_code or not password:
            return None

        try:
            from django_school_management.institute.models import InstituteProfile
            institute = InstituteProfile.objects.get(school_code__iexact=school_code)

            # Chercher les utilisateurs de cet institut par institute
            users_queryset = User.objects.filter(institute=institute)

            for user in users_queryset:
                if user.check_password(password):
                    return user

            return None

        except InstituteProfile.DoesNotExist:
            return None
        except Exception:
            return None

    @staticmethod
    def login_school_code_user(request, school_code, password):
        """
        Authentifie et connecte un utilisateur via school_code.

        Args:
            request: L'objet request HTTP
            school_code: Le code de l'école
            password: Le mot de passe

        Returns:
            tuple: (user, error_message) - user=None si échec
        """
        user = SchoolCodeAuthService.authenticate_by_school_code(
            school_code, password, request
        )

        if user:
            if user.is_active and user.approval_status == 'a':
                login(request, user)
                return user, None
            else:
                return None, "Compte inactif ou non validé"

        return None, "Identifiants incorrects"

    @staticmethod
    def get_school_info(school_code):
        """
        Récupère les informations d'un établissement par son school_code.

        Args:
            school_code: Le code de l'école

        Returns:
            InstituteProfile: Le profil de l'institut, ou None
        """
        from django_school_management.institute.models import InstituteProfile
        try:
            return InstituteProfile.objects.get(school_code__iexact=school_code)
        except InstituteProfile.DoesNotExist:
            return None


def create_profile_for_approved_account(user):
    if user.approval_status == ProfileApprovalStatusEnum.approved.value:
        profile, created = CommonUserProfile.objects.get_or_create(user=user)
        return profile, created
    return None, None


def handle_superuser_creation(user):
    create_profile_for_approved_account(user)
    user.approval_status = ProfileApprovalStatusEnum.approved.value
    user.requested_role = AccountTypesEnum.admin.value
    if not user.institute:
        from django_school_management.institute.models import InstituteProfile
        active = InstituteProfile.objects.filter(active=True).first()
        if active:
            user.institute = active
    user.save()


def _get_or_create_custom_group(role_name, creator):
    """Safely get or create a CustomGroup, handling the case where a base
    Group already exists (e.g. from seed data) without a CustomGroup child row."""
    try:
        return CustomGroup.objects.get(name=role_name)
    except CustomGroup.DoesNotExist:
        pass

    try:
        base_group = Group.objects.get(name=role_name)
        custom = CustomGroup(group_ptr=base_group, group_creator=creator)
        custom.save_base(raw=True)
        return CustomGroup.objects.get(pk=base_group.pk)
    except Group.DoesNotExist:
        return CustomGroup.objects.create(
            name=role_name,
            group_creator=creator,
        )


def assign_role_based_groups(user):
    already_assigned_to_group = user.groups.filter(
        name=user.requested_role
    ).exists()
    if (
        user.approval_status == ProfileApprovalStatusEnum.approved.value
        and not already_assigned_to_group
    ):
        group_creator = RequestUserContext.get_current_user()
        group = _get_or_create_custom_group(user.requested_role, group_creator)
        user.groups.add(group)
