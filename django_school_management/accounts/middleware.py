"""
Cloisonnement strict entre l'espace ÉCOLE (utilisateurs clients) et
l'espace SUPER-ADMIN (plateforme multi-établissements).

Règles appliquées aux utilisateurs authentifiés :
- Un superuser ne peut pas naviguer dans l'espace école : toute URL école
  le redirige vers la console Super-Admin.
- Un utilisateur école (non-superuser) ne peut pas naviguer dans l'espace
  Super-Admin (console plateforme / administration Django) : toute URL
  Super-Admin le redirige vers son tableau de bord école.
  Seuls les opérateurs plateforme explicitement assignés
  (`OperatorRoleAssignment` actif) conservent l'accès à la console,
  sans jamais pouvoir entrer dans l'administration Django.

Les pages publiques, de connexion et de déconnexion ne sont jamais bloquées.
"""

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse

# Préfixes d'URL réservés à l'espace école (utilisateurs authentifiés).
SCHOOL_PREFIXES = (
    '/dashboard/',
    '/account/',
    '/academics/',
    '/students/',
    '/teachers/',
    '/result/',
    '/institute/',
    '/modules/',
    '/documents-financiers/',
    '/paie-rh/',
    '/notices/dashboard/',
)

# Exceptions dans l'espace école : connexion Super-Admin et déconnexions
# doivent rester accessibles depuis n'importe quel espace.
SCHOOL_EXEMPT_PREFIXES = (
    '/account/super-admin/',
    '/account/auth/logout/',
    '/accounts/logout/',
)

SUPERADMIN_PREFIX = '/platform/'


def _django_admin_prefix():
    slug = (getattr(settings, 'DJANGO_ADMIN_URL', 'inside') or 'inside').strip('/')
    return f'/{slug}/'


def _is_platform_operator(user):
    try:
        from django_school_management.platform_admin.models import (
            OperatorRoleAssignment,
        )
    except Exception:
        return False
    return OperatorRoleAssignment.objects.filter(
        user=user, is_active=True
    ).exists()


class SpaceSeparationMiddleware:
    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if request.user.is_authenticated and bool(request.session.get('family_session')) != (match.namespace == 'parents'):
            raise PermissionDenied
        if request.user.is_authenticated and request.path.startswith(SCHOOL_PREFIXES):
            from django_school_management.school_modules.workspace import workspace

            # Les vues historiques de gestion n'utilisent pas toutes les habilitations de l'école.
            if workspace(request).role == 'parent' and match.view_name not in {
                'index_view', 'account:profile_complete', 'account:dashboard', 'account:accept_invitation',
                'account:school_auth_switch', 'account:school_auth_reset', 'account:school_auth_select',
                'account:verify_school_code_api', 'account:logout', 'financial_documents:verify_document',
            }:
                raise PermissionDenied
        if match.namespace == 'school_modules' and request.user.is_authenticated:
            from django_school_management.school_modules.access import check_access
            check_access(request, match.url_name)

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            path = request.path

            if getattr(user, 'is_superuser', False):
                response = self._block_school_space_for_superuser(request, path)
                if response is not None:
                    return response
            else:
                response = self._block_superadmin_space_for_school_user(
                    request, path
                )
                if response is not None:
                    return response

        response = self.get_response(request)
        if user is not None and user.is_authenticated and request.path.startswith(SCHOOL_PREFIXES):
            from django_school_management.school_modules.visits import record
            record(request, response)
        if request.path.startswith(('/api/', SUPERADMIN_PREFIX, *SCHOOL_PREFIXES, _django_admin_prefix())):
            from django.utils.cache import add_never_cache_headers
            add_never_cache_headers(response)
        return response

    def _block_school_space_for_superuser(self, request, path):
        if path.startswith(SCHOOL_EXEMPT_PREFIXES):
            return None
        if not path.startswith(SCHOOL_PREFIXES):
            return None
        messages.error(
            request,
            "Espace réservé aux Super-Administrateurs : veuillez utiliser "
            "la console Super-Admin pour la gestion multi-établissements.",
        )
        try:
            return redirect(reverse('platform_admin:console'))
        except Exception:
            return redirect('/platform/')

    def _block_superadmin_space_for_school_user(self, request, path):
        admin_prefix = _django_admin_prefix()
        if path.startswith(admin_prefix):
            messages.error(
                request,
                "Accès refusé : l'administration Super-Admin est "
                "strictement réservée aux Super-Administrateurs.",
            )
            return redirect(reverse('index_view'))
        if path.startswith(SUPERADMIN_PREFIX) and not _is_platform_operator(
            request.user
        ):
            messages.error(
                request,
                "Accès refusé : la console Super-Admin est strictement "
                "réservée aux Super-Administrateurs.",
            )
            return redirect(reverse('index_view'))
        return None
