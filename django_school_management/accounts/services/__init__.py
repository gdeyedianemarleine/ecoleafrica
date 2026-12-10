"""Services pour l'application accounts."""

from .auth import (
    create_profile_for_approved_account,
    handle_superuser_creation,
    assign_role_based_groups,
    SchoolCodeAuthService,
)

__all__ = [
    'create_profile_for_approved_account',
    'handle_superuser_creation',
    'assign_role_based_groups',
    'SchoolCodeAuthService',
]