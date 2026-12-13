"""Accès à une inscription déjà vérifiée, sans créer de rattachement."""
from hashlib import sha256
from types import SimpleNamespace

from django import forms
from django.contrib.auth import login
from django.contrib.auth.hashers import make_password
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from django_school_management.accounts import views_school_auth as auth
from .family_talk import active_links
from .models import SchoolPolicy


class ParentLogin(forms.Form):
    code = forms.CharField(label='Code établissement', max_length=32)
    matricule = forms.CharField(label='Matricule de l’enfant', max_length=20,
                                widget=forms.TextInput(attrs={'autocomplete': 'username'}))
    password = forms.CharField(label='Mot de passe du parent', max_length=256, strip=False,
                               widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}))


def match_parent(code, matricule, password):
    school, access, _, status = auth.resolve_school_by_code(code)
    if status == 'not_found':
        policies = list(SchoolPolicy.objects.filter(official_code__iexact=code).select_related(
            'institute', 'institute__access_code_entry')[:2])
        if len(policies) == 1:
            school = policies[0].institute
            access = getattr(school, 'access_code_entry', None)
            if school.active and (not access or access.is_usable):
                status = 'ok'
    links = []
    if status == 'ok':
        links = list(active_links(SimpleNamespace(school=school)).filter(
            student__registration_number__iexact=matricule, parent__is_staff=False
        ).select_related('parent'))
    if not links:
        make_password(password)
    matches = [link for link in links if link.parent.check_password(password)]
    if len(matches) == 1:
        return matches[0], school, access


@sensitive_post_parameters('password', 'matricule')
@never_cache
@require_http_methods(['GET', 'POST'])
def parent_login(request):
    if request.user.is_authenticated:
        return redirect("parents:home")
    form = ParentLogin(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        data = form.cleaned_data
        code = auth.normalize_school_code(data['code'])
        key = sha256(data['matricule'].casefold().encode()).hexdigest()
        if not all(auth.check_rate_limit(scope, identifier, auth.LOGIN_MAX_ATTEMPTS,
                                         auth.LOGIN_WINDOW_SECONDS)[0]
                   for scope, identifier in [('login', auth.get_client_ip(request)), ('family', key)]):
            form.add_error(None, 'Trop de tentatives. Veuillez réessayer plus tard.')
        else:
            result = match_parent(code, data['matricule'], data['password'])
            if result:
                link, school, access = result
                login(request, link.parent, backend='django.contrib.auth.backends.ModelBackend')
                request.session["family_session"] = True
                auth.set_selected_school_in_session(request, school, access)
                auth.reset_rate_limit('family', key)
                return redirect(reverse('parents:home') + f'?enfant={link.student_id}')
            form.add_error(None, 'Connexion impossible. Vérifiez vos identifiants et votre rattachement auprès de l’école.')
    return render(request, 'school_modules/family/login.html', {'form': form})


def parent_schools(user):
    from django_school_management.institute.models import InstituteProfile
    from .models import FamilyLink
    linked = FamilyLink.objects.filter(parent=user, active=True).values('institute_id')
    schools = InstituteProfile.objects.filter(pk__in=linked, active=True).select_related('access_code_entry')
    result = []
    for school in schools.order_by('name'):
        access = getattr(school, 'access_code_entry', None)
        if access and not access.is_usable:
            continue
        if active_links(SimpleNamespace(school=school)).filter(parent=user).exists():
            result.append(school)
    return result


@require_http_methods(['POST'])
def parent_switch(request):
    from django.core.exceptions import PermissionDenied
    if not request.user.is_authenticated:
        raise PermissionDenied
    school = next((s for s in parent_schools(request.user) if str(s.pk) == request.POST.get('institute_id')), None)
    if school is None:
        raise PermissionDenied
    request.session.cycle_key()
    auth.set_selected_school_in_session(request, school, getattr(school, 'access_code_entry', None))
    return redirect('parents:home')


@require_http_methods(['POST'])
def parent_logout(request):
    from django.contrib.auth import logout
    logout(request)
    return redirect('parents:login')
