from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from .models import PermissionAuditLog, UserMenuPermission, UserSchoolMembership
from .workspace import management_required

User = get_user_model()
PROTECTED = {'admin', 'director', 'directeur_general', 'fondateur'}


def protected(actor, user, roles):
    return (user.pk == actor.pk or user.is_staff or user.requested_role in PROTECTED
            or roles.get(user.pk) in PROTECTED)


@management_required
def permission_matrix_view(request):
    institute = request.space.school
    roles = dict(UserSchoolMembership.objects.filter(
        institute=institute, is_active=True
    ).values_list('user_id', 'role'))
    users = User.objects.filter(
        Q(pk__in=roles.keys()) | Q(institute=institute), is_superuser=False
    ).order_by('username')
    labels = dict(UserMenuPermission.MENU_ITEMS)
    if request.method == 'POST':
        action = request.POST.get('action')
        raw_id = request.POST.get('user_id', '')
        if not raw_id.isdecimal() or len(raw_id) > 18:
            raise PermissionDenied
        if action == 'toggle_permission' and request.POST.get('granted') in ('true', 'false'):
            items = [request.POST.get('menu_item')]
            grant = request.POST['granted'] == 'true'
            event = 'toggle'
        elif action == 'bulk_toggle' and request.POST.get('bulk_action') in ('grant', 'revoke'):
            items = list(dict.fromkeys(request.POST.getlist('menu_items')))
            grant = request.POST['bulk_action'] == 'grant'
            event = 'bulk_grant' if grant else 'bulk_revoke'
        else:
            raise PermissionDenied
        if not items or not all(key in labels for key in items):
            raise PermissionDenied
        with transaction.atomic():
            target = get_object_or_404(users.select_for_update(), pk=int(raw_id))
            if protected(request.user, target, roles):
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
        return redirect(request.get_full_path())

    query = request.GET.get('q', '').strip()[:100]
    if query:
        users = users.filter(Q(username__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query))
    page = Paginator(users, 15).get_page(request.GET.get('page'))
    denied = set(UserMenuPermission.objects.filter(
        Q(institute=institute) | Q(institute=None), user__in=page.object_list, granted=False
    ).values_list('user_id', 'menu_item'))
    matrix = [{
        'user': user, 'role': roles.get(user.pk, user.requested_role),
        'protected': protected(request.user, user, roles),
        'permissions': {key: (user.pk, key) not in denied for key in labels},
    } for user in page]
    return render(request, 'school_modules/permission_matrix.html', {
        'audit': PermissionAuditLog.objects.filter(institute=institute).select_related(
            'user', 'target_user'
        ).order_by('-performed_at', '-pk')[:15],
        'permission_matrix': matrix, 'menu_items': UserMenuPermission.MENU_ITEMS,
        'institute': institute, 'page': page, 'q': query,
    })
