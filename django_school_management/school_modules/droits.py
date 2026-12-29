"""Lecture des droits d'une personne dans l'école sélectionnée.

Ordre : plafond du rôle, réglage de l'école pour ce rôle, exception pour la personne.
Un refus explicite l'emporte toujours. Sans réglage, seuls les anciens enregistrements s'appliquent.
"""
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from .models import AccessRight, StaffAccess
from .role_policy import ACTIONS, DIRECTION, MENUS, NEVER, canonical, extensible, in_profile

ACTION_LABELS = dict(ACTIONS)
# Verbe affiché dans les refus : « Vous ne pouvez pas modifier … ».
VERBS = {'view': 'ouvrir', 'create': 'ajouter une fiche dans', 'edit': 'modifier', 'delete': 'supprimer dans',
         'print': 'imprimer depuis', 'export': 'exporter depuis', 'validate': 'valider dans'}


class Settings:
    """Réglages de l'école lus une fois : { (module, action) } accordés ou refusés."""

    def __init__(self, school, role, user_id, rows=None, today=None):
        self.role_grants, self.user_grants, self.refused = set(), set(), set()
        role = canonical(role)
        if role in DIRECTION or role in ('student', 'parent', 'subscriber', 'editor', ''):
            return
        if rows is None:
            rows = AccessRight.objects.filter(Q(role=role, user=None) | Q(user_id=user_id), institute=school)
        today = today or timezone.localdate()
        for row in rows:
            key = (row.module, row.action)
            if not row.granted:
                self.refused.add(key)
            elif not row.ends_on or row.ends_on >= today:
                # Un réglage ancien ne traverse jamais un interdit, même après un changement de rôle.
                if row.module not in NEVER and (in_profile(role, row.module) or extensible(role, row.module)):
                    (self.user_grants if row.user_id else self.role_grants).add(key)

    def __bool__(self):
        return bool(self.role_grants or self.user_grants or self.refused)

    @property
    def closed(self):
        return {module for module, action in self.refused if action == 'view'}

    @staticmethod
    def modules(grants):
        return {module for module, action in grants if action == 'view'}


class Years(list):
    """Années d'archives ouvertes ; sans ancien profil, aucune année n'est exclue."""

    def __contains__(self, item):
        return True


class ModuleActions:
    """Remplace l'ancien profil global : `can_create`… répondent pour le module de la page affichée."""

    def __init__(self, space):
        self.space, raw = space, space.raw_permissions
        self.allowed_modules = list(raw.allowed_modules or []) if raw else []
        years = list(raw.archive_sessions or []) if raw else []
        self.archive_sessions = years if space.profile_limits else Years(years)

    def __getattr__(self, name):
        action = name[4:] if name.startswith('can_') else ''
        if action not in ACTION_LABELS:
            raise AttributeError(name)
        return self.space.allows(self.space.focus, action)


def staff_access(school, user):
    return StaffAccess.objects.filter(institute=school, user=user).first()


def contacts(school):
    """Personnes à qui demander un droit : administrateurs actifs de l'école."""
    from django.contrib.auth import get_user_model
    from .models import UserSchoolMembership

    members = UserSchoolMembership.objects.filter(institute=school)
    users = get_user_model().objects.filter(is_active=True, approval_status='a', is_superuser=False).filter(
        Q(pk__in=members.filter(is_active=True, role__in=DIRECTION).values('user_id'))
        | (Q(institute=school, requested_role__in=DIRECTION) & ~Q(pk__in=members.values('user_id'))))
    return [user.get_full_name() or user.username for user in users.order_by('pk')[:2]]


def refusal(space, module='', action='view'):
    """Refus expliqué : ce qui est refusé, que faire et à qui demander."""
    if not space.school:
        if space.ended_on:
            return PermissionDenied(
                f'Votre accès temporaire à cette école a pris fin le {space.ended_on:%d/%m/%Y}. '
                'Demandez à la direction de le prolonger.')
        return PermissionDenied('Aucune école active n’est rattachée à votre compte. Vérifiez l’école choisie à la '
                                'connexion, ou demandez à la direction de rattacher votre compte.')
    name = MENUS.get(module, 'cette page')
    name = f'« {name} »' if module in MENUS else name
    text = f'Avec le rôle {space.label}, vous ne pouvez pas {VERBS[action]} {name}.'
    if space.management:
        return PermissionDenied(text + ' Cette action a été retirée à votre compte.')
    if not extensible(space.role, module) and not in_profile(space.role, module):
        return PermissionDenied(text + ' Cette page est réservée aux personnes habilitées. '
                                'Demandez à la direction de faire cette opération.')
    people = ' ou '.join(contacts(space.school)) or 'la direction'
    return PermissionDenied(f'{text} Si vous en avez besoin, demandez ce droit à {people} : '
                            'il s’accorde dans « Rôles et droits ».')


def role_space(school, role, rows=()):
    """Espace fictif d'un rôle : les mêmes règles de lecture, sans compte."""
    from .role_policy import restrictions
    from .workspace import Workspace

    space = Workspace.__new__(Workspace)
    space.school, space.role, space.user = school, role, None
    settings = Settings(school, role, None, rows=[row for row in rows if not row.user_id])
    opened = settings.modules(settings.role_grants)
    space.__dict__.update(settings=settings, staff_access=None, raw_permissions=None, focus='',
                          denied=restrictions(role, None, settings.closed, opened))
    return space


def person_space(school, user, own=True):
    """Espace de travail d'un agent, tel que ses pages le lisent. `own=False` : sans ses exceptions."""
    from types import SimpleNamespace

    from django_school_management.accounts.views_school_auth import SESSION_SCHOOL_ID_KEY
    from .workspace import workspace

    request = SimpleNamespace(user=user, session={SESSION_SCHOOL_ID_KEY: school.pk}, resolver_match=None,
                              method='GET', GET={}, POST={}, path='')
    space = workspace(request)
    if not own and space.school:
        space.settings = Settings(school, space.role, None, rows=list(AccessRight.objects.filter(
            institute=school, role=canonical(space.role), user=None)))
    return space
