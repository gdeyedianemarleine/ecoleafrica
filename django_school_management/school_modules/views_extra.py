from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import AcademicSession, Department, Semester, Subject
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from django_school_management.teachers.models import Designation, Teacher

from .models import (
    TRIMESTRE_CHOICES,
    ClassCapacity,
    LoginAuditLog,
    TeacherAssignment,
    TeacherGradeDeadline,
)

User = get_user_model()


@login_required
def institute_info_view(request):
    """Ajout ou modification des informations clés de l'établissement."""
    institute = InstituteProfile.objects.filter(active=True).first() or InstituteProfile.objects.first()
    if request.method == 'POST' and institute:
        institute.name = request.POST.get('name', institute.name)
        if hasattr(institute, 'school_code'):
            institute.school_code = request.POST.get('school_code', institute.school_code)
        if hasattr(institute, 'motto'):
            institute.motto = request.POST.get('motto', institute.motto)
        if hasattr(institute, 'site_title'):
            institute.site_title = request.POST.get('site_title', institute.site_title)
        if request.FILES.get('logo'):
            institute.logo = request.FILES['logo']
        institute.save()
        messages.success(request, "Informations de l'établissement mises à jour.")
        return redirect('school_modules:institute_info')

    return render(request, 'school_modules/institute_info.html', {'institute': institute})


@login_required
def login_history_view(request):
    """Historique des connexions utilisateurs."""
    q = (request.GET.get('q') or '').strip()
    logs = LoginAuditLog.objects.select_related('user').all()
    if q:
        logs = logs.filter(Q(user__username__icontains=q) | Q(ip_address__icontains=q))
    return render(request, 'school_modules/login_history.html', {
        'logs': logs[:100],
        'query': q,
    })


@login_required
def password_activation_view(request):
    """Activation / réinitialisation du mot de passe d'un utilisateur."""
    if request.method == 'POST':
        target = get_object_or_404(User, pk=request.POST.get('user_id'))
        new_pw = (request.POST.get('new_password') or '').strip()
        confirm_pw = (request.POST.get('confirm_password') or '').strip()
        if len(new_pw) < 6:
            messages.error(request, 'Le mot de passe doit contenir au moins 6 caractères.')
        elif new_pw != confirm_pw:
            messages.error(request, 'Les deux mots de passe ne correspondent pas.')
        else:
            target.set_password(new_pw)
            target.is_active = True
            target.save()
            messages.success(request, f"Nouveau mot de passe activé pour {target.username}.")
        return redirect('school_modules:password_activation')

    return render(request, 'school_modules/password_activation.html', {
        'users': User.objects.all().order_by('username'),
    })


@login_required
def create_teacher_account_view(request):
    """Création complète d'un compte professeur (cmpte_prof_nvo.php)."""
    if request.method == 'POST':
        nom = (request.POST.get('nom') or '').strip()
        prenoms = (request.POST.get('prenoms') or '').strip()
        full_name = f"{nom} {prenoms}".strip()
        login_name = (request.POST.get('login') or '').strip()
        email = (request.POST.get('email') or '').strip()
        mp = request.POST.get('mp') or ''
        mp2 = request.POST.get('mp2') or ''
        telephone = (request.POST.get('telephone') or '').strip()[:11]
        subject_id = request.POST.get('idmatiere') or None

        if not full_name or not login_name:
            messages.error(request, 'Le nom et le login sont obligatoires.')
            return redirect('school_modules:create_teacher_account')
        if mp != mp2 or len(mp) < 6:
            messages.error(request, 'Mot de passe invalide ou non confirmé (6 caractères min.).')
            return redirect('school_modules:create_teacher_account')
        if User.objects.filter(username=login_name).exists():
            messages.error(request, f"Le login '{login_name}' existe déjà.")
            return redirect('school_modules:create_teacher_account')

        user = User.objects.create_user(
            username=login_name,
            email=email or f"{login_name}@ecole.local",
            password=mp,
            first_name=prenoms[:30],
            last_name=nom[:30],
            requested_role='teacher',
            approval_status='a',
            is_active=True,
        )
        designation, _ = Designation.objects.get_or_create(
            title=request.POST.get('idfonction') or 'Professeur'
        )
        teacher = Teacher.objects.create(
            name=full_name,
            designation=designation,
            mobile=telephone or '0000000000',
            email=email or user.email,
            joining_date=request.POST.get('date_naiss') or None,
        )
        if subject_id:
            TeacherAssignment.objects.get_or_create(
                teacher=teacher,
                subject_id=subject_id,
                defaults={'cycle': request.POST.get('libelletypeenseignant') or 'SECONDAIRE GENERAL'},
            )
        messages.success(request, f"Compte professeur créé avec succès pour {full_name} (login : {login_name}).")
        return redirect('school_modules:profs_hub')

    return render(request, 'school_modules/create_teacher_account.html', {
        'subjects': Subject.objects.all(),
        'designations': Designation.objects.all(),
    })


@login_required
def class_capacity_view(request):
    """Fixation des effectifs des classes & Réinscription d'élèves (menu_inscription.php)."""
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'set_capacity':
            dept_id = request.POST.get('department')
            sess_id = request.POST.get('ac_session') or None
            max_st = int(request.POST.get('max_students') or 50)
            ClassCapacity.objects.update_or_create(
                department_id=dept_id,
                ac_session_id=sess_id,
                defaults={'max_students': max_st, 'note': request.POST.get('note', '')},
            )
            messages.success(request, 'Effectif maximum de la classe enregistré.')
        elif action == 'reinscrire':
            st = get_object_or_404(Student, pk=request.POST.get('student_id'))
            new_session_id = request.POST.get('ac_session') or None
            new_sem_id = request.POST.get('semester') or None
            if new_session_id:
                st.ac_session_id = new_session_id
            if new_sem_id:
                st.semester_id = new_sem_id
            st.is_dropped = False
            st.save()
            messages.success(request, f"{st.admission_student.name} réinscrit avec succès.")
        return redirect('school_modules:class_capacity')

    q = (request.GET.get('q') or '').strip()
    students = Student.objects.select_related('admission_student', 'semester', 'ac_session')
    if q:
        students = students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )

    return render(request, 'school_modules/class_capacity.html', {
        'capacities': ClassCapacity.objects.select_related('department', 'ac_session').all(),
        'departments': Department.objects.all(),
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'semesters': Semester.objects.all(),
        'students': students[:60],
        'query': q,
    })


@login_required
def teacher_deadlines_view(request):
    """Saisie individuelle et groupée des dates d'expiration de moyennes par prof."""
    if request.method == 'POST':
        action = request.POST.get('action')
        trimestre = int(request.POST.get('trimestre', 1))
        deadline_date = request.POST.get('deadline_date')
        if not deadline_date:
            messages.error(request, 'Veuillez choisir une date limite.')
            return redirect('school_modules:teacher_deadlines')

        if action == 'single':
            TeacherGradeDeadline.objects.update_or_create(
                teacher_id=request.POST.get('teacher'),
                trimestre=trimestre,
                defaults={'deadline_date': deadline_date, 'is_locked': False},
            )
            messages.success(request, "Date d'expiration individuelle enregistrée.")
        elif action == 'bulk_all':
            count = 0
            for t in Teacher.objects.all():
                TeacherGradeDeadline.objects.update_or_create(
                    teacher=t,
                    trimestre=trimestre,
                    defaults={'deadline_date': deadline_date, 'is_locked': False},
                )
                count += 1
            messages.success(request, f"Date d'expiration appliquée à {count} professeur(s).")
        return redirect('school_modules:teacher_deadlines')

    return render(request, 'school_modules/teacher_deadlines.html', {
        'teachers': Teacher.objects.all(),
        'trimestres': TRIMESTRE_CHOICES,
        'deadlines': TeacherGradeDeadline.objects.select_related('teacher').all(),
    })



@login_required
def super_admin_hub_view(request):
    """Console Multi-Établissements réservée aux Super-Administrateurs."""
    if not request.user.is_superuser:
        messages.error(request, 'Accès refusé : réservé aux Super-Administrateurs.')
        return redirect('index_view')

    from django.db.models import Sum
    from django_school_management.accounts.views_school_auth import revoke_school_sessions
    from .models import SMSMessage, SchoolAccessCode, SchoolInvitation, TuitionPayment

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'create_school':
            name = (request.POST.get('name') or '').strip()
            custom_code = (request.POST.get('school_code') or '').strip()
            motto = (request.POST.get('motto') or '').strip()
            if name:
                code = custom_code if custom_code else SchoolAccessCode.generate_unique_code()
                if (
                    SchoolAccessCode.objects.filter(access_code__iexact=code).exists()
                    or InstituteProfile.objects.filter(school_code__iexact=code).exists()
                ):
                    messages.error(request, f"Le code d'accès {code} est déjà utilisé.")
                else:
                    inst = InstituteProfile.objects.create(
                        name=name,
                        school_code=code,
                        motto=motto,
                        active=True,
                        created_by=request.user,
                    )
                    code_obj = SchoolAccessCode.objects.create(
                        institute=inst,
                        access_code=code,
                        status=SchoolAccessCode.STATUS_ACTIVE,
                        created_by=request.user,
                    )
                    messages.success(
                        request,
                        f"Établissement « {name} » créé avec le code unique {code_obj.access_code} (UUID: {code_obj.internal_uuid}).",
                    )
            return redirect('school_modules:super_admin_hub')

        if action == 'set_active_school':
            school_id = request.POST.get('school_id')
            target = get_object_or_404(InstituteProfile, pk=school_id)
            target.active = True
            target.save(update_fields=['active'])
            code_obj, _ = SchoolAccessCode.objects.get_or_create(
                institute=target,
                defaults={
                    'access_code': target.school_code or SchoolAccessCode.generate_unique_code(),
                    'status': SchoolAccessCode.STATUS_ACTIVE,
                    'created_by': request.user,
                },
            )
            if code_obj.status != SchoolAccessCode.STATUS_ACTIVE:
                code_obj.status = SchoolAccessCode.STATUS_ACTIVE
                code_obj.save(update_fields=['status'])
            messages.success(request, f"Établissement {target.name} ({code_obj.access_code}) activé.")
            return redirect('school_modules:super_admin_hub')

        if action == 'suspend_school':
            school_id = request.POST.get('school_id')
            target = get_object_or_404(InstituteProfile, pk=school_id)
            target.active = False
            target.save(update_fields=['active'])
            SchoolAccessCode.objects.filter(institute=target).update(
                status=SchoolAccessCode.STATUS_SUSPENDED
            )
            revoked = revoke_school_sessions(target)
            messages.warning(
                request,
                f"Établissement {target.name} suspendu ({revoked} session(s) révoquée(s)).",
            )
            return redirect('school_modules:super_admin_hub')

        if action == 'revoke_code':
            school_id = request.POST.get('school_id')
            target = get_object_or_404(InstituteProfile, pk=school_id)
            SchoolAccessCode.objects.filter(institute=target).update(
                status=SchoolAccessCode.STATUS_REVOKED
            )
            revoked = revoke_school_sessions(target)
            messages.warning(
                request,
                f"Code d'accès de {target.name} révoqué ({revoked} session(s) fermée(s)).",
            )
            return redirect('school_modules:super_admin_hub')

        if action == 'regenerate_code':
            school_id = request.POST.get('school_id')
            target = get_object_or_404(InstituteProfile, pk=school_id)
            new_code = SchoolAccessCode.generate_unique_code()
            code_obj, _ = SchoolAccessCode.objects.update_or_create(
                institute=target,
                defaults={
                    'access_code': new_code,
                    'status': SchoolAccessCode.STATUS_ACTIVE,
                    'created_by': request.user,
                },
            )
            target.school_code = new_code
            target.active = True
            target.save(update_fields=['school_code', 'active'])
            messages.success(
                request,
                f"Nouveau code généré pour {target.name} : {code_obj.access_code} (aucune donnée scolaire perdue).",
            )
            return redirect('school_modules:super_admin_hub')

        if action == 'create_invitation':
            school_id = request.POST.get('school_id')
            email = (request.POST.get('email') or '').strip().lower()
            role = (request.POST.get('role') or 'teacher').strip()
            target = get_object_or_404(InstituteProfile, pk=school_id)
            if email:
                inv = SchoolInvitation.objects.create(
                    institute=target,
                    email=email,
                    role=role,
                    invited_by=request.user,
                )
                messages.success(
                    request,
                    f"Invitation créée pour {email} ({inv.get_role_display()}) — Lien : /account/invite/{inv.token}/",
                )
            return redirect('school_modules:super_admin_hub')

    institutes = InstituteProfile.objects.select_related('access_code_entry').all().order_by('-active', 'name')
    recent_invitations = SchoolInvitation.objects.select_related('institute').all()[:12]
    return render(request, 'school_modules/super_admin_hub.html', {
        'institutes': institutes,
        'recent_invitations': recent_invitations,
        'total_users': User.objects.count(),
        'total_superusers': User.objects.filter(is_superuser=True).count(),
        'total_students': Student.objects.count(),
        'total_teachers': Teacher.objects.count(),
        'total_payments': TuitionPayment.objects.filter(is_deleted=False).aggregate(s=Sum('amount'))['s'] or 0,
        'total_sms': SMSMessage.objects.count(),
    })


@login_required
def timetable_hub_view(request):
    """Gestion de l'emploi du temps hebdomadaire (Lundi - Samedi)."""
    from .models import TimetableSlot

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_slot':
            TimetableSlot.objects.create(
                day_of_week=int(request.POST.get('day_of_week', 1)),
                start_time=request.POST.get('start_time'),
                end_time=request.POST.get('end_time'),
                department_id=request.POST.get('department'),
                subject_id=request.POST.get('subject'),
                teacher_id=request.POST.get('teacher') or None,
                room=(request.POST.get('room') or '').strip(),
            )
            messages.success(request, "Créneau d'emploi du temps ajouté.")
        elif action == 'delete_slot':
            TimetableSlot.objects.filter(pk=request.POST.get('slot_id')).delete()
            messages.info(request, 'Créneau supprimé.')
        return redirect('school_modules:timetable_hub')

    selected_dept = request.GET.get('department') or ''
    slots = TimetableSlot.objects.select_related('department', 'subject', 'teacher').all()
    if selected_dept:
        slots = slots.filter(department_id=selected_dept)

    days_grouped = [
        (day_num, day_label, [s for s in slots if s.day_of_week == day_num])
        for day_num, day_label in TimetableSlot.DAY_CHOICES
    ]

    return render(request, 'school_modules/timetable_hub.html', {
        'days_grouped': days_grouped,
        'day_choices': TimetableSlot.DAY_CHOICES,
        'departments': Department.objects.all(),
        'subjects': Subject.objects.all(),
        'teachers': Teacher.objects.all(),
        'selected_dept': selected_dept,
    })
