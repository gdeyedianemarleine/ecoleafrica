"""Annuaire pédagogique de l’établissement actif."""
import re
from collections import defaultdict

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.institute.models import InstituteProfile
from django_school_management.teachers.models import Designation, Teacher
from django_school_management.platform_admin.models import PlatformAuditEvent
from .enseignements import kind_of_class
from .models import CYCLE_CHOICES, ProfesseurPrincipal, TeacherAssignment, TimetableSlot, UserSchoolMembership
from .planning import for_class, school_assignments, school_subjects, selected
from .teaching_rules import current_principals
from .workspace import management_required

User = get_user_model()


def mobile_number(value):
    value = re.sub(r'[ .()-]', '', value)
    if value.startswith('+225'):
        value = value[4:]
    if value and not re.fullmatch('[0-9]{8,11}', value):
        raise forms.ValidationError('Saisissez 8 à 11 chiffres avec l’indicatif +225 facultatif.')
    return value


def teacher_accounts(school):
    """Respecter le rôle de l’école choisie, y compris pour un compte multi-écoles."""
    memberships = UserSchoolMembership.objects.filter(institute=school)
    return User.objects.filter(
        Q(pk__in=memberships.filter(is_active=True, role='teacher').values('user_id'))
        | (Q(institute=school, requested_role='teacher') & ~Q(pk__in=memberships.values('user_id'))),
        is_superuser=False, is_active=True, approval_status='a',
    )


def local_accounts(school):
    # Le matricule appartient au compte global. Ne jamais le changer pour une autre école.
    return teacher_accounts(school).filter(institute=school).exclude(
        pk__in=UserSchoolMembership.objects.exclude(institute=school).values('user_id')
    )


def profile_accounts(school):
    """Comptes pouvant recevoir une fiche ici. Un compte d'une autre école garde son matricule, déjà fixé."""
    return teacher_accounts(school).filter(
        Q(pk__in=local_accounts(school).values('pk')) | Q(employee_or_student_id__gt=''))


def available_accounts(school):
    return local_accounts(school).filter(Q(employee_or_student_id='') | Q(employee_or_student_id=None))


def without_profile(school, accounts):
    matching = school.teachers.exclude(employee_id='').filter(employee_id=OuterRef('employee_or_student_id'))
    return accounts.filter(~Exists(matching))


def platform_users(school, usernames=None):
    """Ne montrer la provenance que si le journal de cette école la confirme."""
    events = PlatformAuditEvent.objects.filter(
        institute=school, action='school_admin.create', result='allowed', metadata__role='teacher',
    )
    if usernames is not None:
        events = events.filter(metadata__username__in=usernames)
    return set(events.order_by().values_list('metadata__username', flat=True))


class TeacherForm(forms.ModelForm):
    employee_id = forms.RegexField(
        r'^[A-Za-z0-9._/-]+$', max_length=50, label='Matricule interne',
        error_messages={'invalid': 'Utilisez des lettres, chiffres, points, tirets ou barres obliques.'},
        help_text='Identifiant permanent, par exemple ENS-024.',
    )
    designation_title = forms.CharField(label='Fonction ou grade', max_length=100, initial='Professeur')
    mobile = forms.CharField(label='Téléphone', required=False, widget=forms.TextInput(attrs={'type': 'tel'}))
    email = forms.EmailField(label='E-mail professionnel', required=False)

    class Meta:
        model = Teacher
        fields = ('employee_id', 'name', 'designation_title', 'mobile', 'email')
        labels = {'name': 'Nom et prénoms'}

    def __init__(self, school, *args, account=None, **kwargs):
        self.school = school
        self.account = account
        super().__init__(*args, **kwargs)
        if account:
            self.initial.update(name=account.get_full_name(), email=account.email,
                                employee_id=account.employee_or_student_id or f'PROF-{account.pk}')
            if account.employee_or_student_id:
                self.fields['employee_id'].disabled = True
                self.fields['employee_id'].help_text = 'Matricule du compte existant.'
        if self.instance.pk:
            self.fields['employee_id'] = forms.CharField(label='Matricule interne', disabled=True)
            self.fields['employee_id'].help_text = 'Le matricule préserve les liens avec le compte et les cours.'
            self.initial['designation_title'] = self.instance.designation.title

    def clean_employee_id(self):
        if self.instance.pk:
            return self.instance.employee_id
        value = self.cleaned_data['employee_id'].upper()
        if self.account and self.account.employee_or_student_id:
            value = self.account.employee_or_student_id
        if self.school.teachers.filter(employee_id__iexact=value).exists():
            raise forms.ValidationError('Ce matricule existe déjà dans cet établissement.')
        if self.account:
            if User.objects.exclude(pk=self.account.pk).filter(employee_or_student_id__iexact=value).exists():
                raise forms.ValidationError('Ce matricule est déjà utilisé par un autre compte.')
            return value
        # Ne pas attribuer implicitement des droits pédagogiques à un compte existant.
        if User.objects.filter(Q(institute=self.school) | Q(school_memberships__institute=self.school),
                               employee_or_student_id__iexact=value).exists():
            raise forms.ValidationError('Ce matricule est déjà associé à un compte. Choisissez un autre matricule.')
        return value

    def clean_mobile(self):
        return mobile_number(self.cleaned_data['mobile'])

    def clean_email(self):
        value = self.cleaned_data['email'].lower()
        if value and self.school.teachers.exclude(pk=self.instance.pk).filter(email__iexact=value).exists():
            raise forms.ValidationError('Cette adresse est déjà utilisée par un enseignant de cette école.')
        return value

    def register(self, actor):
        teacher = self.save(commit=False)
        title = ' '.join(self.cleaned_data['designation_title'].split())
        teacher.designation = (Designation.objects.filter(title__iexact=title).first()
                               or Designation.objects.create(title=title))
        if teacher.pk:
            # joining_date est auto_now dans le modèle historique.
            teacher.save(update_fields=['name', 'designation', 'mobile', 'email', 'modified'])
        else:
            teacher.institute = self.school
            teacher.created_by = actor
            teacher.save()
        return teacher


def services(space, page):
    teachers = {obj.pk: obj for obj in page}
    groups = defaultdict(set)
    departments = space.populated_departments()
    ids = set(departments.values_list('pk', flat=True))
    for item in school_assignments(space.school).filter(teacher_id__in=teachers):
        department = item.department or (item.batch.department if item.batch_id else None)
        if department and department.pk not in ids:
            continue
        if item.batch_id and item.batch.year_id != getattr(space.session, 'pk', None):
            continue
        groups[item.teacher_id].add((item.subject.name, department.name if department else 'Classe à préciser'))
    slots = TimetableSlot.objects.filter(
        teacher_id__in=teachers, department__in=departments, subject__in=school_subjects(space.school),
    )
    minutes = defaultdict(int)
    for pk, start, end in slots.values_list('teacher_id', 'start_time', 'end_time'):
        minutes[pk] += max(0, 60 * (end.hour - start.hour) + end.minute - start.minute)
    principals = defaultdict(list)
    for pp in current_principals(space.school).filter(teacher_id__in=teachers, department__in=departments).select_related('department'):
        principals[pp.teacher_id].append(pp.class_label)
    linked = list(teacher_accounts(space.school).filter(
        employee_or_student_id__in=[obj.employee_id for obj in teachers.values()]
    ).values_list('employee_or_student_id', 'username'))
    platform = platform_users(space.school, [name for _, name in linked])
    ids = {code for code, _ in linked}
    platform_ids = {code for code, name in linked if name in platform}
    for key, teacher in teachers.items():
        teacher.groups = sorted(groups[key])
        teacher.principals = principals[key]
        teacher.has_account = teacher.employee_id in ids
        teacher.platform_account = teacher.employee_id in platform_ids
        hours, remainder = divmod(minutes[key], 60)
        teacher.weekly = f'{hours} h {remainder:02d}' if remainder else f'{hours} h'


@never_cache
@management_required
@require_http_methods(['GET', 'POST'])
def enseignants(request):
    space = request.space
    if not space.school or 'profs' in space.denied:
        raise PermissionDenied
    can_link = space.can_edit and 'droits' not in space.denied
    school = space.school
    directory = space.teachers.select_related('designation').order_by('name', 'pk')
    post = request.method == 'POST'
    form = None
    if post:
        action = request.POST.get('action')
        if request.POST.get('ecole') != str(school.pk) or not {
            'create_teacher': space.can_create, 'edit_teacher': space.can_edit, 'link_teacher': can_link,
            'create_profile': space.can_create and can_link,
        }.get(action):
            raise PermissionDenied
        with transaction.atomic():
            InstituteProfile.objects.select_for_update().get(pk=school.pk)
            teacher = None
            account = None
            if action == 'create_profile':
                account = selected(without_profile(school, profile_accounts(school)).select_for_update(),
                                   request.POST.get('account'))
            elif action != 'create_teacher':
                teacher = selected(directory.select_for_update(), request.POST.get('teacher'))
            if action == 'link_teacher':
                account = selected(available_accounts(school).select_for_update(), request.POST.get('account'))
                if (not teacher.employee_id or directory.exclude(pk=teacher.pk).filter(
                        employee_id__iexact=teacher.employee_id).exists()
                        or User.objects.filter(employee_or_student_id__iexact=teacher.employee_id).exists()):
                    messages.error(request, 'Rattachement impossible. Vérifiez les doublons de matricule.')
                else:
                    account.employee_or_student_id = teacher.employee_id
                    account.save(update_fields=['employee_or_student_id'])
                    messages.success(request, f'Compte de {teacher.name} rattaché.')
                return redirect('school_modules:enseignants')
            form = TeacherForm(school, request.POST, instance=teacher, account=account)
            if form.is_valid():
                teacher = form.register(request.user)
                if account and not account.employee_or_student_id:
                    account.employee_or_student_id = teacher.employee_id
                    account.save(update_fields=['employee_or_student_id'])
                messages.success(request, f'Fiche de {teacher.name} enregistrée.')
                return redirect('school_modules:enseignants')
    elif 'compte' in request.GET:
        if not (space.can_create and can_link):
            raise PermissionDenied
        account = selected(without_profile(school, profile_accounts(school)), request.GET.get('compte'))
        form = TeacherForm(school, account=account)
    elif 'modifier' in request.GET:
        if not space.can_edit:
            raise PermissionDenied
        form = TeacherForm(school, instance=selected(directory, request.GET.get('modifier')))
    elif space.can_create:
        form = TeacherForm(school)

    query = request.GET.get('q', '').strip()[:150]
    accounts = teacher_accounts(school)
    platform_only = request.GET.get('origine') == 'plateforme'
    if platform_only:
        accounts = accounts.filter(username__in=platform_users(school))
        directory = directory.filter(employee_id__in=accounts.exclude(employee_or_student_id='').values('employee_or_student_id'))
    if query:
        accounts = accounts.filter(Q(first_name__icontains=query) | Q(last_name__icontains=query)
                                   | Q(username__icontains=query) | Q(employee_or_student_id__icontains=query)
                                   | Q(email__icontains=query))
        codes = accounts.exclude(employee_or_student_id='').values('employee_or_student_id')
        directory = directory.filter(Q(employee_id__in=codes) | Q(name__icontains=query)
                                     | Q(employee_id__icontains=query) | Q(email__icontains=query)
                                     | Q(designation__title__icontains=query))
    departments = space.populated_departments()
    subjects = school_subjects(school)
    department = selected(departments, request.GET['classe']) if request.GET.get('classe') else None
    subject = selected(subjects, request.GET['matiere']) if request.GET.get('matiere') else None
    if department or subject:
        links = school_assignments(school)
        if department:
            links = for_class(links, department)
        if subject:
            links = links.filter(subject=subject)
        directory = directory.filter(pk__in=links.values('teacher_id'))
        accounts = accounts.none()
    page = Paginator(directory, 20).get_page(request.GET.get('page'))
    services(space, page)
    pending = Paginator(without_profile(school, accounts).order_by('last_name', 'username'), 12).get_page(
        request.GET.get('comptes')
    )
    pending_ids = [a.pk for a in pending]
    local = set(profile_accounts(school).filter(pk__in=pending_ids).values_list('pk', flat=True))
    platform = platform_users(school, [a.username for a in pending])
    for account in pending:
        account.can_complete = account.pk in local and can_link and space.can_create
        account.platform_account = account.username in platform
    return render(request, 'school_modules/enseignants.html', {
        'departments': departments, 'subjects': subjects, 'department': department, 'subject': subject,
        'space': space, 'form': form, 'page': page, 'q': query, 'can_link': can_link,
        'pending': pending, 'platform_only': platform_only, 'total': page.paginator.count + pending.paginator.count,
        'accounts': available_accounts(school).order_by('last_name', 'username') if can_link else None,
    })


class TeacherAccountForm(forms.Form):
    nom = forms.CharField(label='Nom', max_length=100)
    prenoms = forms.CharField(label='Prénoms', max_length=100)
    idcivilite = forms.ChoiceField(label='Civilité', required=False, choices=[
        ('', 'Non précisée'), ('M.', 'Monsieur'), ('Mme', 'Madame'), ('Mlle', 'Mademoiselle')])
    idsexe = forms.ChoiceField(label='Sexe', required=False, choices=[('', 'Non précisé'), *User.SEXE_CHOICES])
    date_naiss = forms.DateField(label='Date de naissance', required=False,
                                 widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    lieunaiss = forms.CharField(label='Lieu de naissance', max_length=50, required=False)
    telephone = forms.CharField(label='Téléphone', required=False)
    email = forms.EmailField(label='Adresse e-mail', required=False)
    matricule = forms.RegexField(r'^[A-Za-z0-9._/-]+$', label='Matricule interne', max_length=50,
                                 required=False, help_text='Généré automatiquement si vide.')
    idfonction = forms.CharField(label='Fonction ou grade', max_length=100, initial='Professeur', required=False)
    idmatiere = forms.ModelChoiceField(label='Matière', queryset=None, required=False)
    department = forms.ModelChoiceField(label='Classe', queryset=None, required=False,
                                        help_text='Sans classe, la matière reste une spécialité. Au primaire, '
                                                  'laissez la matière vide : l’enseignant devient le maître de la classe.')
    libelletypeenseignant = forms.ChoiceField(label='Cycle', required=False, choices=CYCLE_CHOICES,
                                              initial='SECONDAIRE GENERAL')
    login = UsernameField(label='Identifiant de connexion', max_length=150, validators=[UnicodeUsernameValidator()])
    mp = forms.CharField(label='Mot de passe', strip=False, min_length=8,
                         widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))
    mp2 = forms.CharField(label='Confirmer le mot de passe', strip=False,
                          widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))

    def __init__(self, space, *args):
        super().__init__(*args)
        self.space = space
        self.fields['idmatiere'].queryset = school_subjects(space.school)
        self.fields['department'].queryset = space.populated_departments()

    def clean_telephone(self):
        return mobile_number(self.cleaned_data['telephone'])

    def clean_date_naiss(self):
        day = self.cleaned_data['date_naiss']
        if day and day >= timezone.localdate():
            raise forms.ValidationError('La naissance doit être antérieure à aujourd’hui.')
        return day

    def clean_login(self):
        login = self.cleaned_data['login']
        if User.objects.filter(username__iexact=login).exists():
            raise forms.ValidationError('Identifiant indisponible.')
        return login

    def clean_email(self):
        email = self.cleaned_data['email'].lower()
        if email and (self.space.teachers.filter(email__iexact=email).exists()
                      or User.objects.filter(email__iexact=email).exists()):
            raise forms.ValidationError('Cette adresse est déjà utilisée.')
        return email

    def clean(self):
        data = super().clean()
        room = data.get('department')
        # Au préscolaire et au primaire, le maître tient toute la classe : aucune matière à choisir.
        self.master = bool(room and not data.get('idmatiere')
                           and kind_of_class(room.name) in ('prescolaire', 'primaire'))
        if self.master and current_principals(self.space.school).filter(department=room).exists():
            self.add_error('department', 'Cette classe a déjà un maître. Retirez d’abord sa désignation.')
        elif room and not data.get('idmatiere') and not self.master:
            self.add_error('idmatiere', 'Choisissez une matière pour affecter une classe.')
        if len(data.get('nom', '') + ' ' + data.get('prenoms', '')) > 150:
            self.add_error('prenoms', 'Le nom complet dépasse 150 caractères.')
        if data.get('mp') != data.get('mp2'):
            self.add_error('mp2', 'Les mots de passe sont différents.')
        if data.get('mp'):
            try:
                validate_password(data['mp'], User(username=data.get('login', ''), email=data.get('email', '')))
            except ValidationError as exc:
                self.add_error('mp', exc)
        return data

    @transaction.atomic
    def register(self):
        data = self.cleaned_data
        school = InstituteProfile.objects.select_for_update().get(pk=self.space.school.pk)
        subject = data['idmatiere']
        user = User.objects.create_user(
            username=data['login'], password=data['mp'], email=data['email'], institute=school,
            requested_role='teacher', approval_status='a', first_name=data['prenoms'], last_name=data['nom'],
            date_naissance=data['date_naiss'], lieu_naissance=data['lieunaiss'], sexe=data['idsexe'],
            civilite={'M.': 'monsieur', 'Mme': 'madame', 'Mlle': 'mademoiselle'}.get(data['idcivilite'], ''),
            matiere=subject.name[:80] if subject else '',
        )
        code = data['matricule'].upper() or f'PROF-{user.pk}'
        if User.objects.filter(employee_or_student_id__iexact=code).exists():
            raise ValidationError('Matricule indisponible. Choisissez-en un autre.')
        profile = TeacherForm(school, {
            'name': f"{data['nom']} {data['prenoms']}", 'employee_id': code, 'mobile': data['telephone'],
            'email': data['email'], 'designation_title': data['idfonction'] or 'Professeur',
        }, instance=Teacher(date_of_birth=data['date_naiss']))
        if not profile.is_valid():
            raise ValidationError([error for errors in profile.errors.values() for error in errors])
        teacher = profile.register(self.space.user)
        user.employee_or_student_id = code
        user.save(update_fields=['employee_or_student_id'])
        if subject:
            TeacherAssignment.objects.create(teacher=teacher, subject=subject, department=data['department'],
                                              cycle=data['libelletypeenseignant'] or 'SECONDAIRE GENERAL')
        elif self.master:
            ProfesseurPrincipal.objects.create(department=data['department'], teacher=teacher,
                                               assigned_by=self.space.user, ac_session=self.space.session)
        return teacher


@never_cache
@management_required
@require_http_methods(['GET', 'POST'])
def create_teacher_account_view(request):
    space = request.space
    post = request.method == 'POST'
    if not space.school or {'profs', 'droits'} & space.denied or not space.can_create:
        raise PermissionDenied
    if post and request.POST.get('ecole') != str(space.school.pk):
        raise PermissionDenied
    form = TeacherAccountForm(space, request.POST if post else None)
    if form.is_valid():
        try:
            teacher = form.register()
        except ValidationError as exc:
            form.add_error(None, ' '.join(exc.messages))
        except IntegrityError:
            form.add_error(None, 'Compte ou affectation en conflit. Vérifiez les informations saisies.')
        else:
            messages.success(request, f'Compte de {teacher.name} créé. Matricule {teacher.employee_id}.')
            return redirect(reverse('school_modules:profs_hub') + f'?teacher={teacher.pk}')
    return render(request, 'school_modules/create_teacher_account.html', {'form': form, 'space': space})
