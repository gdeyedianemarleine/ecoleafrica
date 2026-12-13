from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from .workspace import management_required

from .models import PermissionAuditLog, UserMenuPermission, UserSchoolMembership

User = get_user_model()


def get_client_ip(request):
    """Récupère l'adresse IP du client depuis le request."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


@management_required
def permission_matrix_view(request):
    """Matrice de gestion des permissions utilisateur par menu."""
    institute = request.space.school
    # Get all users from this institute with school membership
    user_memberships = (
        UserSchoolMembership.objects.select_related('user')
        .filter(user__is_superuser=False, institute=institute, is_active=True)
        .order_by('user__username')
    )

    # Get all users with their roles
    users_data = []
    roles = {membership.user_id: membership.role for membership in user_memberships}
    users = User.objects.filter(Q(pk__in=roles.keys()) | Q(institute=institute), is_superuser=False)
    for user in users.order_by('username'):
        # Get all menu permissions for this user (institute-scoped)
        user_perms = UserMenuPermission.objects.filter(user=user, institute=institute).select_related('user')

        perms_dict = {pm.menu_item: pm.granted for pm in user_perms}
        users_data.append(
            {
                'user': user,
                'role': roles.get(user.pk, user.requested_role),
                'permissions': perms_dict,
            }
        )

    # Get all menu items
    menu_items = [item[0] for item in UserMenuPermission.MENU_ITEMS]
    menu_labels = dict(UserMenuPermission.MENU_ITEMS)

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'toggle_permission':
            user_id = request.POST.get('user_id')
            menu_item = request.POST.get('menu_item')
            granted = request.POST.get('granted') == 'true'

            if user_id and menu_item in menu_items:
                target_user = get_object_or_404(users, pk=user_id)
                perm, _ = UserMenuPermission.objects.update_or_create(
                    user_id=user_id, menu_item=menu_item, institute=institute, defaults={'granted': granted}
                )
                # Audit logging
                PermissionAuditLog.objects.create(
                    user=request.user,
                    target_user=target_user,
                    menu_item=menu_item,
                    action='toggle',
                    granted=granted,
                    ip_address=get_client_ip(request),
                    user_agent=request.META.get('HTTP_USER_AGENT', '')[:255],
                )
                messages.success(
                    request,
                    f"Permission '{menu_labels.get(menu_item, menu_item)}' "
                    f"{'activée' if granted else 'désactivée'} pour l'utilisateur.",
                )
        elif action == 'bulk_toggle':
            # Handle bulk permission changes
            user_id = request.POST.get('user_id')
            menu_items_to_toggle = [k for k in request.POST.getlist('menu_items') if k in menu_items]
            bulk_action = request.POST.get('bulk_action', 'grant')  # 'grant' or 'revoke'

            if user_id and menu_items_to_toggle:
                target_user = get_object_or_404(users, pk=user_id)
                granted = bulk_action == 'grant'
                for menu_item in menu_items_to_toggle:
                    UserMenuPermission.objects.update_or_create(
                        user_id=user_id, menu_item=menu_item, institute=institute, defaults={'granted': granted}
                    )
                    # Audit logging
                    PermissionAuditLog.objects.create(
                        user=request.user,
                        target_user=target_user,
                        menu_item=menu_item,
                        action='bulk_grant' if granted else 'bulk_revoke',
                        granted=granted,
                        ip_address=get_client_ip(request),
                        user_agent=request.META.get('HTTP_USER_AGENT', '')[:255],
                    )
                action_fr = "accordées" if granted else "révoquées"
                messages.success(request, f"Permissions {action_fr} à l'utilisateur.")
            return redirect('school_modules:permission_matrix')

        return redirect('school_modules:permission_matrix')

    # Build permission matrix for the template
    permission_matrix = []
    for u_data in users_data:
        row = {'user': u_data['user'], 'role': u_data['role'], 'permissions': {}}
        for item_key in menu_items:
            # Get permission state (default to True if no explicit permission)
            row['permissions'][item_key] = u_data['permissions'].get(item_key, True)
        permission_matrix.append(row)

    return render(
        request,
        'school_modules/permission_matrix.html',
        {
            'permission_matrix': permission_matrix,
            'menu_items': UserMenuPermission.MENU_ITEMS,
            'menu_labels': menu_labels,
            'institute': institute,
            'role_choices': UserSchoolMembership.ROLE_CHOICES,
        },
    )
