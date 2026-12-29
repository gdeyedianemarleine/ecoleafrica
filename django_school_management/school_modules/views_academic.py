import csv
import io
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.password_validation import password_validators_help_texts, validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.utils import timezone
from .deadlines import teacher_periods, term_state
from django.db.models import Count, ProtectedError, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import (
    AcademicSession,
    Batch,
    Department,
    Semester,
    Subject,
)
from django_school_management.accounts.constants import AccountTypesEnum
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import Result
from django_school_management.school_modules.models import UserSchoolMembership
from django_school_management.students.models import AdmissionStudent, Student
from django_school_management.teachers.models import Teacher

from .coefficients import count_levels, weights_for
from .role_policy import DIRECTION as _DIRECTION_ROLES, canonical, module_names
from .classes_ecole import choix_retenu, classes_de, classes_primaires, filtrer, libelle_eleve, lire_classe
from .workspace import workspace, management_required
from .models import (
    CYCLE_CHOICES,
    GRADE_SCALE_CHOICES,
    TRIMESTRE_CALENDAR_INFO,
    TRIMESTRE_CHOICES,
    DeletedGradeLog,
    GradeDeadline,
    apply_default_trimestres,
    ensure_default_trimestres,
    GradeScaleRecord,
    ProfesseurPrincipal,
    SchoolModuleSettings,
    StudentConductAbsence,
    TeacherAssignment,
    AccessRight,
    StaffAccess,
    UserModulePermission,
)

User = get_user_model()


# =====================================================================
# 1. PARAMETRAGE
# =====================================================================

@management_required
def parametrage_hub(request):
    from .models import UserMenuPermission

    institute = request.space.school
    settings_obj = SchoolModuleSettings.for_school(institute)

    # Get permission stats for the tile (scoped to current institute)
    permissions_count = 0
    if institute:
        permissions_count = UserMenuPermission.objects.filter(institute=institute).count()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_mode':
            mode, cycle = request.POST.get('saisie_mode', 'mixte'), request.POST.get('bulletin_cycle', 'all')
            if (mode not in dict(SchoolModuleSettings.SAISIE_MODE_CHOICES)
                    or cycle not in dict(SchoolModuleSettings.CYCLE_BULLETIN_CHOICES)):
                raise PermissionDenied
            settings_obj.saisie_mode, settings_obj.bulletin_cycle = mode, cycle
            settings_obj.updated_by = request.user
            settings_obj.save()
            messages.success(request, 'Paramètres de saisie et de bulletins mis à jour.')
            return redirect('school_modules:parametrage_hub')
        if action == 'update_logo':
            return redirect('school_modules:configuration')

    return render(request, 'school_modules/parametrage_hub.html', {
        'module_settings': settings_obj,
        'institute': institute,
        'users_count': User.objects.filter(institute=institute, is_superuser=False).count(),
        'active_users_count': User.objects.filter(is_active=True, institute=institute, is_superuser=False).count(),
        'deadlines_count': len(GradeDeadline.calendar(institute)),
        'coefficients_count': count_levels(institute),
        'permissions_count': permissions_count,
    })


# Les comptes de direction relèvent du circuit de gestion des responsables.

_AGENT_ROLES = {
    code: label for code, label in User.REQUESTED_ACCOUNT_TYPE_CHOICES if code not in _DIRECTION_ROLES
}
_AGENT_TYPES = {
    code: label for code, label in UserModulePermission.USER_TYPE_CHOICES
    if code not in {'super_admin', 'chef_etab'}
}


class SchoolAgentForm(forms.Form):
    username = UsernameField(max_length=150, validators=User._meta.get_field('username').validators)
    full_name = forms.CharField(required=False, max_length=300)
    email = forms.EmailField(required=False)
    requested_role = forms.ChoiceField(choices=tuple(_AGENT_ROLES.items()))
    user_type = forms.ChoiceField(choices=tuple(_AGENT_TYPES.items()))
    password = forms.CharField(strip=False, min_length=8, widget=forms.PasswordInput)

    def clean_username(self):
        username = self.cleaned_data['username']
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("Cet identifiant est déjà utilisé.")
        return username

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        first_name, _, last_name = data['full_name'].partition(' ')
        self.agent = User(
            username=data['username'],
            first_name=first_name[:150],
            last_name=last_name[:150],
            email=data['email'] or f"{data['username']}@ecole.local",
            requested_role=data['requested_role'],
            approval_status='a',
            is_active=True,
        )
        if User.objects.filter(email__iexact=self.agent.email).exists():
            self.add_error('email', "Cette adresse e-mail est déjà utilisée.")
        try:
            validate_password(data['password'], user=self.agent)
        except ValidationError as error:
            self.add_error('password', error)
        return data


def _agent_role(user, institute):
    return (UserSchoolMembership.objects.filter(user=user, institute=institute, is_active=True)
            .values_list('role', flat=True).first() or user.requested_role)


def give_role(user, institute, role, actor):
    """Changer de rôle : les modules suivent le nouveau rôle. Un compte sans aucun droit reste sans droit."""
    if role == _agent_role(user, institute):
        return
    UserSchoolMembership.objects.filter(user=user, institute=institute).update(role=role)
    user.requested_role = role
    user.save(update_fields=['requested_role'])
    permission = UserModulePermission.objects.filter(user=user).first()
    if permission and permission.allowed_modules:
        permission.allowed_modules = list(module_names(canonical(role), core=True))
        permission.updated_by = actor
        permission.save()


def school_agents(actor, institute):
    """Comptes que la direction peut modifier : ni le sien, ni la direction, ni un compte actif dans une autre école."""
    from .views_rights import members

    # Un rattachement explicite peut accorder plus de droits que le rôle principal.
    protected = UserSchoolMembership.objects.filter(
        Q(institute=institute, role__in=_DIRECTION_ROLES) | Q(institute=institute, is_active=False)
        | (~Q(institute=institute) & Q(is_active=True))
    ).values('user_id')
    return members(institute)[1].filter(institute=institute).exclude(
        Q(pk=actor.pk) | Q(is_staff=True) | Q(requested_role__in=_DIRECTION_ROLES) | Q(pk__in=protected))


@management_required
@transaction.atomic
def user_access_management(request):
    """Gestion des agents et de leurs autorisations dans l'école active."""
    institute = request.space.school
    if 'droits' in request.space.denied:
        raise PermissionDenied
    from .views_rights import ROLE_LABELS, members
    school_roles, users_qs = members(institute)
    agents = school_agents(request.user, institute)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_user':
            if not request.space.can_create:
                raise PermissionDenied
            data = request.POST.copy()
            data.setdefault('requested_role', 'academic_officer')
            defaults = {'teacher': 'enseignant', 'educateur': 'educateur', 'academic_officer': 'censeur',
                        'secretaire': 'secretaire', 'econome': 'econome', 'comptable': 'econome',
                        'caissiere': 'econome', 'directeur_etudes': 'censeur'}
            data.setdefault('user_type', defaults.get(canonical(data['requested_role']), 'utilisateur'))
            form = SchoolAgentForm(data)
            if form.is_valid():
                agent = form.agent
                agent.institute = institute
                agent.set_password(form.cleaned_data['password'])
                agent.save()
                UserModulePermission.objects.create(
                    user=agent,
                    user_type=form.cleaned_data['user_type'],
                    allowed_modules=list(module_names(canonical(agent.requested_role), core=True)),
                    updated_by=request.user,
                )
                messages.success(request, f"Compte « {agent.username} » créé et activé avec succès.")
            else:
                for field in form.errors.values():
                    for error in field:
                        messages.error(request, error)
            return redirect('school_modules:user_access')

        try:
            target_id = int(request.POST.get('user_id', ''))
        except ValueError:
            raise PermissionDenied
        target = get_object_or_404(agents.select_for_update(), pk=target_id)

        if action == 'delete_user':
            if request.space.permissions and not request.space.permissions.can_delete:
                raise PermissionDenied
        elif not request.space.can_edit:
            raise PermissionDenied
        if action == 'toggle_active':
            target.is_active = not target.is_active
            target.save(update_fields=['is_active'])
            state = 'activé' if target.is_active else 'désactivé / révoqué'
            messages.success(request, f"Utilisateur {target.username} {state}.")
        elif action == 'update_role':
            role = request.POST.get('requested_role')
            if role not in _AGENT_ROLES:
                raise PermissionDenied
            give_role(target, institute, role, request.user)
            messages.success(request, f"Rôle de {target.username} mis à jour ({_AGENT_ROLES[role]}). "
                                      "Ses accès sont maintenant ceux de ce rôle.")
        elif action == 'save_privileges':
            user_type = request.POST.get('user_type', 'utilisateur')
            if user_type not in _AGENT_TYPES:
                raise PermissionDenied
            current_role = canonical(_agent_role(target, institute))
            if request.POST.get('school_role', current_role) != current_role:
                raise PermissionDenied
            selected_mods = request.POST.getlist('modules')
            valid_mod_keys = module_names(current_role, core=True)
            clean_mods = [m for m in selected_mods if m in valid_mod_keys]
            archive_years = request.POST.getlist('archive_sessions')
            perm, _ = UserModulePermission.objects.get_or_create(user=target)
            perm.user_type = user_type
            perm.allowed_modules = clean_mods
            perm.can_create = request.POST.get('can_create') == 'on'
            perm.can_edit = request.POST.get('can_edit') == 'on'
            perm.can_delete = request.POST.get('can_delete') == 'on'
            perm.can_print = request.POST.get('can_print') == 'on'
            perm.can_export = request.POST.get('can_export') == 'on'
            if archive_years:
                perm.archive_sessions = archive_years
            perm.updated_by = request.user
            perm.save()
            StaffAccess.objects.filter(user=target, institute=institute).update(follow_role=False)
            if not target.is_active and request.POST.get('activate_user') == 'on':
                target.is_active = True
                target.save(update_fields=['is_active'])
            messages.success(
                request,
                f"Droits & privilèges enregistrés pour {target.username} ({len(clean_mods)} module(s) autorisé(s)).",
            )
        elif action == 'revoke_rights':
            perm, _ = UserModulePermission.objects.get_or_create(user=target)
            perm.allowed_modules = []
            perm.can_create = False
            perm.can_edit = False
            perm.can_delete = False
            perm.can_print = False
            perm.can_export = False
            perm.archive_sessions = []
            perm.updated_by = request.user
            perm.save()
            StaffAccess.objects.filter(user=target, institute=institute).update(follow_role=False)
            AccessRight.objects.filter(user=target, institute=institute, granted=True).delete()
            messages.warning(request, f"Tous les droits d'accès ont été retirés à {target.username}.")
        elif action == 'grant_archive_access':
            year_label = (request.POST.get('archive_year') or '').strip()
            perm, _ = UserModulePermission.objects.get_or_create(user=target)
            if year_label and year_label not in perm.archive_sessions:
                perm.archive_sessions = list(perm.archive_sessions) + [year_label]
                perm.updated_by = request.user
                perm.save()
                messages.success(request, f"Accès aux archives « {year_label} » attribué à {target.username}.")
        elif action == 'delete_user':
            uname = target.username
            try:
                with transaction.atomic():
                    target.delete()
            except ProtectedError:
                messages.error(request, f"Le compte « {uname} » est lié à des documents à conserver, comme un bulletin "
                                        'de paie. Désactivez-le : il ne pourra plus se connecter.')
            else:
                messages.warning(request, f"Compte utilisateur « {uname} » supprimé définitivement.")
        return redirect('school_modules:user_access')

    users = list(users_qs.select_related('module_permission').order_by('-date_joined'))
    for account in users:
        account.school_role = canonical(school_roles.get(account.pk, account.requested_role))
        account.school_role_label = ROLE_LABELS.get(account.school_role, account.school_role)
    agent_ids = set(agents.values_list('pk', flat=True))
    editable_users = [user for user in users if user.pk in agent_ids]
    selected_uid = request.GET.get('edit_user')
    selected_user = next(
        (user for user in editable_users if str(user.pk) == selected_uid),
        editable_users[0] if editable_users else None,
    )
    selected_role = selected_user.school_role if selected_user else ''
    choices = module_names(selected_role, core=True)
    selected_perm = None
    if selected_user:
        selected_perm = getattr(selected_user, 'module_permission', None) or UserModulePermission(
            user=selected_user, allowed_modules=list(choices), can_delete=True
        )

    return render(request, 'school_modules/user_access.html', {
        'users': users,
        'editable_users': editable_users,
        'agent_ids': agent_ids,
        'role_choices': [(key, ROLE_LABELS[key]) for key in _AGENT_ROLES
                         if canonical(key) == key and (
                             key not in ('subscriber', 'editor') or any(u.school_role == key for u in users))],
        'filter_roles': [(key, label) for key, label in ROLE_LABELS.items() if canonical(key) == key],
        'user_type_choices': tuple(_AGENT_TYPES.items()),
        'password_hints': password_validators_help_texts(),
        'module_choices': tuple(choices.items()),
        'selected_role_label': ROLE_LABELS.get(selected_role, ''),
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'selected_user': selected_user,
        'selected_perm': selected_perm,
        'institute': institute,
    })


def user_privileges_matrix_view(request):
    from .views_rights import permission_matrix_view
    return permission_matrix_view(request, readonly=True)


def _calendar_editable(space):
    # L'école modifie sa propre fiche, jamais le calendrier commun.
    return space.leads('trimestres') and space.allows('trimestres', 'edit')


def _shared_calendar_editable(space):
    # Le calendrier commun sert de repli à toutes les écoles.
    return (space.leads('trimestres') and space.allows('trimestres', 'edit')
            and not InstituteProfile.objects.exclude(pk=space.school.pk).exists())


class TermSplitForm(forms.Form):
    rentree = forms.DateField(label="Début de l'année")
    arret_1 = forms.DateField(label='Arrêt des notes du 1er trimestre')
    arret_2 = forms.DateField(label='Arrêt des notes du 2e trimestre')
    arret_3 = forms.DateField(label='Arrêt des notes du 3e trimestre')
    delai = forms.IntegerField(label='Délai de saisie après chaque arrêt', min_value=0, max_value=60)

    def clean(self):
        data = super().clean()
        dates = [data.get(key) for key in ('rentree', 'arret_1', 'arret_2', 'arret_3')]
        if all(dates):
            if dates != sorted(set(dates)):
                raise ValidationError('Les dates d’arrêt doivent se suivre dans l’ordre des trimestres.')
            if (dates[3] - dates[0]).days > 366:
                raise ValidationError('Le découpage ne peut pas dépasser une année.')
        return data


@transaction.atomic
def _split_terms(request, school):
    """Découper l'année d'après l'arrêt des notes : chaque trimestre commence le lendemain du précédent."""
    form = TermSplitForm(request.POST)
    if not form.is_valid():
        messages.error(request, ' '.join(
            f'{form.fields[key].label} : {errors[0]}' if key in form.fields else errors[0]
            for key, errors in form.errors.items()))
        return redirect('school_modules:grade_deadlines')
    data, start = form.cleaned_data, form.cleaned_data['rentree']
    for term in (1, 2, 3):
        stop = data[f'arret_{term}']
        row = GradeDeadline.own(school, term)
        row.start_date, row.end_date = start, stop
        row.entry_deadline = stop + timedelta(days=data['delai'])
        row.save()
        start = stop + timedelta(days=1)
    messages.success(request, 'Année découpée en trois trimestres selon l’arrêt des notes.')
    return redirect('school_modules:grade_deadlines')


@management_required
def grade_deadlines_view(request):
    school = request.space.school
    editable = _calendar_editable(request.space)
    if request.method == 'POST':
        if not editable:
            raise PermissionDenied
        if request.POST.get('action') == 'apply_defaults':
            apply_default_trimestres(school)
            messages.success(request, 'Calendrier par défaut rétabli.')
            return redirect('school_modules:grade_deadlines')
        if request.POST.get('action') == 'split':
            return _split_terms(request, school)
        term = request.POST.get('trimestre')
        if term not in ('1', '2', '3'):
            raise PermissionDenied
        obj = GradeDeadline.own(school, int(term))
        for key in ('start_date', 'end_date', 'entry_deadline'):
            setattr(obj, key, request.POST.get(key) or None)
        obj.is_locked = request.POST.get('is_locked') == 'on'
        try:
            obj.full_clean()
            if obj.start_date and obj.end_date and obj.end_date < obj.start_date:
                raise ValidationError('La date de fin précède la date de début.')
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages))
        else:
            obj.save()
            messages.success(request, 'Échéance enregistrée.')
        return redirect('school_modules:grade_deadlines')

    deadlines = GradeDeadline.calendar(school)
    today = timezone.localdate()
    for row in deadlines.values():
        row.expired = bool(row.institute_id and row.entry_deadline and row.entry_deadline < today)
    rows = [(num, label, deadlines.get(num)) for num, label in TRIMESTRE_CHOICES]
    return render(request, 'school_modules/grade_deadlines.html', {
        'rows': rows, 'calendar_info': TRIMESTRE_CALENDAR_INFO, 'calendar_editable': editable,
    })


MENA_HORAIRES_TABLE = {
    'levels': ['6ème', '5ème', '4ème', '3ème', '2nde A', '2nde C', '1ère A', '1ère C', '1ère D', 'Tle A', 'Tle C', 'Tle D'],
    'rows': [
        ('Anglais',              ['3', '3', '3', '3', '3', '3', '3', '3', '3', '3', '2', '2']),
        ('Dessin / Ed. Musicale',['1', '1', '1', '1', '1', '1', '1', '1', '1', '1', '1', '1']),
        ('E.D.H.C.',             ['1', '1', '1', '1', '—', '—', '—', '—', '—', '—', '—', '—']),
        ('E.P.S.',               ['2', '2', '2', '2', '2', '2', '2', '2', '2', '2', '2', '2']),
        ('Français',             ['5', '5', '6', '6', '4', '4', '4', '3', '3', '4', '3', '3']),
        ('Histoire-Géographie',  ['2', '2', '3', '4', '4', '4', '4', '4', '4', '4', '4', '4']),
        ('L.V.2 (All. / Esp.)',  ['—', '—', '3', '3', '3', '3', '3', '2 fac', '2 fac', '3', '2 fac', '2 fac']),
        ('Mathématiques',        ['4', '4', '4', '4', '3', '5', 'A1=4 / A2=3', '6', '5', 'A1=5 / A2=4', '8', '6']),
        ('Philosophie',          ['—', '—', '—', '—', '—', '—', '3', '2', '2', '8', '3', '3']),
        ('Physique-Chimie',      ['0+(1h30)', '0+(1h30)', '0+(1h30)', '0+(2h)', '2+(1h30)', '1+2+(2h)', '1+(1h30) QZ', '1+2h30+(2h)', '1+2+(1h30)', '—', '2+2+(2h)', '1+2+(2h)']),
        ('S.V.T.',               ['0+(1h30)', '0+(1h30)', '0+(1h30)', '0+(2h)', '0+(1h30)', '0+(2h)', '1+(1h30) QZ', '0+(2h)', '1+(2h)', '2h', '0+(2h)', '1+1+(3h)']),
    ],
    'totals': ['21h', '21h', '26h', '28h', '25h', '29h', 'A1=27h30 / A2=26h30', '30h30', '29h30', 'A1=32h / A2=31h', '33h', '33h'],
}


def _pk(value):
    if not value or not value.isdecimal() or len(value) > 18:
        raise PermissionDenied
    return int(value)


# =====================================================================
# 2. INSCRIPTION
# =====================================================================

@login_required
def inscription_hub(request):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    applicants = space.limit(AdmissionStudent.objects.filter(choosen_department__institute=space.school), 'choosen_department')
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_matricule':
            import re
            from django.db import IntegrityError

            student_id = request.POST.get('student_id', '').strip()
            if not re.fullmatch(r'[1-9][0-9]{0,17}', student_id):
                messages.error(request, 'Sélectionnez un élève.')
                return redirect('school_modules:inscription_hub')

            session = space.session
            if not session:
                messages.error(request, 'Aucune année scolaire active.')
                return redirect('school_modules:inscription_hub')
            students = space.students.filter(ac_session=session)
            try:
                with transaction.atomic():
                    student = get_object_or_404(students.select_related(None).select_for_update(), pk=student_id)
                    changes = {}
                    for field in ('registration_number', 'roll'):
                        value = request.POST.get(field, '').strip().upper()
                        if not value:
                            continue
                        if not re.fullmatch(r'[A-Z0-9][A-Z0-9./_-]{0,19}', value):
                            raise ValidationError('Identifiant invalide. Utilisez au maximum 20 caractères '
                                                  '(lettres, chiffres, point, barre oblique ou tiret).')
                        changes[field] = value
                    if not changes:
                        raise ValidationError('Renseignez le matricule ou le numéro IDEE.')
                    # Les deux contraintes uniques couvrent aussi les dossiers archivés.
                    conflicts = Q()
                    for field, value in changes.items():
                        conflicts |= Q(**{f'{field}__iexact': value})
                    if Student._base_manager.exclude(pk=student.pk).filter(conflicts).exists():
                        raise ValidationError('Ce matricule ou numéro IDEE est déjà attribué.')
                    # Student.save() réécrit aussi le dossier d’admission partagé entre années.
                    students.filter(pk=student.pk).update(modified=timezone.now(), **changes)
            except ValidationError as error:
                messages.error(request, error.messages[0])
            except IntegrityError:
                messages.error(request, 'Ce matricule ou numéro IDEE est déjà attribué.')
            else:
                messages.success(request, f"Identifiants mis à jour pour {student.admission_student.name}.")
            return redirect('school_modules:inscription_hub')
        if action == 'import_affectes':
            messages.info(request, 'Choisissez votre classe et vérifiez le fichier avant confirmation.')
            return redirect('school_modules:import_assigned')

    from urllib.parse import urlencode
    from .views_stats_inscription import student_matches

    query = request.GET.get('q', '').strip()[:100]
    department = request.GET.get('department', '').strip()
    status = request.GET.get('status', '')
    students = space.current_students.order_by('-created', '-pk')
    if department:
        students = students.filter(admission_student__choosen_department_id=_pk(department))
    missing = Q(registration_number__isnull=True) | Q(registration_number='')
    if status == 'no_reg':
        students = students.filter(missing)
    elif status == 'registered':
        students = students.exclude(missing)
    else:
        status = ''
    if query:
        # Match accents and multiple words as in the school directory. Load full
        # records only for the requested page.
        matches = student_matches(query)
        candidates = students.select_related(None).select_related('admission_student').only(
            'admission_student__name', 'roll', 'registration_number', 'temporary_id',
        )
        ids = [st.pk for st in candidates.iterator(chunk_size=500) if matches(st)]
        page = Paginator(ids, 50).get_page(request.GET.get('page'))
        students = students.filter(pk__in=page.object_list)
    else:
        page = Paginator(students, 50).get_page(request.GET.get('page'))
        students = page.object_list
    filters = dict(q=query, department=department, status=status)
    # Élève tout juste inscrit : proposer une fois l'encaissement de ses frais.
    enrolled = request.session.pop('enrolled', None) if space.can_collect else None
    from .printing import papers
    return render(request, 'school_modules/inscription_hub.html', {
        'papers': papers(space),
        'enrolled': enrolled if enrolled and space.students.filter(pk=enrolled).exists() else None,
        'students': students.select_related('batch__department', 'batch__year'),
        'student_page': page,
        'student_filters': filters,
        'student_query': urlencode(filters),
        'student_departments': space.populated_departments(),
        'total_applicants': applicants.count(),
        'total_enrolled': space.current_students.count(),
        'unpaid_count': applicants.filter(paid=False).count(),
    })


# =====================================================================
# 3. GESTION DES PROFS
# =====================================================================

# =====================================================================
# 4. STATISTIQUES ELEVES
# =====================================================================

@login_required
def statistiques_hub(request):
    students = Student.objects.select_related('admission_student__choosen_department', 'semester', 'batch')
    total = students.count()
    by_department = (
        students.values('admission_student__choosen_department__name')
        .annotate(
            total=Count('id'),
            garcons=Count('id', filter=Q(admission_student__gender='M')),
            filles=Count('id', filter=Q(admission_student__gender='F')),
        )
        .order_by('admission_student__choosen_department__name')
    )
    by_semester = (
        students.values('semester__number')
        .annotate(total=Count('id'))
        .order_by('semester__number')
    )
    absences = StudentConductAbsence.objects.select_related('student__admission_student').order_by('-absence_hours')[:30]
    total_abs_hours = StudentConductAbsence.objects.aggregate(s=Sum('absence_hours'))['s'] or 0

    return render(request, 'school_modules/statistiques_hub.html', {
        'total_students': total,
        'total_boys': students.filter(admission_student__gender='M').count(),
        'total_girls': students.filter(admission_student__gender='F').count(),
        'total_abs_hours': total_abs_hours,
        'by_department': by_department,
        'by_semester': by_semester,
        'absences': absences,
    })


# =====================================================================
# 5. SAISIE DES NOTES (/10, /20, /40) + VUES NOTATION + CONDUITE
# =====================================================================

def _parse_and_save_scaled_grade(student_id, semester_id, subject_id, raw_value, scale, user=None, practical_extra='0'):
    """
    Valide 0 <= note <= barème (10, 20 ou 40), convertit sur /20 et synchronise
    Result + GradeScaleRecord. Lève ValueError si hors barème ou période verrouillée.
    """
    try:
        scale_int = int(scale or 20)
    except (TypeError, ValueError):
        raise ValueError('Barème invalide.')
    if scale_int not in (10, 20, 40):
        raise ValueError(f"Barème non supporté : /{scale_int}. Choisissez /10, /20 ou /40.")

    sem_obj = Semester.objects.filter(pk=semester_id).first()
    school = Student._base_manager.filter(pk=student_id).values_list(
        'admission_student__choosen_department__institute', flat=True).first()
    if Student._base_manager.filter(
            pk=student_id, admission_student__choosen_department__in=classes_primaires(school)).exists():
        raise ValueError('Les élèves du primaire se notent dans « Primaire et préscolaire », par compositions.')
    calendar = GradeDeadline.calendar(school).get(sem_obj.number) if sem_obj else None
    if calendar and calendar.is_locked:
        raise ValueError(f"La saisie des notes du trimestre {sem_obj.number} est verrouillée.")

    try:
        raw_dec = Decimal(str(raw_value).strip().replace(',', '.'))
        prac_dec = Decimal(str(practical_extra or '0').strip().replace(',', '.'))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Format de note invalide.")

    if not raw_dec.is_finite() or not prac_dec.is_finite() or raw_dec < 0 or prac_dec < 0:
        raise ValueError("Note invalide.")
    if any(x > scale_int or x.as_tuple().exponent < -2 for x in (raw_dec, prac_dec)):
        raise ValueError('Vérifiez le barème et limitez la note à deux décimales.')
    total_raw = raw_dec + prac_dec
    if total_raw < Decimal('0') or total_raw > Decimal(str(scale_int)):
        raise ValueError(f"La note ({total_raw}) doit être comprise entre 0 et {scale_int} (barème /{scale_int}).")

    norm_20 = GradeScaleRecord.compute_normalized_20(total_raw, scale_int)
    rounded_20_int = int(norm_20.quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    from .evaluations import has_evaluations
    existing = Result.objects.filter(student_id=student_id, semester_id=semester_id, subject_id=subject_id).first()
    if existing and (existing.exam_id or has_evaluations(existing.pk)):
        raise ValueError('Moyenne calculée ou examen existant. Modifiez les notes dans Évaluations.')
    res, _ = Result.objects.update_or_create(
        exam=None, student_id=student_id,
        semester_id=semester_id,
        subject_id=subject_id,
        defaults={
            'theory_marks': rounded_20_int,
            'practical_marks': 0,
            'total_marks': rounded_20_int,
        },
    )
    rec, _ = GradeScaleRecord.objects.update_or_create(
        result=res,
        defaults={
            'raw_score': total_raw,
            'scale': scale_int,
            'normalized_20': norm_20,
            'recorded_by': user,
        },
    )
    return res, rec


def _assignment_students(students, assignments, subject_id, semester_id):
    from django.db.models import Exists, OuterRef
    links = assignments.filter(
        Q(department_id=OuterRef('admission_student__choosen_department_id')) | Q(department=None),
        Q(batch_id=OuterRef('batch_id')) | Q(batch=None),
        Q(semester_id=semester_id) | Q(semester=None),
        subject_id=subject_id,
    ).exclude(department=None, batch=None)
    return students.filter(Exists(links))


def _check_deadline(space, semester):
    calendar = GradeDeadline.calendar(space.school).get(semester.number)
    personal = teacher_periods(space).get(semester.number)
    return term_state(space, calendar, personal, timezone.localtime()) == 'Ouverte'


ENTRY_TABS = {'save_single': 'single', 'save_class_bulk': 'bulk', 'import_grades_csv': 'import',
              'delete_grade': 'results', 'toggle_lock_trimestre': 'lock', 'save_evaluation': 'evaluations'}


def _listed(reasons, shown=10):
    """Motifs de rejet, élève par élève, sans allonger le message au-delà de l'utile."""
    more = f' · et {len(reasons) - shown} autre(s)' if len(reasons) > shown else ''
    return ' · '.join(reasons[:shown]) + more


def _back_to_notes(request):
    """Revenir à l'onglet d'où part l'action, avec la classe et la matière déjà choisies."""
    from urllib.parse import urlencode
    from django.urls import reverse

    action = request.POST.get('action')
    params = {'tab': ENTRY_TABS.get(action, 'results')}
    for key in ('department', 'indice', 'nc_semester', 'nc_subject'):
        if request.GET.get(key):
            params[key] = request.GET[key]
    if action in ('save_single', 'save_class_bulk', 'import_grades_csv'):
        for key in ('semester', 'subject', 'scale'):
            if request.POST.get(key):
                params['choix_' + key] = request.POST[key]
    return redirect(reverse('school_modules:notes_hub') + '?' + urlencode(params))


def _notes_tabs(space, module_settings, sheet, counts):
    """Onglets dans l'ordre du travail : saisir, contrôler, clôturer, consulter, historique."""
    averages_only = module_settings.saisie_mode == 'moyennes'
    direct = space.can_edit and not (sheet and module_settings.saisie_mode == 'notes')
    register = [('evaluations', 'Évaluations', 'clipboard-list')] if sheet else []
    tabs = [] if averages_only else list(register)
    if direct:
        tabs += [('bulk', 'Moyennes par classe', 'table'), ('single', 'Moyenne d’un élève', 'user-edit'),
                 ('import', 'Import Excel', 'file-excel')]
    tabs += [('ungraded', 'Notes manquantes', 'user-slash'), ('lock', 'Échéances', 'lock')]
    if averages_only:
        tabs += register
    tabs += [('results', 'Moyennes saisies', 'list-ul'), ('annual', 'Bilan annuel', 'calendar-check')]
    if space.management:
        tabs.append(('deleted', 'Suppressions', 'history'))
    return [dict(key=key, label=label, icon=icon, count=counts.get(key)) for key, label, icon in tabs]


@login_required
@transaction.atomic
def notes_hub(request):
    from django.db.models import Exists, OuterRef
    from .planning import school_subjects, school_assignments
    space = workspace(request)
    if not space.can_grade:
        raise PermissionDenied
    if request.method == 'POST':
        # Sérialiser la vérification des droits avec un éventuel changement de professeur.
        from django_school_management.institute.models import InstituteProfile
        InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
    students = space.current_students
    subjects = school_subjects(space.school)
    semesters = Semester.objects.filter(number__in=(1, 2, 3)).order_by('number')
    assignments = None
    if space.role == 'teacher':
        assignments = school_assignments(space.school).filter(teacher__in=space.teachers).exclude(
            department=None, batch=None
        )
        subjects = subjects.filter(pk__in=assignments.values('subject_id'))
        # L’affectation vise le trimestre évalué, pas le trimestre courant de la fiche élève.
        students = Student.objects.filter(
            admission_student__choosen_department__institute=space.school,
            ac_session=space.session,
        ).filter(Exists(assignments.filter(
            Q(department_id=OuterRef('admission_student__choosen_department_id')) | Q(department=None),
            Q(batch_id=OuterRef('batch_id')) | Q(batch=None),
        )))
    results = Result.objects.filter(student__in=students, subject__in=subjects, semester__in=semesters, exam=None)
    if assignments is not None:
        matches = assignments.filter(
            Q(department_id=OuterRef('student__admission_student__choosen_department_id')) | Q(department=None),
            Q(batch_id=OuterRef('student__batch_id')) | Q(batch=None),
            Q(semester_id=OuterRef('semester_id')) | Q(semester=None),
            subject_id=OuterRef('subject_id')
        ).exclude(department=None, batch=None)
        results = results.filter(Exists(matches))
    # Les anciennes moyennes restent consultables et supprimables, sans nouvelle saisie.
    primary = classes_primaires(space.school)
    asked = lire_classe(request.GET.get('department') or '')[0]
    if request.method == 'GET' and str(asked) in map(str, primary):
        from urllib.parse import urlencode
        from django.urls import reverse
        from .primaire import classes as primary_classes
        keys = [key for key, item in primary_classes(space).items() if str(item.department_id) == str(asked)]
        if keys:
            return redirect(reverse('school_modules:primaire_compositions') + (
                '?' + urlencode({'classe': keys[0]}) if len(keys) == 1 else ''))
    students = students.exclude(admission_student__choosen_department__in=primary)

    from . import evaluations
    enabled = evaluations.available()
    sheet = None
    saving_sheet = request.method == 'POST' and request.POST.get('action') == 'save_evaluation'
    if saving_sheet and not enabled:
        messages.error(request, 'Le registre des évaluations est en attente d’activation.')
        return _back_to_notes(request)
    module_settings = SchoolModuleSettings.for_school(space.school)
    averages_only = module_settings.saisie_mode == 'moyennes'
    if enabled and (request.method == 'GET' or saving_sheet):
        if saving_sheet and averages_only:
            messages.error(request, 'Votre école saisit directement les moyennes.')
            return _back_to_notes(request)
        try:
            sheet = evaluations.grid(request, space, students, assignments, semesters, subjects, averages_only)
            if saving_sheet:
                return evaluations.save_grid(request, space, sheet)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            if not sheet:
                return _back_to_notes(request)

    if request.method == 'POST' and not saving_sheet:
        action = request.POST.get('action')
        if (module_settings.saisie_mode == 'notes' and enabled
                and action in ('save_single', 'save_class_bulk', 'import_grades_csv')):
            messages.error(request, 'Votre école calcule les moyennes à partir des notes. Saisissez-les dans Évaluations.')
            return _back_to_notes(request)
        if action == 'delete_grade':
            grade = get_object_or_404(results.select_for_update(), pk=_pk(request.POST.get('result_id')))
            if evaluations.has_evaluations(grade.pk):
                messages.error(request, 'Cette moyenne est calculée. Corrigez les notes dans Évaluations.')
                return _back_to_notes(request)
            semester = grade.semester
        elif action in ('save_single', 'save_class_bulk', 'import_grades_csv'):
            subject_id = _pk(request.POST.get('subject'))
            if not subjects.filter(pk=subject_id).exists():
                raise PermissionDenied
            semester = get_object_or_404(semesters, pk=_pk(request.POST.get('semester')))
            if assignments is not None:
                students = _assignment_students(students, assignments, subject_id, semester.pk)
            if action == 'save_single' and not request.POST.get('student'):
                raise PermissionDenied
            if request.POST.get('department'):
                students = students.filter(admission_student__choosen_department_id=_pk(request.POST['department']))
        elif action != 'toggle_lock_trimestre':
            raise PermissionDenied
        if action != 'toggle_lock_trimestre' and not _check_deadline(space, semester):
            messages.error(request, 'La saisie de ce trimestre est verrouillée ou la date limite est dépassée.')
            return _back_to_notes(request)
        ids = {k[5:] for k, v in request.POST.items() if k.startswith('mark_') and v.strip()}
        if request.POST.get('student'):
            ids.add(request.POST['student'])
        if ids and (any(not key.isdecimal() or len(key) > 18 for key in ids)
                    or students.filter(pk__in=ids).count() != len(ids)):
            raise PermissionDenied
        if action == 'toggle_lock_trimestre' and (not _calendar_editable(space) or request.POST.get('trimestre') not in ('1','2','3')):
            raise PermissionDenied
        if action == 'save_single':
            student_id = request.POST.get('student')
            semester_id = request.POST.get('semester')
            subject_id = request.POST.get('subject')
            scale = request.POST.get('scale') or '20'
            raw_val = request.POST.get('raw_score')
            if raw_val in (None, ''):
                raw_val = request.POST.get('theory_marks')
            prac_val = request.POST.get('practical_marks') or '0'
            try:
                _, rec = _parse_and_save_scaled_grade(
                    student_id=student_id,
                    semester_id=semester_id,
                    subject_id=subject_id,
                    raw_value=raw_val,
                    scale=scale,
                    user=request.user,
                    practical_extra=prac_val,
                )
                messages.success(
                    request,
                    f"Note enregistrée : {rec.raw_score}/{rec.scale} (soit {rec.normalized_20}/20).",
                )
            except ValueError as exc:
                messages.error(request, str(exc))
            return _back_to_notes(request)

        if action == 'save_class_bulk':
            semester_id = request.POST.get('semester')
            subject_id = request.POST.get('subject')
            scale = request.POST.get('scale') or '20'
            saved = 0
            errors = []
            names = dict(students.filter(pk__in=ids).values_list('pk', 'admission_student__name'))
            for key, val in request.POST.items():
                if key.startswith('mark_') and val.strip() != '':
                    sid = key.replace('mark_', '')
                    try:
                        _parse_and_save_scaled_grade(
                            student_id=sid,
                            semester_id=semester_id,
                            subject_id=subject_id,
                            raw_value=val,
                            scale=scale,
                            user=request.user,
                        )
                        saved += 1
                    except ValueError as exc:
                        errors.append(f'{names[int(sid)]} (« {val.strip()[:20]} ») : {exc}')
            if saved:
                messages.success(request, f"{saved} note(s) sur /{scale} enregistrée(s) et convertie(s) sur /20.")
            if errors:
                messages.error(request, f"{len(errors)} note(s) rejetée(s). {_listed(errors)}")
            return _back_to_notes(request)

        if action == 'delete_grade':
            scale_rec = getattr(grade, 'scale_record', None)
            prev_display = (
                f"{scale_rec.raw_score}/{scale_rec.scale} ({scale_rec.normalized_20}/20)"
                if scale_rec
                else str(grade.total_marks)
            )
            DeletedGradeLog.objects.create(
                student_name=grade.student.admission_student.name,
                subject_name=grade.subject.name,
                semester_label=str(grade.semester),
                previous_marks=prev_display,
                reason=(f'[École {space.school.pk}] ' + request.POST.get('reason', 'Suppression manuelle'))[:255],
                deleted_by=request.user,
            )
            grade.delete()
            messages.warning(request, 'Moyenne supprimée et archivée dans le journal des suppressions.')
            return _back_to_notes(request)

        if action == 'import_grades_csv':
            from .views_monecole import _parse_tabular_upload

            if not request.FILES.get('csv_file'):
                messages.error(request, 'Choisissez le fichier Excel ou CSV à importer.')
                return _back_to_notes(request)
            if request.FILES['csv_file'].size > 2 * 1024 * 1024:
                messages.error(request, 'Le fichier dépasse 2 Mo.')
                return _back_to_notes(request)
            try:
                reader = _parse_tabular_upload(request.FILES['csv_file'])
            except Exception:  # fichier illisible, quel qu'en soit le motif
                messages.error(request, 'Fichier illisible. Utilisez les colonnes matricule et moyenne.')
                return _back_to_notes(request)
            sem_id = request.POST.get('semester')
            subj_id = request.POST.get('subject')
            default_scale = request.POST.get('scale') or '20'
            count = 0
            rejected = []
            for row in reader:
                reg = (row.get('matricule') or row.get('id') or '').strip()
                mark = (row.get('moyenne') or row.get('note') or '').strip()
                row_scale = (row.get('bareme') or row.get('scale') or default_scale).strip().replace('/', '')
                if not reg or not mark:
                    continue
                student = students.filter(
                    Q(registration_number=reg) | Q(temporary_id=reg)
                ).first()
                if not student:
                    rejected.append(f'{reg[:30]} : matricule absent de vos classes pour cette matière')
                    continue
                if student and sem_id and subj_id:
                    try:
                        _parse_and_save_scaled_grade(
                            student_id=student.pk,
                            semester_id=sem_id,
                            subject_id=subj_id,
                            raw_value=mark,
                            scale=row_scale,
                            user=request.user,
                        )
                        count += 1
                    except ValueError as exc:
                        rejected.append(f'{reg[:30]} (« {mark[:20]} ») : {exc}')
            msg = f"{count} note(s) importée(s) depuis le fichier (barème /{default_scale})."
            refused = f"{len(rejected)} ligne(s) non autorisée(s) ou invalide(s). {_listed(rejected)}" if rejected else ''
            if count:
                messages.success(request, msg)
                if refused:
                    messages.error(request, refused)
            else:
                messages.error(request, f'{msg} {refused}'.strip())
            return _back_to_notes(request)

        if action == 'toggle_lock_trimestre':
            trim_num = int(request.POST.get('trimestre') or 1)
            dl = GradeDeadline.own(space.school, trim_num)
            dl.is_locked = not dl.is_locked
            dl.save()
            etat = 'verrouillée' if dl.is_locked else 'déverrouillée'
            messages.info(request, f"Saisie des notes du {dl.get_trimestre_display()} {etat}.")
            if not dl.is_locked and dl.entry_deadline and dl.entry_deadline < timezone.localdate():
                messages.warning(request, f"La date limite du {dl.entry_deadline:%d/%m/%Y} est passée : la saisie reste "
                                          "fermée aux enseignants tant qu'elle n'est pas repoussée.")
            return _back_to_notes(request)

    grade_departments = space.populated_departments(students)
    if assignments is not None:
        grade_departments = grade_departments.filter(
            Q(pk__in=assignments.values('department_id')) | Q(pk__in=assignments.values('batch__department_id'))
        )
    selected_dept = request.GET.get('department') or ''
    selected_indice = request.GET.get('indice') or ''
    class_students_qs = students.select_related('admission_student', 'semester', 'extended_profile')
    if selected_dept:
        if not grade_departments.filter(pk=lire_classe(selected_dept)[0]).exists():
            raise PermissionDenied
    class_students_qs = filtrer(class_students_qs, selected_dept, selected_indice)

    classes = classes_de(students.filter(admission_student__choosen_department__in=grade_departments))
    class_students = list(class_students_qs.order_by('admission_student__name', 'pk'))
    semesters = list(semesters)
    subjects = list(subjects)
    nc_sem_id = request.GET.get('nc_semester') or (str(semesters[0].pk) if semesters else '')
    nc_subj_id = request.GET.get('nc_subject') or (str(subjects[0].pk) if subjects else '')
    ungraded_students = []
    if nc_sem_id and nc_subj_id:
        if nc_sem_id not in {str(sem.pk) for sem in semesters} or nc_subj_id not in {str(sub.pk) for sub in subjects}:
            raise PermissionDenied
        eligible = class_students_qs
        if assignments is not None:
            eligible = _assignment_students(eligible, assignments, nc_subj_id, nc_sem_id)
        graded_ids = results.filter(semester_id=nc_sem_id, subject_id=nc_subj_id).exclude(
            total_marks=None, scale_record=None).values('student_id')
        ungraded_students = eligible.exclude(pk__in=graded_ids).order_by('admission_student__name')

    from .bulletins import conduct_scores
    from .family_study import _average
    weights = weights_for(space.school)
    by_term = {}
    for r in results.filter(student__in=class_students_qs).select_related(
        'semester', 'scale_record', 'student__admission_student'
    ):
        score = r.scale_record.normalized_20 if hasattr(r, 'scale_record') else r.total_marks
        weight = weights.get((r.student.admission_student.choosen_department_id, r.subject_id), Decimal(1))
        if score is not None and weight > 0:
            by_term.setdefault((r.student_id, r.semester.number), []).append((Decimal(score), weight))
    # Même moyenne générale que le bulletin. Un enseignant ne voit que ses matières, sans la conduite.
    conduct = conduct_scores(space, class_students_qs) if assignments is None else {}
    for key, score in conduct.items():
        if key in by_term:
            by_term[key].append((score, Decimal(1)))
    from .secondaire import Rules
    rules = Rules(space.school)
    annual_rows = []
    for st in class_students:
        year_weights = rules.weights(st.admission_student.choosen_department.name)
        terms = [_average(by_term.get((st.pk, t), [])) for t in (1, 2, 3)]
        present = [(v, w) for v, w in zip(terms, year_weights) if v is not None]
        annual_rows.append(dict(student=st, t1=terms[0], t2=terms[1], t3=terms[2],
                                annual_avg=_average(present), partial=len(present) < 3))

    deadlines_map = GradeDeadline.calendar(space.school)
    personal = teacher_periods(space)
    now = timezone.localtime()
    deadlines_rows = [
        (num, label, deadlines_map.get(num), personal.get(num),
         term_state(space, deadlines_map.get(num), personal.get(num), now))
        for num, label in TRIMESTRE_CHOICES
    ]

    register = evaluations.register(request.GET, results) if sheet else None
    recent = results.filter(student__in=class_students_qs).select_related(
        'student__admission_student', 'semester', 'subject', 'scale_record'
    ).order_by('-created')[:100]
    logs = DeletedGradeLog.objects.filter(
        reason__startswith=f'[École {space.school.pk}] ').select_related('deleted_by')[:40] if space.management else []
    tabs = _notes_tabs(space, module_settings, sheet, {
        'evaluations': register['page'].paginator.count if register else None,
        'ungraded': len(ungraded_students), 'results': len(recent), 'deleted': len(logs),
    })
    keys = [tab['key'] for tab in tabs]
    wanted = ['evaluations'] if saving_sheet else [
        request.GET.get('tab'),
        'evaluations' if sheet and sheet.get('ready') else None,
        'bulk' if 'department' in request.GET else None,
        None if space.can_edit else 'results',
    ]
    active_tab = next((key for key in wanted if key in keys), keys[0])

    ungraded_students = list(ungraded_students)
    for st in ungraded_students:
        st.classe = libelle_eleve(st)
    return render(request, 'school_modules/notes_hub.html', {
        'today': timezone.localdate(), 'primary_classes': bool(primary),
        'tabs': tabs, 'active_tab': active_tab, 'direct_entry': 'single' in keys,
        'choix': {key: request.GET.get('choix_' + key, '') for key in ('semester', 'subject', 'scale')},
        'sheet': sheet,
        'register': register,
        'grade_assignments': list(assignments.values(
            'department_id', 'batch_id', 'semester_id', 'subject_id'
        )) if assignments is not None else None,
        'students': class_students,
        'class_students': class_students,
        'departments': grade_departments,
        'classes': classes,
        'semesters': semesters,
        'subjects': subjects,
        'grade_scales': GRADE_SCALE_CHOICES,
        'calendar_editable': _calendar_editable(space),
        'results': recent,
        'deleted_logs': logs,
        'selected_dept': choix_retenu(classes, selected_dept, selected_indice),
        'nc_sem_id': str(nc_sem_id),
        'nc_subj_id': str(nc_subj_id),
        'ungraded_students': ungraded_students,
        'annual_rows': annual_rows,
        'deadlines_rows': deadlines_rows,
        'module_settings': module_settings,
    })


@login_required
def conduite_absences_view(request):
    from .attendance import record_month

    space = workspace(request)
    if not space.academic:
        raise PermissionDenied
    students = space.current_students.order_by('admission_student__name', 'pk')
    classes = Batch.objects.filter(department__in=space.populated_departments(students),
                                   pk__in=students.values('batch_id')).select_related('year', 'department')
    selected = request.GET.get('classe', '')
    if selected:
        students = students.filter(batch_id=selected) if selected.isdecimal() and len(selected) < 19 else students.none()
    page = Paginator(students, 100).get_page(request.GET.get('page'))
    # Conduite et absences figurent au bulletin : le verrou du trimestre vaut aussi pour elles.
    closed = {term for term, row in GradeDeadline.calendar(space.school).items() if row.is_locked}
    tabs = [('history', 'Historique', 'history')]
    if space.can_edit:
        tabs = [('bulk', 'Saisie par classe', 'users'), ('single', 'Saisie d’un élève', 'user-edit')] + tabs
    keys = [tab[0] for tab in tabs]
    if request.method == 'POST':
        active_tab = {'single': 'single', 'bulk_class': 'bulk'}.get(request.POST.get('action'))
    else:
        active_tab = request.GET.get('tab')
    active_tab = active_tab if active_tab in keys else keys[0]
    if request.method == 'POST':
        try:
            saved = record_month(request.POST, students, request.user, closed)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, f"{saved} fiche(s) mensuelle(s) enregistrée(s).")
            params = request.GET.copy()
            params['tab'] = active_tab
            return redirect(request.path + '?' + params.urlencode())
    return render(request, 'school_modules/conduite_absences.html', {
        'tabs': tabs, 'active_tab': active_tab, 'closed': closed,
        'students': page.object_list, 'page_obj': page, 'classes': classes,
        'month': timezone.localdate().strftime('%Y-%m'),
        'records': StudentConductAbsence.objects.filter(student__in=students).select_related(
            'student__admission_student', 'recorded_by'
        ).order_by('-modified')[:100],
        'trimestres': TRIMESTRE_CHOICES,
    })


# =====================================================================
# 6. IMPRESSIONS (Bulletins, Listes, Badges, Attestations, Certificats)
# =====================================================================

@login_required
def impressions_hub(request):
    from .printing import hub
    return hub(request)


@login_required
def print_document_view(request, doc_type):
    from .printing import print_sheet
    return print_sheet(request, doc_type)
