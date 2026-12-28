"""Espace famille et habilitation explicite par élève et par établissement."""
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .family_login import parent_schools
from .family_alerts import mobile, ready, visible
from .family_finance import finance_context, receipt_response
from .paiement_en_ligne_views import parent_context
from .family_study import study_context
from .family_talk import active_links, conversation, talk_action, talk_context
from .models import FamilyLink, SchoolInvitation, UserSchoolMembership
from .workspace import workspace

TABS = (
    ('accueil', 'Accueil', 'home', ''),
    ('paiements', 'Paiements', 'wallet', 'comptabilite'),
    ('notes', 'Notes', 'chart-line', 'notes'),
    ('devoirs', 'Devoirs', 'book-open', 'notes'),
    ('absences', 'Assiduité', 'calendar-check', 'notes'),
    ('sanctions', 'Sanctions', 'balance-scale', 'notes'),
    ('planning', 'Emploi du temps', 'clock', 'emploi_du_temps'),
    ('informations', 'Informations', 'bullhorn', 'communication'),
    ('messages', 'Messages', 'comments', 'communication'),
    ('reunions', 'Réunions', 'calendar-alt', 'communication'),
)


def parent_links(space):
    if not space.school or space.role != 'parent' or space.user.is_superuser:
        raise PermissionDenied
    return active_links(space).filter(parent=space.user).select_related(
        'student__admission_student__choosen_department', 'student__ac_session', 'student__extended_profile',
    ).order_by('-student__ac_session__year', 'student__admission_student__name', 'pk')


@login_required(login_url='parents:login')
@never_cache
@require_http_methods(['GET', 'POST'])
def portal(request):
    space = workspace(request)
    links = list(parent_links(space))
    selected = request.GET.get('enfant')
    if selected is None and request.method == 'GET':
        link = links[0] if links else None
    else:
        link = next((item for item in links if str(item.student_id) == selected), None)
        if not link:
            raise Http404
    tabs = [(slug, name, icon) for slug, name, icon, module in TABS
            if module not in space.denied and slug not in space.denied]
    available = [slug for slug, *_ in tabs]
    tab = request.GET.get('onglet', 'accueil')
    if tab not in available:
        raise PermissionDenied
    if request.method == 'POST':
        if tab not in ('messages', 'reunions'):
            raise PermissionDenied
        if space.permissions:
            if request.POST.get('action') == 'send_message':
                if not space.permissions.can_create:
                    raise PermissionDenied
            elif not space.permissions.can_edit:
                raise PermissionDenied
        talk_action(request, space, link, tab)
        return redirect(reverse('parents:home') + '?' + urlencode(
            {'enfant': link.student_id, 'onglet': tab}))
    student = link.student if link else None
    context = dict(space=space, link=link, student=student, children=[item.student for item in links],
                   tabs=tabs, available=available, tab=tab, authorized_schools=parent_schools(request.user),
                   fragment='school_modules/family/'+('finance' if tab == 'paiements' else tab)+'.html')
    if student:
        if tab == 'accueil':
            context['alerts'] = visible(link, available)[:4]
        if tab == 'sanctions':
            from .models import StudentSanction
            context['sanctions'] = StudentSanction.objects.filter(institute=space.school, student=student)
        if 'paiements' in available and tab in ('accueil', 'paiements'):
            context.update(finance_context(space, student))
            context.update(parent_context(space, student))
        if tab in ('accueil', 'notes', 'devoirs', 'absences', 'planning'):
            context.update(study_context(space, student, request.GET))
        if 'communication' not in space.denied and tab in ('accueil', 'messages', 'reunions', 'informations'):
            context.update(talk_context(space, link))
        elif 'messages' in available:
            context['unread_count'] = conversation(link).exclude(author=space.user).filter(read_at__isnull=True).count()
    return render(request, 'school_modules/family/portal.html', context)


@login_required(login_url='parents:login')
@never_cache
@require_GET
@transaction.atomic
def receipt(request, student_id, document_id):
    space = workspace(request)
    link = get_object_or_404(parent_links(space), student_id=student_id)
    if {'comptabilite', 'paiements'} & space.denied or (
            space.permissions and not (space.permissions.can_print and space.permissions.can_export)):
        raise PermissionDenied
    return receipt_response(request, space, link.student, document_id)


def school_parents(school):
    members = UserSchoolMembership.objects.filter(institute=school)
    return get_user_model().objects.filter(approval_status='a', is_superuser=False, is_active=True).filter(
        Q(pk__in=members.filter(is_active=True, role='parent').values('user_id')) |
        (Q(institute=school, requested_role='parent') & ~Q(pk__in=members.values('user_id')))
    ).order_by('last_name', 'first_name', 'username')


class AttachForm(forms.Form):
    student = forms.ModelChoiceField(queryset=None, label='Élève', empty_label='Sélectionner un élève')
    parent = forms.ModelChoiceField(queryset=None, label='Compte parent existant', required=False,
                                    empty_label='Choisir un compte parent')
    email = forms.EmailField(required=False, label='Ou adresse e-mail à inviter', max_length=254)
    verified = forms.BooleanField(label='J’ai vérifié l’identité du responsable et son lien avec cet élève.')

    def __init__(self, space, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = space.students.select_related('ac_session').order_by('admission_student__name')
        self.fields['student'].label_from_instance = lambda s: (
            f'{s.admission_student.name} · {s.registration_number or s.temporary_id} · '
            f'{s.admission_student.choosen_department.name} · {s.ac_session}')
        self.fields['parent'].queryset = school_parents(space.school)
        self.fields['parent'].label_from_instance = lambda p: f'{p.get_full_name() or p.username} · {p.email}'

    def clean(self):
        data = super().clean()
        if bool(data.get('parent')) == bool(data.get('email')):
            raise forms.ValidationError('Choisissez un compte existant ou renseignez une adresse à inviter.')
        return data


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def manage(request):
    space = workspace(request)
    if not space.school or not space.management or {'droits', 'inscription'} & space.denied:
        raise PermissionDenied
    links = FamilyLink.objects.filter(institute=space.school, student__in=space.students)
    pending = SchoolInvitation.objects.filter(institute=space.school, role='parent', student__in=space.students,
                                              accepted_at=None, expires_at__gt=timezone.now())
    form = AttachForm(space, request.POST if request.method == 'POST' else None)
    if request.method == 'POST':
        action = request.POST.get('action')
        perms = space.permissions
        if action == 'sms':
            if 'sms' in space.denied or (perms and not perms.can_edit):
                raise PermissionDenied
            key = request.POST.get('id', '')
            if not key.isdecimal() or len(key) > 18:
                raise Http404
            item = get_object_or_404(links.select_for_update(), active=True, pk=key)
            phone = mobile(request.POST.get('phone', ''))
            if request.POST.get('stop') or (phone and request.POST.get('consent') == 'on'):
                item.alerts.filter(status='contact').delete()
                item.alerts.filter(status='pending').update(status='cancelled')
                if not request.POST.get('stop'):
                    item.alerts.create(status='contact', phone=phone, confirmed_by=request.user)
                messages.success(request, 'Préférences SMS enregistrées.')
            else:
                messages.error(request, 'Vérifiez le numéro mobile et confirmez l’accord du parent.')
            return redirect('school_modules:family_links')
        if action in ('revoke', 'cancel'):
            if perms and not perms.can_delete:
                raise PermissionDenied
            key = request.POST.get('id', '')
            if not key.isdecimal() or len(key) > 18:
                raise Http404
            if action == 'revoke':
                item = get_object_or_404(links.select_for_update(), active=True, pk=key)
                item.alerts.filter(status='contact').delete()
                item.alerts.filter(status='pending').update(status='cancelled')
                item.active, item.updated_by = False, request.user
                item.save(update_fields=['active', 'updated_by', 'modified'])
                messages.success(request, 'Accès à cet élève retiré.')
            else:
                get_object_or_404(pending.select_for_update(), pk=key).delete()
                messages.success(request, 'Invitation annulée.')
            return redirect('school_modules:family_links')
        if action != 'attach' or (perms and not perms.can_create):
            raise PermissionDenied
        if form.is_valid():
            student, parent = form.cleaned_data['student'], form.cleaned_data['parent']
            if parent:
                FamilyLink.objects.update_or_create(institute=space.school, parent=parent, student=student,
                                                    defaults={'active': True, 'updated_by': request.user})
                messages.success(request, 'Le parent peut désormais consulter ce dossier.')
                return redirect('school_modules:family_links')
            email = form.cleaned_data['email'].lower()
            if school_parents(space.school).filter(email__iexact=email).exists():
                form.add_error('email', 'Ce parent figure déjà dans la liste des comptes.')
            elif (get_user_model().objects.filter(institute=space.school, email__iexact=email).exists()
                  or UserSchoolMembership.objects.filter(institute=space.school, user__email__iexact=email).exists()):
                form.add_error('email', 'Cette adresse est déjà associée à un autre profil dans cet établissement.')
            elif space.school.invitations.filter(email__iexact=email, accepted_at=None,
                                                 expires_at__gt=timezone.now()).exists():
                form.add_error('email', 'Une invitation est déjà en attente pour cette adresse.')
            else:
                SchoolInvitation.objects.create(institute=space.school, role='parent', student=student,
                                                email=email, invited_by=request.user)
                messages.success(request, 'Invitation créée. Transmettez le lien en privé au parent vérifié.')
                return redirect('school_modules:family_links')
    q = request.GET.get('q', '').strip()[:120]
    items = links.filter(active=True).select_related('parent', 'student__admission_student', 'student__ac_session')
    if q:
        items = items.filter(Q(student__admission_student__name__icontains=q) |
                             Q(student__registration_number__icontains=q) | Q(parent__email__icontains=q) |
                             Q(parent__username__icontains=q))
    if 'sms' not in space.denied:
        from django.db.models import OuterRef, Subquery
        from .models import FamilyAlert
        history = FamilyAlert.objects.filter(link_id=OuterRef('pk'))
        items = items.annotate(
            sms_phone=Subquery(history.filter(status='contact').values('phone')[:1]),
            last_sms=Subquery(history.exclude(status__in=['portal', 'contact']).values('status')[:1]))
    page = Paginator(items.order_by('-modified', 'pk'), 30).get_page(request.GET.get('page'))
    invitations = pending.select_related('student__admission_student')
    for invitation in invitations:
        invitation.activation_url = request.build_absolute_uri(reverse('parents:invite', args=[invitation.token]))
    return render(request, 'school_modules/family/links.html',
                  dict(space=space, sms_ready=ready(), form=form, page=page, pending=invitations, q=q))
