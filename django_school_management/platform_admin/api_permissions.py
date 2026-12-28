"""Droits de l'API plateforme : chaque action exige la permission du catalogue SA qui la décrit."""
from rest_framework import permissions, viewsets

from .models import OperatorRoleAssignment
from .services import log_platform_audit, user_has_platform_permission


def is_operator(user):
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or OperatorRoleAssignment.objects.filter(user=user, is_active=True).exists()


class IsPlatformOperator(permissions.BasePermission):
    """Autorise uniquement un Super-admin ou un opérateur SaaS actif."""

    def has_permission(self, request, view):
        return is_operator(request.user)


class HasPlatformKey(IsPlatformOperator):
    """`view.keys` associe chaque action à une clé. Une action sans clé est réservée au Super-admin."""

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        action = 'update' if view.action == 'partial_update' else view.action
        if action in (None, 'metadata') or request.user.is_superuser:
            return True
        key = view.keys.get(action)
        if key and user_has_platform_permission(request.user, key):
            return True
        log_platform_audit(request.user, key or f'api.{view.basename}.{action}', scope='G', result='denied')
        return False


class PlatformViewSet(viewsets.ModelViewSet):
    """Aucune suppression : l'historique contractuel, financier et d'assistance est conservé."""
    permission_classes = [HasPlatformKey]
    http_method_names = ['get', 'post', 'put', 'patch', 'head', 'options']
    keys = {}


class ReadOnlyPlatformViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [HasPlatformKey]
    keys = {}
