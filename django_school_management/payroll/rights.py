"""Habilitations de paie, contrôlées côté serveur puis reprises par les écrans."""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.views.decorators.cache import never_cache

from django_school_management.school_modules.droits import Settings, staff_access
from django_school_management.school_modules.models import UserMenuPermission, UserSchoolMembership
from django_school_management.school_modules.personnel_forms import NON_STAFF
from django_school_management.school_modules.role_policy import DIRECTION as SCHOOL_DIRECTION
from django_school_management.school_modules.workspace import workspace
from .models import PayrollRight

ALL = frozenset(key for key, _ in PayrollRight.CAPABILITIES)
DIRECTION = frozenset({'staff', 'salary', 'salary_approve', 'approve', 'pay_authorize', 'reports', 'rights'})
ACCOUNTANT = frozenset({'salary', 'compute', 'scales', 'accounting', 'reports'})
ROLES = {
    'admin': ALL, 'director': DIRECTION, 'directeur_general': DIRECTION, 'fondateur': frozenset({'reports'}),
    'accountant': ACCOUNTANT, 'comptable': ACCOUNTANT, 'econome': ACCOUNTANT | {'pay_execute'},
    'caissiere': frozenset({'pay_execute'}),
    'directeur_etudes': frozenset({'hours'}), 'academic_officer': frozenset({'hours'}),
}
SALARY_VIEW = frozenset({'salary', 'salary_approve', 'compute', 'approve'})
# Interdit du projet : l'informaticien ne voit aucun montant de paie, même avec une habilitation individuelle.
WITHOUT_AMOUNTS = {'informaticien': frozenset({'staff', 'hours'})}


def granted(user, school, role, denied=(), refused=None):
    """Habilitations d’un compte dans une école : rôle, puis ajouts et retraits individuels."""
    if refused is None:
        # Hors de l'école sélectionnée : fin d'accès et refus se lisent ici.
        access = staff_access(school, user) if school and role not in SCHOOL_DIRECTION else None
        refused = bool(access and access.expired) or 'payroll' in Settings(school, role, user.pk).closed
    if refused or not school or role in NON_STAFF or UserMenuPermission.objects.filter(
            user=user, menu_item='payroll', granted=False, institute=school).exists():
        return frozenset()
    caps = set() if 'payroll' in denied else set(ROLES.get(role, ()))
    for right in PayrollRight.objects.filter(institute=school, user=user):
        (caps.add if right.granted else caps.discard)(right.capability)
    return frozenset(caps) & WITHOUT_AMOUNTS.get(role, ALL)


def capabilities(request):
    if not hasattr(request, '_payroll_caps'):
        space = workspace(request)
        request._payroll_caps = granted(request.user, space.school, space.role, space.denied,
                                        'payroll' in space.settings.closed) if space.school else frozenset()
    return request._payroll_caps


def report_schools(user):
    """Écoles dont l’utilisateur peut comparer la masse salariale."""
    return [m.institute for m in UserSchoolMembership.objects.filter(user=user, is_active=True, institute__active=True)
            .select_related('institute') if 'reports' in granted(user, m.institute, m.role)]


def require(request, *needed):
    """Au moins une des habilitations citées."""
    if not capabilities(request).intersection(needed):
        raise PermissionDenied


def allow(*needed, export=False, closed=False):
    """`closed` : écriture permise même si l’exercice financier est clôturé."""
    def decorate(view):
        @login_required
        @never_cache
        @wraps(view)
        def checked(request, *args, **kwargs):
            require(request, *needed)
            space = workspace(request)
            if request.method not in ('GET', 'HEAD'):
                if space.policy.finance_mode != 'open' and not closed:
                    raise PermissionDenied('Exercice clôturé')
                if space.permissions and not (space.permissions.can_create and space.permissions.can_edit):
                    raise PermissionDenied
            if export and space.permissions and not space.permissions.can_export:
                raise PermissionDenied
            request.school = space.school
            return view(request, *args, **kwargs)
        return checked
    return decorate


def separate(institute, first, second, message):
    """Double contrôle : la personne qui prépare n’est pas celle qui approuve."""
    from .models import PayrollSettings
    if PayrollSettings.of(institute).dual_control and first and second and first == second.pk:
        raise PermissionDenied(message)
