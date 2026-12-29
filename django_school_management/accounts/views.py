from functools import wraps
from urllib.parse import urlencode, urlsplit

from django.views.decorators.cache import never_cache
from rolepermissions.roles import assign_role
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test, login_required
from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.views.generic import RedirectView
from django.views.generic.edit import UpdateView
from django.urls import reverse

from .constants import AccountURLConstants
from .forms import (
    ProfileCompleteForm,
    ApprovalProfileUpdateForm,
    ManagedStaffForm,
    SchoolRegistrationForm,
    UserChangeFormDashboard,
)
from django_school_management.mixins.no_permission import LoginRequiredNoPermissionMixin
from .models import User
from django.db import transaction
from django_school_management.school_modules.workspace import management_required
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from .forms import REQUEST_ROLES, ROLE_LABELS
from .services.user_creation import create_staff_account
from permission_handlers.administrative import (
    user_is_admin_su_or_ac_officer,
)
from permission_handlers.basic import can_access_dashboard
from .validators import validate_profile_image


def _return_path(request):
    path = (request.POST.get('next') or request.GET.get('next') or '').strip()
    if (not path.startswith('/') or path.startswith('//') or '\\' in path
            or not url_has_allowed_host_and_scheme(path, allowed_hosts=set())
            or urlsplit(path).path.rstrip('/') == reverse(AccountURLConstants.profile_complete).rstrip('/')):
        return ''
    return path


@never_cache
@login_required(login_url='account_login')
def profile_complete(request):
    user = request.user
    next_url = _return_path(request)
    if user.is_superuser:
        return redirect('platform_admin:console')
    if can_access_dashboard(user):
        return redirect(next_url or 'index_view')
    if user.approval_status == 'a':
        return redirect(user.get_author_url())

    submit = request.method == 'POST' and user.approval_status in ('n', 'd')
    form = ProfileCompleteForm(request.POST if submit else None, instance=user)
    if submit and form.is_valid():
        updated = User.objects.filter(pk=user.pk, approval_status__in=('n', 'd')).update(
            approval_status='p', **form.cleaned_data)
        if updated:
            messages.success(request, 'Votre demande a été transmise à l’administration.')
        target = reverse(AccountURLConstants.profile_complete)
        return redirect(target + ('?' + urlencode({'next': next_url}) if next_url else ''))

    destination = ''
    if next_url:
        destination = ('Impressions' if next_url.startswith(reverse('school_modules:impressions_hub'))
                       else 'Page demandée')
    return render(request, 'account/profile_complete.html', {
        'verification_form': form, 'approval_status': user.approval_status,
        'next_url': next_url, 'destination_label': destination,
        'role_label': ROLE_LABELS.get(user.requested_role, ''),
    })


@login_required(login_url='account_login')
@user_passes_test(
    can_access_dashboard,
    login_url=AccountURLConstants.profile_complete
)
def dashboard(request):
    from django_school_management.school_modules.workspace import workspace

    if request.user.is_superuser:
        return redirect('platform_admin:console')
    space = workspace(request)
    if space.role == 'parent':
        return redirect('parents:home')
    institute = space.school
    is_admin = space.management or (not request.user.institute_id and request.user.requested_role == 'admin')

    if request.GET.get('skip_onboarding'):
        request.session['skip_onboarding'] = True

    skipped = request.session.get('skip_onboarding', False)

    if (is_admin and not skipped and institute and not institute.onboarding_completed
            and space.configure and (not space.permissions or space.permissions.can_edit)):
        return redirect('school_modules:configuration')

    return render(request, 'dashboard.html', space.dashboard())


def _approver(view):
    """Direction de l'école active : elle seule accepte les demandes d'accès à cette école."""
    @management_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        if not request.space.school or 'droits' in request.space.denied:
            raise PermissionDenied
        if request.method == 'POST' and not request.space.can_edit:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return checked


@_approver
@require_POST
@transaction.atomic
def user_approval(request, pk, approved):
    user = get_object_or_404(_pending(request).select_for_update(), pk=pk)
    if approved == 1 and user.requested_role in REQUEST_ROLES:
        _approve(request, user)
    elif approved == 0:
        user.approval_status = 'd'
        user.save(update_fields=['approval_status'])
        messages.success(request, f'Demande de {user} refusée.')
    else:
        messages.error(request, 'Sélectionnez un rôle scolaire autorisé avant de valider.')
    return redirect(AccountURLConstants.user_requests)


def _pending(request):
    return User.objects.filter(
        approval_status='p', is_superuser=False, institute=request.space.school,
    ).exclude(pk=request.user.pk)


def _approve(request, user):
    if user.requested_role in ('academic_officer', 'teacher', 'student'):
        assign_role(user, user.requested_role)
    user.approval_status = 'a'
    user.save(update_fields=['approval_status', 'requested_role'])
    messages.success(request, f'Le compte de {user} a été validé.')


@_approver
@transaction.atomic
def user_approval_with_modification(request, pk):
    user = get_object_or_404(_pending(request).select_for_update(), pk=pk)
    form = ApprovalProfileUpdateForm(request.POST if request.method == 'POST' else None, instance=user)
    if request.method == 'POST' and form.is_valid():
        _approve(request, user)
        return redirect(AccountURLConstants.user_requests)
    return render(request, 'account/modify_approval.html', {'form': form, 'applicant': user})


# Un compte se crée dans l'école active, avec un rôle scolaire, depuis la page Utilisateurs.
add_user_view = accounts_view = RedirectView.as_view(pattern_name='school_modules:user_access')
groups_view = RedirectView.as_view(pattern_name='school_modules:user_privileges')


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(user_is_admin_su_or_ac_officer, login_url=AccountURLConstants.permission_error)
def create_staff_account_view(request):
    from django_school_management.school_modules.workspace import workspace, SESSION_SCHOOL_ID_KEY

    selected = request.session.get(SESSION_SCHOOL_ID_KEY)
    space = workspace(request)
    if (selected or request.user.institute_id or space.school) and not space.can_add_staff:
        raise PermissionDenied
    if request.method == 'POST':
        form = ManagedStaffForm(request.POST, administrator=request.user.requested_role == "admin")
        if form.is_valid():
            try:
                utilisateur = create_staff_account(
                    actor=request.user,
                    institute=space.school,
                    data=form.cleaned_data,
                )
            except ValidationError as exc:
                if hasattr(exc, 'message_dict'):
                    for champ, messages_erreur in exc.message_dict.items():
                        for message in messages_erreur:
                            form.add_error(
                                champ if champ in form.fields else None,
                                message,
                            )
                else:
                    for message in exc.messages:
                        form.add_error(None, message)
            except PermissionError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    f'Compte de {utilisateur.last_name} '
                    f'{utilisateur.first_name} créé avec succès.',
                )
                return redirect('account:create_staff_account')
    else:
        form = ManagedStaffForm(administrator=request.user.requested_role == "admin")
    return render(
        request,
        'account/create_staff_account.html',
        {'form': form},
    )


@never_cache
def register_view(request):
    """
    Inscription utilisateur publique (espace école), basée sur les champs
    « Création de compte personnel » : réservée aux personnes sans compte.
    L'établissement doit d'abord être sélectionné (code à 4 chiffres) sur
    la page de connexion ; le compte créé reste en attente de validation
    par l'administration de l'établissement.
    """
    from .views_school_auth import get_selected_school_from_session

    selected_school = get_selected_school_from_session(request)
    if selected_school is None:
        messages.error(
            request,
            "Veuillez d'abord sélectionner votre établissement "
            "(code à 4 chiffres) sur la page de connexion.",
        )
        return redirect('account_login')

    if request.method == 'POST':
        form = SchoolRegistrationForm(request.POST)
        if form.is_valid():
            try:
                create_staff_account(
                    actor=None,
                    data=form.cleaned_data,
                    institute=selected_school,
                )
            except ValidationError as exc:
                if hasattr(exc, 'message_dict'):
                    for champ, messages_erreur in exc.message_dict.items():
                        for message in messages_erreur:
                            form.add_error(
                                champ if champ in form.fields else None,
                                message,
                            )
                else:
                    for message in exc.messages:
                        form.add_error(None, message)
            except PermissionError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    "Votre compte a été créé avec succès. Il est en "
                    "attente de validation par l'administration de "
                    f"{selected_school.name}.",
                )
                return redirect('account_login')
    else:
        form = SchoolRegistrationForm()
    return render(
        request,
        'account/school_register.html',
        {'form': form, 'selected_school': selected_school},
    )


@_approver
def user_requests_list(request):
    return render(request, 'account/user_requests.html', {'pending': _pending(request).order_by('date_joined')})


@login_required(login_url='account_login')
def profile_picture_upload(request):
    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Method not allowed'}, status=405)

    image = request.FILES.get('profile-picture')
    if not image:
        return JsonResponse({'status': 'error', 'message': 'No file provided'}, status=400)

    try:
        validate_profile_image(image)
    except ValidationError as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=400)

    request.user.profile.profile_picture = image
    request.user.profile.save()
    return JsonResponse({'status': 'ok', 'imgUrl': request.user.profile.profile_picture.url})


class UserUpdateView(LoginRequiredNoPermissionMixin, UserPassesTestMixin, UpdateView):
    form_class = UserChangeFormDashboard
    template_name = 'account/dashboard/update_user.html'

    def test_func(self):
        from django_school_management.school_modules.workspace import workspace

        self.space = workspace(self.request)
        return self.space.management and 'droits' not in self.space.denied

    def get_queryset(self):
        # Ni son propre compte, ni un compte de direction : personne ne s'accorde un rôle ici.
        from django_school_management.school_modules.views_rights import editable_agents
        return editable_agents(self.request.user, self.space.school)

    def get_form(self, form_class=None):
        """Rôle et accès : réservés aux agents. Un compte de direction ne perd jamais son accès par cette page."""
        from django_school_management.school_modules.role_policy import DIRECTION
        from django_school_management.school_modules.views_academic import school_agents

        form = super().get_form(form_class)
        if school_agents(self.request.user, self.space.school).filter(pk=form.instance.pk).exists():
            role = form.fields['requested_role']
            role.choices = [choice for choice in role.choices if choice[0] not in DIRECTION]
        else:
            del form.fields['requested_role'], form.fields['approval_status']
        return form

    @transaction.atomic
    def form_valid(self, form):
        from django_school_management.school_modules.views_academic import give_role

        if not self.space.allows('droits', 'edit'):
            raise PermissionDenied
        role = form.cleaned_data.get('requested_role')
        if role and 'requested_role' in form.changed_data:
            before = User.objects.get(pk=form.instance.pk)
            give_role(before, self.space.school, role, self.request.user)
        if ('approval_status' in form.changed_data and form.cleaned_data['approval_status'] == 'a'
                and role in ('academic_officer', 'teacher', 'student')):
            assign_role(form.instance, role)
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('school_modules:user_access')
