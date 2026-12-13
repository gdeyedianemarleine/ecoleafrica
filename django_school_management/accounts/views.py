from rolepermissions.roles import assign_role
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test, login_required
from django.contrib.auth.mixins import UserPassesTestMixin
from django.core.exceptions import ValidationError
from django.views.generic import ListView
from django.views.generic.edit import UpdateView
from django.urls import reverse

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher
from .constants import ProfileApprovalStatusEnum, AccountURLConstants
from .forms import (
    ProfileCompleteForm,
    ApprovalProfileUpdateForm,
    StaffAccountCreationForm,
    UserChangeFormDashboard, UserCreateFormDashboard
)
from django_school_management.mixins.no_permission import LoginRequiredNoPermissionMixin
from .models import CustomGroup, User
from .services.common import map_profile_approval_status_message
from .services.user_creation import create_staff_account
from permission_handlers.administrative import (
    user_is_admin_or_su,
    user_is_admin_su_or_ac_officer,
)
from permission_handlers.basic import user_is_verified, can_access_dashboard
from .validators import validate_profile_image


@login_required(login_url='account_login')
def profile_complete(request):
    user = request.user

    if can_access_dashboard(user):
        return redirect('index_view')
    if user.approval_status == 'a':
        return redirect(user.get_author_url())

    if request.method == 'POST':
        form = ProfileCompleteForm(request.POST, instance=user)
        if form.is_valid():
            form.instance.approval_status = 'p'
            form.save()
            user.approval_status = 'p'
            user.save()
            messages.success(
                request,
                'Your request has been sent and will be reviewed by your institute.'
            )
            return redirect(AccountURLConstants.profile_complete)
    else:
        form = ProfileCompleteForm(instance=user)

    messages.add_message(
        request,
        messages.INFO,
        map_profile_approval_status_message(user.approval_status)
    )

    return render(request, 'account/profile_complete.html', {
        'verification_form': form,
        'approval_status': user.approval_status,
    })


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(
    can_access_dashboard,
    login_url=AccountURLConstants.profile_complete
)
def dashboard(request):
    # Séparation stricte : le Super-Admin SaaS n'est rattaché à aucune école
    # et est redirigé vers sa console dédiée (/platform/).
    if request.user.is_superuser and not request.session.get('selected_school_id'):
        if getattr(request.user, 'institute_id', None) is not None:
            request.user.institute = None
            request.user.save(update_fields=['institute'])
        return redirect('platform_admin:console')

    institute = getattr(request.user, 'institute', None)
    if not institute and not request.user.is_superuser:
        active = InstituteProfile.objects.filter(active=True).first()
        if active:
            request.user.institute = active
            request.user.save(update_fields=['institute'])
            institute = active

    is_admin = request.user.is_superuser or request.user.requested_role == 'admin'

    if request.GET.get('skip_onboarding'):
        request.session['skip_onboarding'] = True

    skipped = request.session.get('skip_onboarding', False)

    if is_admin and not skipped:
        if not institute:
            return redirect('institute:onboarding_step1')
        if not institute.onboarding_completed:
            next_step = institute.onboarding_step
            if next_step == 2:
                return redirect('institute:onboarding_step2')
            elif next_step == 3:
                return redirect('institute:onboarding_step3')

    if institute:
        total_students = Student.objects.filter(
            admission_student__choosen_department__institute=institute
        ).count()
        total_teachers = Teacher.objects.filter(institute=institute).count()
        total_departments = Department.objects.filter(institute=institute).count()
    else:
        total_students = Student.objects.count()
        total_teachers = Teacher.objects.count()
        total_departments = Department.objects.count()
    context = {
        'total_students': total_students,
        'total_teachers': total_teachers,
        'total_departments': total_departments,
    }
    return render(request, 'dashboard.html', context)


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(user_is_admin_or_su, login_url=AccountURLConstants.permission_error)
def user_approval(request, pk, approved):
    """ Approve or decline approval request based on parameter `approved`.
    approved=0 means decline, 1 means approve.
    """
    user = User.objects.get(pk=pk)
    requested_role = user.requested_role

    if approved:
        assign_role(user, requested_role)
        if requested_role == 'admin':
            user.is_staff = True
        user.approval_status = 'a'
        if request.user.institute and not user.institute:
            user.institute = request.user.institute
        user.save()
        messages.add_message(
            request,
            messages.SUCCESS,
            f'{user}\'s account has been approved.'
        )
    else:
        messages.add_message(
            request,
            messages.SUCCESS,
            f'{user}\'s request for {requested_role} has been declined.'
        )
    return redirect(AccountURLConstants.user_requests)


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(user_is_admin_or_su, login_url=AccountURLConstants.permission_error)
def user_approval_with_modification(request, pk):
    user = User.objects.get(pk=pk)
    form = ApprovalProfileUpdateForm()
    if request.method == 'POST':
        requested_role = request.POST.get('requested_role')
        assign_role(user, requested_role)
        if requested_role == 'admin':
            user.is_staff = True
        user.approval_status = 'a'
        if request.user.institute and not user.institute:
            user.institute = request.user.institute
        user.save()
        messages.add_message(
            request,
            messages.SUCCESS,
            f'{user}\'s account has been approved.'
        )
        return redirect(AccountURLConstants.user_requests)
    ctx = {
        'form': form,
    }
    return render(request, 'account/modify_approval.html', ctx)


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(user_is_admin_or_su, login_url=AccountURLConstants.permission_error)
def add_user_view(request):
    context = dict()
    if request.method == 'POST':
        user_form = UserCreateFormDashboard(request.POST)
        if user_form.is_valid():
            user_form.save()
            return redirect(AccountURLConstants.all_accounts)
        else:
            context['user_form'] = user_form
            return render(request, 'academics/add_user.html', context)
    else:
        user_form = UserCreateFormDashboard()
        context['user_form'] = user_form
        return render(request, 'academics/add_user.html', context)


@login_required(login_url=AccountURLConstants.permission_error)
@user_passes_test(user_is_admin_su_or_ac_officer, login_url=AccountURLConstants.permission_error)
def create_staff_account_view(request):
    if request.method == 'POST':
        form = StaffAccountCreationForm(request.POST)
        if form.is_valid():
            try:
                utilisateur = create_staff_account(
                    actor=request.user,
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
        form = StaffAccountCreationForm()
    return render(
        request,
        'account/create_staff_account.html',
        {'form': form},
    )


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
        form = StaffAccountCreationForm(request.POST)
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
        form = StaffAccountCreationForm()
    return render(
        request,
        'account/school_register.html',
        {'form': form, 'selected_school': selected_school},
    )


class AccountListView(LoginRequiredNoPermissionMixin, UserPassesTestMixin, ListView):
    model = User
    queryset = User.objects.exclude(is_superuser=True)
    template_name = 'account/dashboard/accounts_list.html'
    context_object_name = 'accounts'

    def test_func(self):
        user =  self.request.user
        return user_is_verified(user)


class GroupListView(LoginRequiredNoPermissionMixin, UserPassesTestMixin, ListView):
    model = CustomGroup
    template_name = 'academics/group_list.html'
    context_object_name = 'groups'

    def test_func(self):
        user =  self.request.user
        return user_is_verified(user)


class UserRequestsListView(UserPassesTestMixin, ListView):
    queryset = User.objects.exclude(approval_status=ProfileApprovalStatusEnum.approved.value)
    template_name = 'account/user_requests.html'
    context_object_name = 'users'

    def test_func(self):
        user =  self.request.user
        return user_is_admin_or_su(user)

user_requests_list = UserRequestsListView.as_view()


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


class UserUpdateView(UpdateView):
    form_class = UserChangeFormDashboard
    queryset = User.objects.all()
    template_name = 'account/dashboard/update_user.html'

    def get_success_url(self):
        return reverse(
            'articles:author_profile',
            args=[self.object.username,])