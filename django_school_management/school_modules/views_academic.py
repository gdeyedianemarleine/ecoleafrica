import csv
import io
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
from django.db.models import Count, Q, Sum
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

from .role_policy import DIRECTION as _DIRECTION_ROLES, LIMITS, canonical, module_names
from .workspace import workspace, management_required
from .models import (
    CLASS_INDICES,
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
    SubjectCoefficient,
    TeacherAssignment,
    UserModulePermission,
)

User = get_user_model()


# =====================================================================
# 1. PARAMETRAGE
# =====================================================================

@management_required
def parametrage_hub(request):
    from .models import UserMenuPermission

    settings_obj = SchoolModuleSettings.get_solo()
    # Use request_institute from context processor for proper institute scoping
    institute = request.space.school

    # Get permission stats for the tile (scoped to current institute)
    permissions_count = 0
    if institute:
        permissions_count = UserMenuPermission.objects.filter(institute=institute).count()

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_mode':
            settings_obj.saisie_mode = request.POST.get('saisie_mode', 'moyennes')
            settings_obj.bulletin_cycle = request.POST.get('bulletin_cycle', 'all')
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
        'deadlines_count': GradeDeadline.objects.count(),
        'coefficients_count': SubjectCoefficient.objects.count(),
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


@management_required
@transaction.atomic
def user_access_management(request):
    """Gestion des agents et de leurs autorisations dans l'école active."""
    institute = request.space.school
    if 'droits' in request.space.denied:
        raise PermissionDenied
    from .views_rights import ROLE_LABELS, members
    school_roles, users_qs = members(institute)
    # Un rattachement explicite peut accorder plus de droits que le rôle principal.
    protected = UserSchoolMembership.objects.filter(
        Q(institute=institute, role__in=_DIRECTION_ROLES) | Q(institute=institute, is_active=False)
        | (~Q(institute=institute) & Q(is_active=True))
    ).values('user_id')
    agents = users_qs.filter(institute=institute).exclude(
        Q(pk=request.user.pk) | Q(is_staff=True) | Q(requested_role__in=_DIRECTION_ROLES) | Q(pk__in=protected)
    )

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_user':
            if not request.space.can_create:
                raise PermissionDenied
            data = request.POST.copy()
            data.setdefault('requested_role', 'academic_officer')
            defaults = {'teacher': 'enseignant', 'educateur': 'educateur', 'academic_officer': 'censeur',
                        'secretaire': 'secretaire', 'econome': 'econome', 'comptable': 'econome'}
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
                    allowed_modules=(list(module_names(agent.requested_role, core=True))
                                     if agent.requested_role in LIMITS else ['recherche', 'personnel']),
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
            UserSchoolMembership.objects.filter(user=target, institute=institute).update(role=role)
            target.requested_role = role
            target.save(update_fields=['requested_role'])
            messages.success(request, f"Rôle de {target.username} mis à jour ({_AGENT_ROLES[role]}).")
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
            target.delete()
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
        'role_choices': [(key, ROLE_LABELS[key]) for key in _AGENT_ROLES if canonical(key) == key],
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


def _shared_calendar_editable(space):
    # Les échéances historiques n'ont pas de clé établissement.
    return (space.management and space.can_edit and 'trimestres' not in space.denied
            and not InstituteProfile.objects.exclude(pk=space.school.pk).exists())


@management_required
def grade_deadlines_view(request):
    editable = _shared_calendar_editable(request.space)
    if request.method == 'POST':
        if not editable:
            raise PermissionDenied
        if request.POST.get('action') == 'apply_defaults':
            apply_default_trimestres()
            messages.success(request, 'Calendrier par défaut rétabli.')
            return redirect('school_modules:grade_deadlines')
        term = request.POST.get('trimestre')
        if term not in ('1', '2', '3'):
            raise PermissionDenied
        obj = GradeDeadline.objects.filter(trimestre=term).first() or GradeDeadline(trimestre=term)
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

    deadlines = {d.trimestre: d for d in GradeDeadline.objects.all()}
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


@management_required
@transaction.atomic
def subject_coefficients_view(request):
    from .planning import school_subjects
    space = request.space
    departments = space.departments.order_by('name')
    subjects = school_subjects(space.school)
    coefficients = SubjectCoefficient.objects.filter(department__in=departments, subject__in=subjects)
    if request.method == 'POST':
        action = request.POST.get('action') or 'save_one'
        if action == 'apply_mena_defaults':
            from .management.commands.seed_ecole_referentiel import COEFFICIENTS_BY_LEVEL
            from .fee_rules import level_code
            from .teaching_rules import discipline_name

            defaults = {level_code(level): {discipline_name(k): v for k, v in mapping.items()}
                        for level, mapping in COEFFICIENTS_BY_LEVEL.items()}
            existing = set(coefficients.values_list('department_id', 'subject_id'))
            additions = []
            for department in departments:
                mapping = defaults.get(level_code(department.name), {})
                for subject in subjects:
                    value = mapping.get(discipline_name(subject.name))
                    if value is not None and (department.pk, subject.pk) not in existing:
                        additions.append(SubjectCoefficient(department=department, subject=subject, coefficient=value))
            SubjectCoefficient.objects.bulk_create(additions, ignore_conflicts=True)
            messages.success(request, f'Barème appliqué aux classes de votre école. {len(additions)} coefficient(s) manquant(s).')
        elif action == 'delete_one':
            get_object_or_404(coefficients, pk=_pk(request.POST.get('coeff_id'))).delete()
            messages.info(request, 'Coefficient supprimé.')
        elif action == 'save_one':
            department = get_object_or_404(departments, pk=_pk(request.POST.get('department')))
            subject = get_object_or_404(subjects, pk=_pk(request.POST.get('subject')))
            try:
                coeff = forms.DecimalField(min_value=0, max_digits=4, decimal_places=1).clean(
                    request.POST.get('coefficient', '').replace(',', '.'))
            except ValidationError:
                messages.error(request, 'Saisissez un coefficient positif ou nul avec au plus une décimale.')
            else:
                SubjectCoefficient.objects.update_or_create(
                    department=department, subject=subject, defaults={'coefficient': coeff})
                messages.success(request, 'Coefficient enregistré.')
        else:
            raise PermissionDenied
        return redirect('school_modules:subject_coefficients')

    return render(request, 'school_modules/subject_coefficients.html', {
        'coefficients': coefficients.select_related('department', 'subject').order_by('department__name', 'subject__name'),
        'departments': departments, 'subjects': subjects, 'mena_horaires': MENA_HORAIRES_TABLE,
    })


# =====================================================================
# 2. INSCRIPTION
# =====================================================================

@login_required
def inscription_hub(request):
    space = workspace(request)
    if not space.enrollment:
        raise PermissionDenied
    applicants = AdmissionStudent.objects.filter(choosen_department__institute=space.school)
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'update_matricule':
            student = get_object_or_404(space.students, pk=request.POST.get('student_id'))
            new_reg = request.POST.get('registration_number', '').strip()
            new_roll = request.POST.get('roll', '').strip()
            if new_reg:
                student.registration_number = new_reg
            if new_roll:
                student.roll = new_roll
            student.save()
            messages.success(request, f"Matricule / N° mis à jour pour {student.admission_student.name}.")
            return redirect('school_modules:inscription_hub')
        if action == 'import_affectes' and request.FILES.get('csv_file'):
            decoded = request.FILES['csv_file'].read().decode('utf-8-sig', errors='ignore')
            reader = csv.DictReader(io.StringIO(decoded), delimiter=';')
            imported = 0
            default_dept = space.departments.first()
            for row in reader:
                name = (row.get('nom') or row.get('name') or '').strip()
                if not name or not default_dept:
                    continue
                AdmissionStudent.objects.create(
                    name=name,
                    fathers_name=row.get('pere', 'Non renseigné'),
                    mothers_name=row.get('mere', 'Non renseigné'),
                    email=row.get('email', f'eleve{imported}@ecole.local'),
                    current_address=row.get('adresse', 'Abidjan'),
                    permanent_address=row.get('adresse', 'Abidjan'),
                    mobile_number=str(row.get('telephone', '0000000000'))[:11],
                    guardian_mobile_number=str(row.get('tuteur', '0000000000'))[:11],
                    department_choice=default_dept,
                    choosen_department=default_dept,
                    admitted=True,
                )
                imported += 1
            messages.success(request, f"{imported} élève(s) affecté(s)/orienté(s) importé(s).")
            return redirect('school_modules:inscription_hub')

    students = space.current_students.select_related('admission_student', 'semester', 'batch').all()[:50]
    return render(request, 'school_modules/inscription_hub.html', {
        'students': students,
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
    if sem_obj and GradeDeadline.objects.filter(trimestre=sem_obj.number, is_locked=True).exists():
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
    from .models import TeacherGradeDeadline
    if GradeDeadline.objects.filter(trimestre=semester.number, is_locked=True).exists():
        return False
    if space.role == 'teacher':
        deadline = TeacherGradeDeadline.objects.filter(teacher__in=space.teachers, trimestre=semester.number).first()
        if deadline:
            now = timezone.localtime()
            if deadline.is_locked or deadline.deadline_date < now.date() or (
                deadline.deadline_date == now.date() and deadline.deadline_time and deadline.deadline_time < now.time()
            ):
                return False
    return True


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

    from . import evaluations
    enabled = evaluations.available()
    sheet = None
    saving_sheet = request.method == 'POST' and request.POST.get('action') == 'save_evaluation'
    if saving_sheet and not enabled:
        messages.error(request, 'Le registre des évaluations est en attente d’activation.')
        return redirect('school_modules:notes_hub')
    if enabled and (request.method == 'GET' or saving_sheet):
        try:
            sheet = evaluations.grid(request, space, students, assignments, semesters, subjects)
            if saving_sheet:
                return evaluations.save_grid(request, space, sheet)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            if not sheet:
                return redirect('school_modules:notes_hub')

    if request.method == 'POST' and not saving_sheet:
        action = request.POST.get('action')
        if action == 'delete_grade':
            grade = get_object_or_404(results.select_for_update(), pk=_pk(request.POST.get('result_id')))
            if evaluations.has_evaluations(grade.pk):
                messages.error(request, 'Cette moyenne est calculée. Corrigez les notes dans Évaluations.')
                return redirect('school_modules:notes_hub')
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
            return redirect('school_modules:notes_hub')
        ids = {k[5:] for k, v in request.POST.items() if k.startswith('mark_') and v.strip()}
        if request.POST.get('student'):
            ids.add(request.POST['student'])
        if ids and (any(not key.isdecimal() or len(key) > 18 for key in ids)
                    or students.filter(pk__in=ids).count() != len(ids)):
            raise PermissionDenied
        if action == 'toggle_lock_trimestre' and (not _shared_calendar_editable(space) or request.POST.get('trimestre') not in ('1','2','3')):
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
            return redirect('school_modules:notes_hub')

        if action == 'save_class_bulk':
            semester_id = request.POST.get('semester')
            subject_id = request.POST.get('subject')
            scale = request.POST.get('scale') or '20'
            saved = 0
            errors = 0
            last_err = ''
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
                        errors += 1
                        last_err = str(exc)
            if saved:
                messages.success(request, f"{saved} note(s) sur /{scale} enregistrée(s) et convertie(s) sur /20.")
            if errors:
                messages.error(request, f"{errors} note(s) rejetée(s) : {last_err}")
            return redirect('school_modules:notes_hub')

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
            return redirect('school_modules:notes_hub')

        if action == 'import_grades_csv' and request.FILES.get('csv_file'):
            decoded = request.FILES['csv_file'].read().decode('utf-8-sig', errors='ignore')
            reader = csv.DictReader(io.StringIO(decoded), delimiter=';')
            sem_id = request.POST.get('semester')
            subj_id = request.POST.get('subject')
            default_scale = request.POST.get('scale') or '20'
            count = 0
            rejected = 0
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
                    rejected += 1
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
                    except ValueError:
                        rejected += 1
            msg = f"{count} note(s) importée(s) depuis le fichier (barème /{default_scale})."
            if rejected:
                msg += f" {rejected} ligne(s) non autorisée(s) ou invalide(s)."
            messages.success(request, msg)
            return redirect('school_modules:notes_hub')

        if action == 'toggle_lock_trimestre':
            trim_num = int(request.POST.get('trimestre') or 1)
            dl, _ = GradeDeadline.objects.get_or_create(trimestre=trim_num)
            dl.is_locked = not dl.is_locked
            dl.save(update_fields=['is_locked'])
            etat = 'verrouillée' if dl.is_locked else 'déverrouillée'
            messages.info(request, f"Saisie des notes du {dl.get_trimestre_display()} {etat}.")
            return redirect('school_modules:notes_hub')

    selected_dept = request.GET.get('department') or ''
    selected_indice = request.GET.get('indice') or ''
    class_students_qs = students.select_related('admission_student', 'semester', 'extended_profile')
    if selected_dept:
        if not space.departments.filter(pk=_pk(selected_dept)).exists():
            raise PermissionDenied
        class_students_qs = class_students_qs.filter(admission_student__choosen_department_id=selected_dept)
    if selected_indice:
        class_students_qs = class_students_qs.filter(extended_profile__classe_indice=selected_indice)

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
        graded_ids = results.filter(semester_id=nc_sem_id, subject_id=nc_subj_id).values('student_id')
        ungraded_students = eligible.exclude(pk__in=graded_ids).order_by('admission_student__name')

    from .family_study import _average
    weights = {(dept, sub): coef for dept, sub, coef in SubjectCoefficient.objects.filter(
        department__in=space.departments).values_list('department_id', 'subject_id', 'coefficient')}
    by_term = {}
    for r in results.filter(student__in=class_students_qs).select_related(
        'semester', 'scale_record', 'student__admission_student'
    ):
        score = r.scale_record.normalized_20 if hasattr(r, 'scale_record') else r.total_marks
        weight = weights.get((r.student.admission_student.choosen_department_id, r.subject_id), Decimal(1))
        if score is not None and weight > 0:
            by_term.setdefault((r.student_id, r.semester.number), []).append((Decimal(score), weight))
    annual_rows = []
    for st in class_students:
        terms = [_average(by_term.get((st.pk, t), [])) for t in (1, 2, 3)]
        present = [(v, 1) for v in terms if v is not None]
        annual_rows.append(dict(student=st, t1=terms[0], t2=terms[1], t3=terms[2],
                                annual_avg=_average(present), partial=len(present) < 3))

    deadlines_map = {d.trimestre: d for d in GradeDeadline.objects.all()}
    deadlines_rows = [(num, label, deadlines_map.get(num)) for num, label in TRIMESTRE_CHOICES]

    return render(request, 'school_modules/notes_hub.html', {
        'sheet': sheet,
        'register': evaluations.register(request.GET, results) if sheet else None,
        'grade_assignments': list(assignments.values(
            'department_id', 'batch_id', 'semester_id', 'subject_id'
        )) if assignments is not None else None,
        'students': class_students,
        'class_students': class_students,
        'departments': space.departments.order_by('name'),
        'indices': CLASS_INDICES,
        'semesters': semesters,
        'subjects': subjects,
        'grade_scales': GRADE_SCALE_CHOICES,
        'calendar_editable': _shared_calendar_editable(space),
        'results': results.filter(student__in=class_students_qs).select_related(
            'student__admission_student', 'semester', 'subject', 'scale_record'
        ).order_by('-created')[:100],
        'deleted_logs': DeletedGradeLog.objects.filter(
            reason__startswith=f'[École {space.school.pk}] ').select_related('deleted_by')[:40] if space.management else [],
        'selected_dept': selected_dept,
        'selected_indice': selected_indice,
        'nc_sem_id': str(nc_sem_id),
        'nc_subj_id': str(nc_subj_id),
        'ungraded_students': ungraded_students,
        'annual_rows': annual_rows,
        'deadlines_rows': deadlines_rows,
        'module_settings': SchoolModuleSettings.get_solo(),
    })


@login_required
def conduite_absences_view(request):
    from .attendance import record_month

    space = workspace(request)
    if not space.academic:
        raise PermissionDenied
    students = space.students.order_by('admission_student__name', 'pk')
    classes = Batch.objects.filter(pk__in=students.values('batch_id')).select_related('year', 'department')
    selected = request.GET.get('classe', '')
    if selected:
        students = students.filter(batch_id=selected) if selected.isdecimal() and len(selected) < 19 else students.none()
    page = Paginator(students, 100).get_page(request.GET.get('page'))
    if request.method == 'POST':
        try:
            saved = record_month(request.POST, students, request.user)
        except ValidationError as error:
            messages.error(request, error.messages[0])
        else:
            messages.success(request, f"{saved} fiche(s) mensuelle(s) enregistrée(s).")
            return redirect(request.get_full_path())
    return render(request, 'school_modules/conduite_absences.html', {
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
