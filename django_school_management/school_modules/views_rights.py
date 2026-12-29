"""Droits locaux par rôle effectif dans l’établissement sélectionné."""
from collections import defaultdict

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .droits import Settings
from .models import AccessRight, PermissionAuditLog, StaffAccess, UserMenuPermission, UserSchoolMembership
from .role_policy import DESCRIPTIONS, DIRECTION, canonical, module_names, restrictions
from .workspace import management_required

User = get_user_model()
ROLE_LABELS = dict(User.REQUESTED_ACCOUNT_TYPE_CHOICES)
ROLE_LABELS['teacher'] = 'Enseignant'


def protected(actor, user, roles):
    return (user.pk == actor.pk or user.is_staff or user.requested_role in DIRECTION
            or roles.get(user.pk) in DIRECTION)


def members(institute):
    memberships = UserSchoolMembership.objects.filter(institute=institute)
    roles = dict(memberships.filter(is_active=True).values_list('user_id', 'role'))
    users = User.objects.filter(
        Q(pk__in=roles) | (Q(institute=institute) & ~Q(pk__in=memberships.values('user_id'))), is_superuser=False
    ).order_by('username')
    return roles, users


def editable_agents(actor, institute):
    """Comptes modifiables par la direction de cette école seule : jamais le sien, la direction ni un agent partagé."""
    shared = UserSchoolMembership.objects.filter(
        Q(institute=institute, role__in=DIRECTION) | Q(institute=institute, is_active=False)
        | (~Q(institute=institute) & Q(is_active=True))).values('user_id')
    return User.objects.filter(institute=institute, is_superuser=False).exclude(
        Q(pk=actor.pk) | Q(is_staff=True) | Q(requested_role__in=DIRECTION) | Q(pk__in=shared))


def rights_rows(actor, institute, users, roles):
    local, global_denials = defaultdict(set), defaultdict(set)
    for uid, school, key in UserMenuPermission.objects.filter(
        Q(institute=institute) | Q(institute=None), user__in=users, granted=False
    ).values_list('user_id', 'institute_id', 'menu_item'):
        (local if school else global_denials)[uid].add(key)
    shared = set(UserSchoolMembership.objects.filter(user__in=users, is_active=True)
                 .exclude(institute=institute).values_list('user_id', flat=True))
    rules = list(AccessRight.objects.filter(Q(user=None) | Q(user__in=users), institute=institute))
    following = set(StaffAccess.objects.filter(
        institute=institute, user__in=users, follow_role=True).values_list('user_id', flat=True))
    for user in users:
        role = roles.get(user.pk, user.requested_role)
        settings = Settings(institute, role, user.pk, rows=[
            row for row in rules if row.user_id == user.pk or not row.user_id and row.role == canonical(role)])
        profile = None if user.pk in following else getattr(user, 'module_permission', None)
        personal = settings.modules(settings.user_grants)
        opened = personal | settings.modules(settings.role_grants)
        locked = restrictions(role, profile, global_denials[user.pk] | settings.closed, opened, personal)
        denied = restrictions(role, profile, global_denials[user.pk] | settings.closed | local[user.pk], opened, personal)
        active = user.is_active and user.approval_status == 'a'
        labels = module_names(role)
        items = []
        for key, label in labels.items():
            reason = ''
            if key in locked:
                reason = 'Refusé dans « Rôles et droits »' if key in settings.closed else 'Limité par le profil'
            elif key in denied and key not in local[user.pk]:
                reason = 'Module parent désactivé'
            items.append((key, label, key not in denied, reason))
        actions = [(name, label) for name, label in (
            ('can_create', 'Créer'), ('can_edit', 'Modifier'), ('can_delete', 'Supprimer'),
            ('can_print', 'Imprimer'), ('can_export', 'Exporter')
        ) if not profile or getattr(profile, name)]
        yield {
            'user': user, 'active': active, 'role': role, 'label': ROLE_LABELS.get(role, role),
            'description': DESCRIPTIONS.get(canonical(role), ''), 'items': items,
            'protected': protected(actor, user, roles), 'primary': user.institute_id == institute.pk and user.pk not in shared,
            'allowed': sum(item[2] for item in items), 'actions': [label for _, label in actions],
        }


@transaction.atomic
def change_rights(request, institute, users):
    data = request.POST
    raw_id = data.get('user_id', '')
    if not request.space.can_edit or not raw_id.isdecimal() or len(raw_id) > 18:
        raise PermissionDenied
    target = get_object_or_404(users.select_for_update(), pk=int(raw_id))
    membership = UserSchoolMembership.objects.select_for_update().filter(user=target, institute=institute).first()
    if membership and not membership.is_active or not membership and target.institute_id != institute.pk:
        raise PermissionDenied
    role = membership.role if membership else target.requested_role
    if protected(request.user, target, {target.pk: role}) or data.get('role', role) != role:
        raise PermissionDenied
    if data.get('ecole', str(institute.pk)) != str(institute.pk):
        raise PermissionDenied
    action = data.get('action')
    if action == 'toggle_permission' and data.get('granted') in ('true', 'false'):
        items = [data.get('menu_item')]
        grant = data['granted'] == 'true'
        event = 'toggle'
    elif action == 'bulk_toggle' and data.get('bulk_action') in ('grant', 'revoke'):
        items = list(dict.fromkeys(data.getlist('menu_items')))
        grant = data['bulk_action'] == 'grant'
        event = 'bulk_grant' if grant else 'bulk_revoke'
    else:
        raise PermissionDenied
    if not items or not set(items) <= module_names(role).keys():
        raise PermissionDenied
    if grant:
        global_denials = UserMenuPermission.objects.filter(
            user=target, institute=None, granted=False).values_list('menu_item', flat=True)
        settings = Settings(institute, role, target.pk)
        follow = StaffAccess.objects.filter(user=target, institute=institute, follow_role=True).exists()
        personal = settings.modules(settings.user_grants)
        locked = restrictions(role, None if follow else getattr(target, 'module_permission', None),
                              settings.closed.union(global_denials),
                              personal | settings.modules(settings.role_grants), personal)
        if set(items) & locked:
            raise PermissionDenied
    for key in items:
        UserMenuPermission.objects.update_or_create(
            user=target, menu_item=key, institute=institute, defaults={'granted': grant}
        )
        PermissionAuditLog.objects.create(
            institute=institute, user=request.user, target_user=target, menu_item=key, action=event, granted=grant,
            ip_address=request.META.get('REMOTE_ADDR', '')[:45], user_agent=request.META.get('HTTP_USER_AGENT', '')[:255],
        )
    messages.success(request, f"Droits mis à jour pour {target.username}.")


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def permission_matrix_view(request, readonly=False):
    institute = request.space.school
    if 'droits' in request.space.denied:
        raise PermissionDenied
    roles, users = members(institute)
    if request.method == 'POST':
        if readonly:
            raise PermissionDenied
        change_rights(request, institute, users)
        return redirect(request.get_full_path())
    query = request.GET.get('q', '').strip()[:100]
    role = canonical(request.GET.get('role', ''))
    if role:
        keys = [k for k in ROLE_LABELS if canonical(k) == role]
        ids = [uid for uid, value in roles.items() if value in keys]
        users = users.filter(Q(pk__in=ids) | (Q(requested_role__in=keys) & ~Q(pk__in=roles)))
    if query:
        users = users.filter(Q(username__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query))
    page = Paginator(users.select_related('module_permission'), 15).get_page(request.GET.get('page'))
    return render(request, 'school_modules/permission_matrix.html', {
        'audit': PermissionAuditLog.objects.filter(institute=institute).select_related(
            'user', 'target_user'
        ).order_by('-performed_at', '-pk')[:15],
        'permission_matrix': list(rights_rows(request.user, institute, page.object_list, roles)),
        'institute': institute, 'page_obj': page, 'q': query, 'role': role,
        'role_choices': [(key, name) for key, name in ROLE_LABELS.items() if canonical(key) == key],
        'editable': request.space.can_edit and not readonly, 'readonly': readonly,
    })
