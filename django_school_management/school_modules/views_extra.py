from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.db import transaction
from django.core.exceptions import ValidationError
from .workspace import management_required
from .planning import (
    UnavailabilityForm, can_manage_unavailability, courses_for, school_assignments, school_subjects,
    selected, suggest, teacher_blocks, visible_slots,
)
from django.shortcuts import get_object_or_404, redirect, render

from django_school_management.academics.models import AcademicSession, Semester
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


@management_required
def institute_info_view(request):
    """Ajout ou modification des informations clés de l'établissement."""
    if request.method == "GET":
        from .configuration import configure
        return configure(request)
    if not request.space.configure or (request.method == 'POST' and request.space.permissions and not request.space.permissions.can_edit):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    institute = request.space.school
    if request.method == 'POST' and institute:
        institute.name = request.POST.get('name', institute.name)
        if hasattr(institute, 'motto'):
            institute.motto = request.POST.get('motto', institute.motto)
        if hasattr(institute, 'site_title'):
            institute.site_title = request.POST.get('site_title', institute.site_title)
        institute.save(update_fields=['name', 'motto', 'site_title'])
        messages.success(request, "Informations de l’établissement mises à jour.")
    return redirect('school_modules:configuration')


@management_required
def login_history_view(request):
    """Historique des connexions utilisateurs."""
    q = (request.GET.get('q') or '').strip()
    logs = LoginAuditLog.objects.filter(user__institute=request.space.school, user__is_superuser=False).select_related('user')
    if q:
        logs = logs.filter(Q(user__username__icontains=q) | Q(ip_address__icontains=q))
    return render(request, 'school_modules/login_history.html', {
        'logs': logs[:100],
        'query': q,
    })


@management_required
def password_activation_view(request):
    """Activation / réinitialisation du mot de passe d'un utilisateur."""
    if request.method == 'POST':
        target = get_object_or_404(User, is_superuser=False, institute=request.space.school, pk=request.POST.get('user_id'))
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
        'users': User.objects.filter(institute=request.space.school, is_superuser=False).order_by('username'),
    })


@management_required
@transaction.atomic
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

        if subject_id:
            selected(school_subjects(request.space.school), subject_id)
        user = User.objects.create_user(
            institute=request.space.school,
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
        user.employee_or_student_id = f"PROF-{user.pk}"
        user.save(update_fields=['employee_or_student_id'])
        teacher = Teacher.objects.create(
            institute=request.space.school, created_by=request.user, employee_id=user.employee_or_student_id,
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
        'subjects': school_subjects(request.space.school),
        'designations': Designation.objects.all(),
    })


@management_required
def class_capacity_view(request):
    """Fixation des effectifs des classes & Réinscription d'élèves (menu_inscription.php)."""
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'set_capacity':
            dept_id = request.POST.get('department')
            sess_id = request.POST.get('ac_session') or None
            max_st = int(request.POST.get('max_students') or 50)
            ClassCapacity.objects.update_or_create(
                department=get_object_or_404(request.space.departments, pk=dept_id),
                ac_session_id=sess_id,
                defaults={'max_students': max_st, 'note': request.POST.get('note', '')},
            )
            messages.success(request, 'Effectif maximum de la classe enregistré.')
        elif action == 'reinscrire':
            st = get_object_or_404(request.space.students, pk=request.POST.get('student_id'))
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
    students = request.space.students.select_related('admission_student', 'semester', 'ac_session')
    if q:
        students = students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )

    return render(request, 'school_modules/class_capacity.html', {
        'capacities': ClassCapacity.objects.filter(department__institute=request.space.school).select_related('department', 'ac_session').all(),
        'departments': request.space.departments,
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'semesters': Semester.objects.all(),
        'students': students[:60],
        'query': q,
    })


@management_required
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
                teacher=get_object_or_404(request.space.teachers, pk=request.POST.get('teacher')),
                trimestre=trimestre,
                defaults={'deadline_date': deadline_date, 'is_locked': False},
            )
            messages.success(request, "Date d'expiration individuelle enregistrée.")
        elif action == 'bulk_all':
            count = 0
            for t in request.space.teachers:
                TeacherGradeDeadline.objects.update_or_create(
                    teacher=t,
                    trimestre=trimestre,
                    defaults={'deadline_date': deadline_date, 'is_locked': False},
                )
                count += 1
            messages.success(request, f"Date d'expiration appliquée à {count} professeur(s).")
        return redirect('school_modules:teacher_deadlines')

    return render(request, 'school_modules/teacher_deadlines.html', {
        'teachers': request.space.teachers,
        'trimestres': TRIMESTRE_CHOICES,
        'deadlines': TeacherGradeDeadline.objects.filter(teacher__institute=request.space.school).select_related('teacher').all(),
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
            target._allow_school_code_change = True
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
    """Emploi du temps hebdomadaire partagé entre enseignants et élèves."""
    from django.core.exceptions import PermissionDenied
    from django.urls import reverse
    from urllib.parse import urlencode
    from .forms import TimetableForm
    from .models import TimetableSlot
    from .workspace import workspace

    space = workspace(request)
    if not (space.academic or space.role == 'student') or 'emploi_du_temps' in space.denied:
        raise PermissionDenied
    can_edit = space.management or space.role in ('academic_officer', 'directeur_etudes')
    if request.method == 'GET' and 'continuite' in request.GET:
        from .continuity import continuity_view
        return continuity_view(request, space, can_edit)
    personal = space.role in ('teacher', 'student')
    action = request.POST.get('action')
    managing_blocks = can_manage_unavailability(space)
    block_actions = ('add_unavailability', 'edit_unavailability', 'delete_unavailability')
    if request.method == 'POST' and not (managing_blocks if action in block_actions else can_edit):
        raise PermissionDenied

    departments = space.departments.order_by('name')
    teachers = space.teachers.order_by('name')
    school_slots = TimetableSlot.objects.filter(department__institute=space.school)
    slots = visible_slots(space)
    filters = {}
    if request.GET.get('department') and space.role != 'student':
        filters['department'] = selected(departments, request.GET['department']).pk
    if request.GET.get('teacher') and not personal:
        filters['teacher'] = selected(teachers, request.GET['teacher']).pk
    destination = reverse('school_modules:timetable_hub')
    if filters:
        destination += '?' + urlencode(filters)
    visible = slots.filter(**filters).select_related('department', 'teacher', 'subject')
    context = {}
    if managing_blocks:
        blocked = teacher_blocks(space)
        block_url = destination + ('&' if filters else '?') + 'availability=1'
        editing = request.GET.get('edit_block')
        initial = {'teacher': filters.get('teacher'), 'day_of_week': 1, 'start_time': '08:00', 'end_time': '09:00'}
        if space.role == 'teacher':
            initial['teacher'] = teachers.first()
        with transaction.atomic():
            if action in block_actions:
                InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
            block = None
            if action in ('edit_unavailability', 'delete_unavailability'):
                block = selected(blocked, request.POST.get('block_id'))
            elif editing and not action:
                block = selected(blocked, editing)
            if block and space.role == 'teacher' and block.created_by_id != request.user.pk:
                raise PermissionDenied
            if action == 'delete_unavailability':
                block.delete()
                messages.info(request, 'Indisponibilité retirée.')
                return redirect(block_url)
            form = UnavailabilityForm(
                request.POST if action in block_actions else None, instance=block, space=space,
                initial=None if block else initial,
            )
            if form.is_valid():
                saved = form.save(commit=False)
                if not saved.pk:
                    saved.created_by = request.user
                saved.save()
                messages.success(request, 'Indisponibilité hebdomadaire enregistrée.')
                return redirect(block_url)
        if filters.get('teacher'):
            blocked = blocked.filter(teacher_id=filters['teacher'])
        context.update(
            unavailable=blocked, block_form=form, editing_block=block, block_url=block_url,
            show_blocks=bool(editing or request.GET.get('availability') or form.is_bound),
            my_blocks=space.role == 'teacher',
        )

    if can_edit:
        params = request.POST if request.method == 'POST' else request.GET
        with transaction.atomic():
            if request.method == 'POST':
                InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
            if action == 'delete_slot':
                selected(visible, request.POST.get('slot_id')).delete()
                messages.info(request, 'Créneau supprimé.')
                return redirect(destination)
            if action == 'add_slot':
                data = request.POST.copy()
                if data.get('assignment'):
                    course = selected(school_assignments(space.school), data['assignment'])
                    data['department'] = course.department_id or (course.batch and course.batch.department_id)
                    data['teacher'] = course.teacher_id
                    data['subject'] = course.subject_id
                form = TimetableForm(data, school=space.school)
                if form.is_valid():
                    form.save()
                    messages.success(request, 'Créneau ajouté.')
                    return redirect(destination)
                messages.error(request, ' '.join(error for errors in form.errors.values() for error in errors))

            courses = courses_for(school_assignments(space.school))
            if filters.get('teacher'):
                courses = [a for a in courses if a.teacher_id == filters['teacher']]
            if filters.get('department'):
                courses = [a for a in courses if (a.department_id or a.batch.department_id) == filters['department']]
            chosen = params.get('assignment', '')
            target = params.get('target', '1')
            duration = params.get('duration', '60')
            room = params.get('room', '').strip()
            context.update(durations=('45', '60', '90', '120'), courses=courses, chosen=chosen, target=target, duration=duration, room=room)
            if chosen or action in ('preview', 'publish', 'add_slot'):
                batch = [a for a in courses if str(a.pk) == chosen] if chosen else courses
                if not batch:
                    messages.error(request, 'Sélectionnez une affectation disponible.')
                elif target not in ('1', '2', '3', '4', '5', '6') or duration not in ('45', '60', '90', '120') or len(room) > 50:
                    messages.error(request, 'Vérifiez la durée, le nombre de séances et la salle.')
                else:
                    proposals, missing, digest = suggest(batch, school_slots, int(target), int(duration), room)
                    if action == 'publish':
                        if proposals and request.POST.get('digest') == digest:
                            try:
                                TimetableSlot.objects.bulk_create(proposals)
                            except ValidationError as exc:
                                messages.error(request, ' '.join(exc.messages) + " Aucune séance publiée.")
                                return redirect(destination)
                            messages.success(request, f'{len(proposals)} séance(s) publiée(s).')
                            return redirect(destination)
                        messages.warning(request, 'Le planning a changé. Vérifiez le nouvel aperçu.')
                    context.update(proposals=proposals, missing=missing, digest=digest, preview=True)

    week = list(visible)
    minutes = sum((s.end_time.hour - s.start_time.hour) * 60 + s.end_time.minute - s.start_time.minute for s in week)
    context.update(
        days_grouped=[(n, label, [s for s in week if s.day_of_week == n]) for n, label in TimetableSlot.DAY_CHOICES],
        day_choices=TimetableSlot.DAY_CHOICES, can_edit_schedule=can_edit, personal=personal,
        departments=departments if space.role != 'student' else [],
        teachers=teachers if not personal else [], selected_dept=filters.get('department'),
        selected_teacher=filters.get('teacher'), slots_count=len(week), weekly_hours=f'{minutes // 60} h {minutes % 60:02}',
        subjects={s.subject_id: s.subject for s in week}.values(), teacher_count=len({s.teacher_id for s in week if s.teacher_id}),
        class_count=len({s.department_id for s in week}), management=space.management,
    )
    return render(request, 'school_modules/timetable_hub.html', context)
