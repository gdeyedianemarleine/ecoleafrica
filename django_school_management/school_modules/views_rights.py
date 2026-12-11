from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.institute.models import InstituteProfile

from .models import PermissionAuditLog, UserMenuPermission, UserSchoolMembership

User = get_user_model()


def get_client_ip(request):
    """Récupère l'adresse IP du client depuis le request."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def require_school_admin(view_func):
    """
    Decorator to ensure user is a school admin for the current institute.
    """
    @login_required
    def _wrapped_view(request, *args, **kwargs):
        user = request.user
        # Check if user is a superadmin (can access all schools)
        if user.is_superuser:
            return view_func(request, *args, **kwargs)
        # Check if user has admin role for the current institute
        institute = getattr(request, 'request_institute', None) or user.institute
        if not institute:
            messages.error(request, 'Accès refusé : aucune école associée.')
            return redirect('school_modules:parametrage_hub')
        try:
            membership = UserSchoolMembership.objects.get(
                user=user,
                institute=institute,
                is_active=True
            )
            if membership.role not in ('admin', 'director'):
                messages.error(request, 'Accès refusé : réservé aux administrateurs et chefs d\'établissement.')
                return redirect('school_modules:parametrage_hub')
        except UserSchoolMembership.DoesNotExist:
            messages.error(request, 'Accès refusé : vous devez être administrateur de cette école.')
            return redirect('school_modules:parametrage_hub')
        return view_func(request, *args, **kwargs)
    return _wrapped_view


@login_required
@require_school_admin
def permission_matrix_view(request):
    """Matrice de gestion des permissions utilisateur par menu."""
    institute = getattr(request, 'request_institute', None) or request.user.institute
    if not institute:
        institute = InstituteProfile.objects.filter(active=True).first()

    # Get all users from this institute with school membership
    user_memberships = UserSchoolMembership.objects.select_related('user').filter(
        institute=institute,
        is_active=True
    ).order_by('user__username')

    # Get all users with their roles
    users_data = []
    for membership in user_memberships:
        user = membership.user
        # Get all menu permissions for this user (institute-scoped)
        user_perms = UserMenuPermission.objects.filter(
            user=user,
            institute=institute
        ).select_related('user')

        perms_dict = {pm.menu_item: pm.granted for pm in user_perms}
        users_data.append({
            'user': user,
            'role': membership.role,
            'permissions': perms_dict,
        })

    # Get all menu items
    menu_items = [item[0] for item in UserMenuPermission.MENU_ITEMS]
    menu_labels = dict(UserMenuPermission.MENU_ITEMS)

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'toggle_permission':
            user_id = request.POST.get('user_id')
            menu_item = request.POST.get('menu_item')
            granted = request.POST.get('granted') == 'true'

            if user_id and menu_item:
                target_user = get_object_or_404(User, pk=user_id)
                perm, _ = UserMenuPermission.objects.update_or_create(
                    user_id=user_id,
                    menu_item=menu_item,
                    institute=institute,
                    defaults={'granted': granted}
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
                    f"{'activée' if granted else 'désactivée'} pour l'utilisateur."
                )
        elif action == 'bulk_toggle':
            # Handle bulk permission changes
            user_id = request.POST.get('user_id')
            menu_items_to_toggle = request.POST.getlist('menu_items')
            bulk_action = request.POST.get('bulk_action', 'grant')  # 'grant' or 'revoke'

            if user_id and menu_items_to_toggle:
                target_user = get_object_or_404(User, pk=user_id)
                granted = bulk_action == 'grant'
                for menu_item in menu_items_to_toggle:
                    UserMenuPermission.objects.update_or_create(
                        user_id=user_id,
                        menu_item=menu_item,
                        institute=institute,
                        defaults={'granted': granted}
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
        row = {
            'user': u_data['user'],
            'role': u_data['role'],
            'permissions': {}
        }
        for item_key in menu_items:
            # Get permission state (default to True if no explicit permission)
            row['permissions'][item_key] = u_data['permissions'].get(item_key, True)
        permission_matrix.append(row)

    return render(request, 'school_modules/permission_matrix.html', {
        'permission_matrix': permission_matrix,
        'menu_items': UserMenuPermission.MENU_ITEMS,
        'menu_labels': menu_labels,
        'institute': institute,
        'role_choices': UserSchoolMembership.ROLE_CHOICES,
    })