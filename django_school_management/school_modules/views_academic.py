import csv
import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.utils import timezone
from .workspace import workspace, management_required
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

from .models import (
    CLASS_INDICES,
    CYCLE_CHOICES,
    GRADE_SCALE_CHOICES,
    MON_ECOLE_MODULES,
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
        if action == 'update_logo' and institute and request.FILES.get('logo'):
            institute.logo = request.FILES['logo']
            institute.save()
            messages.success(request, "Logo de l'établissement mis à jour avec succès.")
            return redirect('school_modules:parametrage_hub')

    return render(request, 'school_modules/parametrage_hub.html', {
        'module_settings': settings_obj,
        'institute': institute,
        'users_count': User.objects.filter(institute=institute, is_superuser=False).count(),
        'active_users_count': User.objects.filter(is_active=True, institute=institute, is_superuser=False).count(),
        'deadlines_count': GradeDeadline.objects.count(),
        'coefficients_count': SubjectCoefficient.objects.count(),
        'permissions_count': permissions_count,
    })


@management_required
def user_access_management(request):
    """
    Gestion complète des utilisateurs, droits d'accès et privilèges (droit.php / droit_chef_etab.php) :
    1. Création rapide d'un compte agent
    2. Activation d'utilisateur + Type (Super Administrateur / Chef d'étab / Censeur / Économe / Utilisateur)
    3. Attribution granulaire des droits sur les 16 modules + Saisie/Modif/Suppr/Impr/Export
    4. Désactivation / Révocation d'un utilisateur
    5. Retrait complet des droits d'un utilisateur
    6. Suppression totale sécurisée d'un utilisateur
    7. Attribution d'accès aux années d'archives
    """
    institute = request.space.school

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'create_user':
            username = (request.POST.get('username') or '').strip()
            email = (request.POST.get('email') or '').strip()
            password = (request.POST.get('password') or '').strip()
            full_name = (request.POST.get('full_name') or '').strip()
            role = request.POST.get('requested_role') or 'academic_officer'
            user_type = request.POST.get('user_type') or 'utilisateur'
            if not username or len(password) < 6:
                messages.error(request, "Identifiant obligatoire et mot de passe de 6 caractères minimum.")
            elif User.objects.filter(username=username).exists():
                messages.error(request, f"L'identifiant « {username} » existe déjà.")
            else:
                parts = full_name.split(' ', 1)
                new_u = User.objects.create_user(
                    username=username,
                    email=email or f"{username}@ecole.local",
                    password=password,
                    first_name=parts[0][:30] if parts else '',
                    last_name=parts[1][:30] if len(parts) > 1 else '',
                    requested_role=role,
                    approval_status='a',
                    is_active=True,
                )
                if institute and hasattr(new_u, 'institute_id'):
                    new_u.institute = institute
                    new_u.save(update_fields=['institute'])
                UserModulePermission.objects.create(
                    user=new_u,
                    user_type=user_type,
                    allowed_modules=[m[0] for m in MON_ECOLE_MODULES] if user_type in ('super_admin', 'chef_etab') else ['recherche', 'personnel'],
                    updated_by=request.user,
                )
                messages.success(request, f"Compte « {username} » créé et activé avec succès.")
            return redirect('school_modules:user_access')

        user_id = request.POST.get('user_id')
        target = get_object_or_404(User, pk=user_id, institute=institute, is_superuser=False)

        if action == 'toggle_active':
            if target.pk == request.user.pk and target.is_active:
                messages.error(request, "Vous ne pouvez pas désactiver votre propre compte connecté.")
            else:
                target.is_active = not target.is_active
                target.save(update_fields=['is_active'])
                state = 'activé' if target.is_active else 'désactivé / révoqué'
                messages.success(request, f"Utilisateur {target.username} {state}.")
        elif action == 'update_role':
            role = request.POST.get('requested_role')
            if role and role in dict(User.REQUESTED_ACCOUNT_TYPE_CHOICES):
                UserSchoolMembership.objects.filter(user=target, institute=institute).update(role=role)
                target.requested_role = role
                target.save(update_fields=['requested_role'])
                messages.success(request, f"Rôle de {target.username} mis à jour ({role}).")
        elif action == 'save_privileges':
            user_type = request.POST.get('user_type') or 'utilisateur'
            selected_mods = request.POST.getlist('modules')
            valid_mod_keys = {m[0] for m in MON_ECOLE_MODULES}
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
            if target.pk == request.user.pk or target.is_superuser:
                messages.error(request, "Suppression refusée : impossible de supprimer un Super-Administrateur ou votre propre compte.")
            else:
                uname = target.username
                target.delete()
                messages.warning(request, f"Compte utilisateur « {uname} » supprimé définitivement.")
        return redirect('school_modules:user_access')

    users_qs = User.objects.filter(institute=institute, is_superuser=False)
    users = list(users_qs.select_related('module_permission').order_by('-date_joined'))
    selected_uid = request.GET.get('edit_user')
    selected_user = users_qs.filter(pk=selected_uid).first() if selected_uid else (users[0] if users else None)
    selected_perm = UserModulePermission.objects.get_or_create(user=selected_user)[0] if selected_user else None

    return render(request, 'school_modules/user_access.html', {
        'users': users,
        'role_choices': User.REQUESTED_ACCOUNT_TYPE_CHOICES,
        'user_type_choices': UserModulePermission.USER_TYPE_CHOICES,
        'module_choices': MON_ECOLE_MODULES,
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'selected_user': selected_user,
        'selected_perm': selected_perm,
        'institute': institute,
    })


@management_required
def user_privileges_matrix_view(request):
    """Tableau récapitulatif des privilèges attribués aux utilisateurs (voir_droits_privileges.php)."""
    users = list(User.objects.filter(institute=request.space.school, is_superuser=False).select_related('module_permission').order_by('username'))
    mod_labels = dict(MON_ECOLE_MODULES)
    rows = []
    for u in users:
        perm = getattr(u, 'module_permission', None)
        if perm:
            allowed_names = [mod_labels.get(k, k) for k in (perm.allowed_modules or [])]
        elif u.is_superuser:
            allowed_names = [label for _, label in MON_ECOLE_MODULES]
        else:
            allowed_names = []
        rows.append({
            'user': u,
            'perm': perm,
            'allowed_names': allowed_names,
            'is_full_access': u.is_superuser or len(allowed_names) == len(MON_ECOLE_MODULES),
        })
    return render(request, 'school_modules/user_privileges.html', {
        'rows': rows,
        'module_choices': MON_ECOLE_MODULES,
    })


@management_required
def grade_deadlines_view(request):
    ensure_default_trimestres()
    if request.method == 'POST':
        if request.POST.get('action') == 'apply_defaults':
            apply_default_trimestres()
            messages.success(request, 'Découpage des trois trimestres défini sur les dates par défaut.')
            return redirect('school_modules:grade_deadlines')
        trimestre = int(request.POST.get('trimestre', 1))
        obj, _ = GradeDeadline.objects.get_or_create(trimestre=trimestre)
        obj.start_date = request.POST.get('start_date') or None
        obj.end_date = request.POST.get('end_date') or None
        obj.entry_deadline = request.POST.get('entry_deadline') or None
        obj.is_locked = request.POST.get('is_locked') == 'on'
        obj.save()
        messages.success(request, f"Découpage et date limite du {obj.get_trimestre_display()} enregistrés.")
        return redirect('school_modules:grade_deadlines')

    deadlines = {d.trimestre: d for d in GradeDeadline.objects.all()}
    rows = [(num, label, deadlines.get(num)) for num, label in TRIMESTRE_CHOICES]
    return render(request, 'school_modules/grade_deadlines.html', {'rows': rows, 'calendar_info': TRIMESTRE_CALENDAR_INFO})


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


@management_required
def subject_coefficients_view(request):
    if request.method == 'POST':
        action = request.POST.get('action') or 'save_one'
        if action == 'apply_mena_defaults':
            from django.core.management import call_command

            call_command('seed_ecole_referentiel')
            messages.success(
                request,
                'Barème officiel MENA / DPFC (12 niveaux, 19 disciplines et coefficients) appliqué avec succès.',
            )
            return redirect('school_modules:subject_coefficients')
        if action == 'delete_one':
            coeff_id = request.POST.get('coeff_id')
            if coeff_id:
                SubjectCoefficient.objects.filter(pk=coeff_id).delete()
                messages.info(request, 'Coefficient supprimé.')
            return redirect('school_modules:subject_coefficients')

        dept_id = request.POST.get('department')
        subj_id = request.POST.get('subject')
        coeff = request.POST.get('coefficient', '1')
        if dept_id and subj_id:
            SubjectCoefficient.objects.update_or_create(
                department_id=dept_id,
                subject_id=subj_id,
                defaults={'coefficient': coeff},
            )
            messages.success(request, 'Coefficient enregistré avec succès.')
        return redirect('school_modules:subject_coefficients')

    return render(request, 'school_modules/subject_coefficients.html', {
        'coefficients': SubjectCoefficient.objects.select_related('department', 'subject').order_by('department__name', 'subject__name'),
        'departments': Department.objects.all().order_by('name'),
        'subjects': Subject.objects.all().order_by('name'),
        'mena_horaires': MENA_HORAIRES_TABLE,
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

    students = space.students.select_related('admission_student', 'semester', 'batch').all()[:50]
    return render(request, 'school_modules/inscription_hub.html', {
        'students': students,
        'total_applicants': applicants.count(),
        'total_enrolled': space.students.count(),
        'unpaid_count': applicants.filter(paid=False).count(),
    })


# =====================================================================
# 3. GESTION DES PROFS
# =====================================================================

@management_required
def profs_hub(request):
    if request.method == 'POST':
        action = request.POST.get('action')
        if request.POST.get('teacher'):
            get_object_or_404(request.space.teachers, pk=request.POST['teacher'])
        if request.POST.get('department'):
            get_object_or_404(request.space.departments, pk=request.POST['department'])
        if action == 'assign_bulk':
            teacher_id = request.POST.get('teacher')
            subject_ids = request.POST.getlist('subjects')
            dept_id = request.POST.get('department') or None
            sem_id = request.POST.get('semester') or None
            cycle = request.POST.get('cycle', 'SECONDAIRE GENERAL')
            created = 0
            skipped = 0
            teacher = get_object_or_404(request.space.teachers, pk=teacher_id)
            for sid in subject_ids:
                # Limite : max 2 matières distinctes par enseignant.
                already = set(
                    TeacherAssignment.objects.filter(teacher=teacher)
                    .values_list('subject_id', flat=True)
                )
                if int(sid) not in already and len(already) >= 2:
                    skipped += 1
                    continue
                try:
                    _, is_new = TeacherAssignment.objects.get_or_create(
                        teacher_id=teacher_id,
                        subject_id=sid,
                        department_id=dept_id,
                        semester_id=sem_id,
                        defaults={'cycle': cycle},
                    )
                    if is_new:
                        created += 1
                        already.add(int(sid))
                except ValidationError:
                    skipped += 1
            if created:
                messages.success(request, f"{created} attribution(s) enregistrée(s) pour l'enseignant.")
            if skipped:
                messages.warning(
                    request,
                    f"{skipped} matière(s) ignorée(s) : un enseignant ne peut enseigner au maximum 2 matières distinctes."
                )
            return redirect('school_modules:profs_hub')
        if action == 'delete_assignment':
            TeacherAssignment.objects.filter(teacher__institute=request.space.school).filter(pk=request.POST.get('assignment_id')).delete()
            messages.info(request, 'Attribution supprimée.')
            return redirect('school_modules:profs_hub')
        if action == 'assign_pp':
            dept_id = request.POST.get('department')
            teacher_id = request.POST.get('teacher')
            indice = (request.POST.get('classe_indice') or '').strip()
            sess_id = request.POST.get('ac_session') or None
            if indice and indice not in CLASS_INDICES:
                messages.error(request, f"Indice de classe invalide ({indice}). Choisissez entre 1..20 ou A..M.")
                return redirect('school_modules:profs_hub')
            if dept_id and teacher_id:
                pp, _ = ProfesseurPrincipal.objects.update_or_create(
                    department_id=dept_id,
                    classe_indice=indice,
                    ac_session_id=sess_id,
                    defaults={'teacher_id': teacher_id, 'assigned_by': request.user},
                )
                messages.success(
                    request,
                    f"Professeur Principal désigné pour {pp.class_label} : {pp.teacher.name}.",
                )
            else:
                messages.error(request, 'Veuillez sélectionner un niveau et un professeur.')
            return redirect('school_modules:profs_hub')
        if action == 'delete_pp':
            ProfesseurPrincipal.objects.filter(department__institute=request.space.school).filter(pk=request.POST.get('pp_id')).delete()
            messages.info(request, 'Désignation de Professeur Principal retirée.')
            return redirect('school_modules:profs_hub')

    return render(request, 'school_modules/profs_hub.html', {
        'teachers': request.space.teachers,
        'subjects': Subject.objects.all(),
        'departments': request.space.departments,
        'semesters': Semester.objects.all(),
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'indices': CLASS_INDICES,
        'cycles': CYCLE_CHOICES,
        'assignments': TeacherAssignment.objects.filter(teacher__institute=request.space.school).select_related('teacher', 'subject', 'department', 'semester').all(),
        'professeurs_principaux': ProfesseurPrincipal.objects.filter(department__institute=request.space.school).select_related('department', 'teacher', 'ac_session').all(),
    })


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
        scale_int = 20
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
    total_raw = raw_dec + prac_dec
    if total_raw < Decimal('0') or total_raw > Decimal(str(scale_int)):
        raise ValueError(f"La note ({total_raw}) doit être comprise entre 0 et {scale_int} (barème /{scale_int}).")

    norm_20 = GradeScaleRecord.compute_normalized_20(total_raw, scale_int)
    rounded_20_int = int(norm_20.quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    res, _ = Result.objects.update_or_create(
        student_id=student_id,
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


def _teacher_allowed_subject_ids(user):
    """
    Retourne None si l'utilisateur n'est pas un enseignant (pas de restriction),
    sinon l'ensemble des ids de matières que cet enseignant est autorisé à gérer.
    Le lien User <-> Teacher se fait via employee_or_student_id == employee_id.
    """
    if not (
        user.is_authenticated
        and getattr(user, 'requested_role', None) == AccountTypesEnum.teacher.value
    ):
        return None
    try:
        teacher = Teacher.objects.get(employee_id=user.employee_or_student_id)
    except Teacher.DoesNotExist:
        return set()
    return set(
        TeacherAssignment.objects.filter(teacher=teacher)
        .values_list('subject_id', flat=True)
    )


@login_required
def notes_hub(request):
    space = workspace(request)
    if not space.academic:
        raise PermissionDenied
    allowed_subject_ids = None
    students = space.students
    if space.role == 'teacher':
        allowed_subject_ids = set(space.assignments.values_list('subject_id', flat=True))
        if request.method == 'POST':
            subject_id = request.POST.get('subject')
            if request.POST.get('action') == 'delete_grade':
                subject_id = Result.objects.filter(pk=request.POST.get('result_id')).values_list('subject_id', flat=True).first()
            if not str(subject_id).isdecimal() or int(subject_id) not in allowed_subject_ids:
                raise PermissionDenied
            students = space.for_assignments(space.assignments.filter(subject_id=subject_id))
    results = Result.objects.filter(student__in=students)

    if request.method == 'POST':
        action = request.POST.get('action')
        ids = {k[5:] for k, v in request.POST.items() if k.startswith('mark_') and v.strip()}
        if request.POST.get('student'):
            ids.add(request.POST['student'])
        if ids and (any(not key.isdecimal() or len(key) > 18 for key in ids)
                    or students.filter(pk__in=ids).count() != len(ids)):
            raise PermissionDenied
        if action == 'toggle_lock_trimestre' and not space.management:
            raise PermissionDenied
        if action == 'save_single':
            student_id = request.POST.get('student')
            semester_id = request.POST.get('semester')
            subject_id = request.POST.get('subject')
            scale = request.POST.get('scale') or '20'
            raw_val = request.POST.get('raw_score')
            if raw_val in (None, ''):
                raw_val = request.POST.get('theory_marks') or '0'
            prac_val = request.POST.get('practical_marks') or '0'
            if allowed_subject_ids is not None and subject_id and int(subject_id) not in allowed_subject_ids:
                messages.error(
                    request,
                    "Vous n'êtes pas autorisé à saisir des notes pour cette matière."
                )
                return redirect('school_modules:notes_hub')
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
            if allowed_subject_ids is not None and subject_id and int(subject_id) not in allowed_subject_ids:
                messages.error(
                    request,
                    "Vous n'êtes pas autorisé à saisir des notes pour cette matière."
                )
                return redirect('school_modules:notes_hub')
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
            grade = get_object_or_404(results, pk=request.POST.get('result_id'))
            if allowed_subject_ids is not None and grade.subject_id not in allowed_subject_ids:
                messages.error(
                    request,
                    "Vous n'êtes pas autorisé à supprimer des notes pour cette matière."
                )
                return redirect('school_modules:notes_hub')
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
                reason=request.POST.get('reason', 'Suppression manuelle'),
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
            if allowed_subject_ids is not None and subj_id and int(subj_id) not in allowed_subject_ids:
                messages.error(
                    request,
                    "Vous n'êtes pas autorisé à importer des notes pour cette matière."
                )
                return redirect('school_modules:notes_hub')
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
                msg += f" {rejected} ligne(s) hors barème ignorée(s)."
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
        class_students_qs = class_students_qs.filter(admission_student__choosen_department_id=selected_dept)
    if selected_indice:
        class_students_qs = class_students_qs.filter(extended_profile__classe_indice=selected_indice)

    class_students = list(class_students_qs[:80])
    semesters = list(Semester.objects.all().order_by('number'))
    all_subjects = list(Subject.objects.all().order_by('name'))
    # Un enseignant ne voit que les matières qu'il enseigne.
    if allowed_subject_ids is not None:
        subjects = [s for s in all_subjects if s.pk in allowed_subject_ids]
    else:
        subjects = all_subjects

    # Onglet "Non classés par matière"
    nc_sem_id = request.GET.get('nc_semester') or (str(semesters[0].pk) if semesters else '')
    if allowed_subject_ids is not None:
        allowed_list = sorted(allowed_subject_ids)
        nc_subj_id = request.GET.get('nc_subject')
        if nc_subj_id and int(nc_subj_id) not in allowed_subject_ids:
            nc_subj_id = str(allowed_list[0]) if allowed_list else ''
        else:
            nc_subj_id = nc_subj_id or (str(allowed_list[0]) if allowed_list else '')
    else:
        nc_subj_id = request.GET.get('nc_subject') or (str(subjects[0].pk) if subjects else '')
    ungraded_students = []
    if nc_sem_id and nc_subj_id and class_students:
        graded_ids = set(
            Result.objects.filter(
                semester_id=nc_sem_id,
                subject_id=nc_subj_id,
                student__in=class_students,
            ).values_list('student_id', flat=True)
        )
        ungraded_students = [st for st in class_students if st.pk not in graded_ids]

    # Onglet "Vue annuelle" (T1, T2, T3 + Moyenne annuelle /20)
    annual_rows = []
    if class_students:
        all_res = Result.objects.filter(
            student__in=class_students
        )
        if allowed_subject_ids is not None:
            all_res = all_res.filter(subject_id__in=allowed_subject_ids)
        all_res = all_res.select_related('semester', 'scale_record')
        by_student_trim = {}
        for r in all_res:
            t_num = getattr(r.semester, 'number', 1)
            val_20 = float(r.scale_record.normalized_20) if hasattr(r, 'scale_record') else float(r.total_marks or 0)
            by_student_trim.setdefault((r.student_id, t_num), []).append(val_20)
        for st in class_students:
            t1_vals = by_student_trim.get((st.pk, 1), [])
            t2_vals = by_student_trim.get((st.pk, 2), [])
            t3_vals = by_student_trim.get((st.pk, 3), [])
            t1 = round(sum(t1_vals) / len(t1_vals), 2) if t1_vals else None
            t2 = round(sum(t2_vals) / len(t2_vals), 2) if t2_vals else None
            t3 = round(sum(t3_vals) / len(t3_vals), 2) if t3_vals else None
            present = [v for v in (t1, t2, t3) if v is not None]
            annual_avg = round(sum(present) / len(present), 2) if present else None
            annual_rows.append({
                'student': st,
                't1': t1,
                't2': t2,
                't3': t3,
                'annual_avg': annual_avg,
            })

    deadlines_map = {d.trimestre: d for d in GradeDeadline.objects.all()}
    deadlines_rows = [(num, label, deadlines_map.get(num)) for num, label in TRIMESTRE_CHOICES]

    return render(request, 'school_modules/notes_hub.html', {
        'students': students.select_related('admission_student').all()[:120],
        'class_students': class_students,
        'departments': Department.objects.filter(institute=space.school).order_by('name'),
        'indices': CLASS_INDICES,
        'semesters': semesters,
        'subjects': subjects,
        'grade_scales': GRADE_SCALE_CHOICES,
        'results': (results.filter(subject_id__in=allowed_subject_ids)
                    if allowed_subject_ids is not None else results
                    ).select_related(
            'student__admission_student', 'semester', 'subject', 'scale_record'
        ).order_by('-created')[:100],
        'deleted_logs': DeletedGradeLog.objects.filter(deleted_by__institute=space.school).select_related('deleted_by')[:40],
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
    settings_obj = SchoolModuleSettings.get_solo()
    if request.method == 'POST' and request.POST.get('action') == 'set_cycle':
        settings_obj.bulletin_cycle = request.POST.get('cycle', 'all')
        settings_obj.save(update_fields=['bulletin_cycle'])
        messages.success(request, f"Cycle d'impression défini : {settings_obj.get_bulletin_cycle_display()}.")
        return redirect('school_modules:impressions_hub')

    return render(request, 'school_modules/impressions_hub.html', {
        'module_settings': settings_obj,
        'departments': Department.objects.all(),
        'semesters': Semester.objects.all(),
        'students': Student.objects.select_related('admission_student').all()[:100],
        'teachers': Teacher.objects.all(),
        'trimestres': TRIMESTRE_CHOICES,
    })


@login_required
def print_document_view(request, doc_type):
    """Vue imprimable universelle (Bulletin, Liste de classe, Tableau d'honneur, Badges, Attestation, Certificat)."""
    institute = InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()
    dept_id = request.GET.get('department') or request.POST.get('department')
    student_id = request.GET.get('student') or request.POST.get('student')
    idee = (request.GET.get('idee') or request.POST.get('idee') or '').strip()
    trimestre = request.GET.get('trimestre') or request.POST.get('trimestre') or '1'
    sort_order = request.GET.get('sort') or request.POST.get('sort') or 'merite'

    students = Student.objects.select_related(
        'admission_student__choosen_department', 'semester', 'ac_session', 'batch'
    )
    if dept_id:
        students = students.filter(admission_student__choosen_department_id=dept_id)
    if student_id:
        students = students.filter(pk=student_id)
    elif idee:
        students = students.filter(
            Q(registration_number__icontains=idee)
            | Q(temporary_id__icontains=idee)
            | Q(roll__icontains=idee)
            | Q(admission_student__name__icontains=idee)
        )

    students = list(
        students.select_related('extended_profile')[:100]
        if hasattr(students, 'select_related')
        else students[:100]
    )
    pp_map = {}
    for pp in ProfesseurPrincipal.objects.select_related('teacher', 'department').all():
        pp_map[(pp.department_id, pp.classe_indice or '')] = pp

    coeff_map = {
        (c.department_id, c.subject_id): float(c.coefficient)
        for c in SubjectCoefficient.objects.all()
    }
    module_settings = SchoolModuleSettings.get_solo()
    try:
        trim_int = int(trimestre)
    except (TypeError, ValueError):
        trim_int = 1

    # Calcul des moyennes pondérées (coefficients officiels MENA + conduite optionnelle)
    student_cards = []
    for st in students:
        ext = getattr(st, 'extended_profile', None)
        st_dept_id = getattr(st.admission_student, 'choosen_department_id', None)
        st_indice = getattr(ext, 'classe_indice', '') if ext else ''
        pp_obj = pp_map.get((st_dept_id, st_indice)) or pp_map.get((st_dept_id, ''))

        res_qs = Result.objects.filter(student=st).select_related('subject', 'semester', 'scale_record')
        res_list = list(res_qs)
        total_weighted = 0.0
        total_coeffs = 0.0
        for r in res_list:
            score_20 = (
                float(r.scale_record.normalized_20)
                if hasattr(r, 'scale_record')
                else float(r.total_marks or 0)
            )
            c_val = coeff_map.get((st_dept_id, r.subject_id), 1.0)
            r.score_20 = round(score_20, 2)
            r.coeff = int(c_val) if c_val.is_integer() else round(c_val, 2)
            r.weighted_score = round(score_20 * c_val, 2)
            total_weighted += score_20 * c_val
            total_coeffs += c_val

        cond_qs = StudentConductAbsence.objects.filter(student=st, trimestre=trim_int).order_by('-created')
        abs_hours = cond_qs.aggregate(s=Sum('absence_hours'))['s'] or 0
        latest_cond = cond_qs.exclude(conduct_score__isnull=True).first()
        conduct_val = float(latest_cond.conduct_score) if latest_cond and latest_cond.conduct_score is not None else None

        if module_settings.include_conduite_in_average and conduct_val is not None:
            total_weighted += conduct_val * 1.0
            total_coeffs += 1.0

        avg = (total_weighted / total_coeffs) if total_coeffs > 0 else 0.0
        student_cards.append({
            'student': st,
            'results': res_list,
            'total_coeffs': int(total_coeffs) if total_coeffs.is_integer() else round(total_coeffs, 2),
            'total_weighted': round(total_weighted, 2),
            'average': round(avg, 2),
            'absence_hours': abs_hours,
            'conduct_score': round(conduct_val, 2) if conduct_val is not None else None,
            'prof_principal': pp_obj,
        })

    if sort_order == 'merite':
        student_cards.sort(key=lambda x: x['average'], reverse=True)
    else:
        student_cards.sort(key=lambda x: x['student'].admission_student.name.lower())

    for idx, card in enumerate(student_cards, start=1):
        card['rank'] = idx

    if doc_type == 'tableau_honneur':
        student_cards = [c for c in student_cards if c['average'] >= 12 or len(student_cards) <= 10]

    titles = {
        'liste_classe': 'Liste officielle de classe',
        'bulletin': 'Bulletin de notes trimestriel',
        'resultats_trimestriels': 'Procès-verbal des résultats trimestriels',
        'tableau_honneur': "Tableau d'honneur",
        'badges_eleves': 'Badges scolaires des élèves',
        'badges_controle': 'Badges de contrôle des élèves',
        'carte_entree': "Cartes d'entrée élèves",
        'badges_personnel': 'Badges du personnel',
        'fiche_inscription': "Fiche de droit d'inscription",
        'attestation_frequentation': 'Attestation de fréquentation',
        'certificat_scolarite': 'Certificat de scolarité',
    }

    return render(request, 'school_modules/print_document.html', {
        'doc_type': doc_type,
        'doc_title': titles.get(doc_type, 'Document imprimable'),
        'institute': institute,
        'student_cards': student_cards,
        'teachers': Teacher.objects.all() if doc_type == 'badges_personnel' else [],
        'trimestre': trimestre,
    })
