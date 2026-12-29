from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.db.models import Q
from django.db import transaction
from django.core.exceptions import PermissionDenied, ValidationError
from .role_policy import invitation_roles
from .workspace import management_required
from .deadlines import teacher_deadlines_view as teacher_deadlines_view
from .catalogue_enseignants import create_teacher_account_view
from .patrimoine_models import Condition, Room, TimetablePeriod
from .planning_salles import add_warnings, lesson_durations
from .planning import (
    UnavailabilityForm, can_manage_unavailability, courses_for, planning_assignments, school_subjects,
    selected, suggest, teacher_blocks, visible_slots,
)
from django.shortcuts import redirect, render

from django_school_management.academics.models import AcademicSession, Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student
from django_school_management.teachers.models import Teacher

from .models import (
    ClassCapacity,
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
        name = request.POST.get('name', institute.name).strip()
        site_title = request.POST.get('site_title', institute.site_title) or ''
        if not name or len(name) > institute._meta.get_field('name').max_length or len(
                site_title) > institute._meta.get_field('site_title').max_length:
            messages.error(request, "Renseignez le nom de l’établissement sans dépasser la longueur autorisée.")
            return redirect('school_modules:configuration')
        institute.name = name
        if hasattr(institute, 'motto'):
            institute.motto = request.POST.get('motto', institute.motto)
        if hasattr(institute, 'site_title'):
            institute.site_title = site_title
        institute.save(update_fields=['name', 'motto', 'site_title'])
        messages.success(request, "Informations de l’établissement mises à jour.")
    return redirect('school_modules:configuration')


@management_required
def login_history_view(request):
    """Historique des connexions utilisateurs."""
    q = (request.GET.get('q') or '').strip()
    from .models import PageVisit
    from .visits import label, logins

    logs = logins(request.space.school)
    if q:
        logs = logs.filter(Q(user__username__icontains=q) | Q(ip_address__icontains=q))
    visits = PageVisit.objects.filter(institute=request.space.school).select_related('user')
    if q:
        visits = visits.filter(user__username__icontains=q)
    visits = list(visits[:100])
    for visit in visits:
        visit.page = label(visit.route)
    return render(request, 'school_modules/login_history.html', {
        'visits': visits,
        'logs': logs[:100],
        'query': q,
    })


def _password_targets(request):
    """Son propre compte et les agents de l'école : jamais un autre compte de direction ni un compte partagé."""
    from .models import UserSchoolMembership
    from .role_policy import DIRECTION

    school = request.space.school
    protected = UserSchoolMembership.objects.filter(
        Q(institute=school, role__in=DIRECTION) | Q(institute=school, is_active=False)
        | (~Q(institute=school) & Q(is_active=True))
    ).values('user_id')
    others = User.objects.filter(institute=school, is_superuser=False).exclude(
        Q(is_staff=True) | Q(requested_role__in=DIRECTION) | Q(pk__in=protected))
    return User.objects.filter(
        Q(pk__in=others.values('pk')) | Q(pk=request.user.pk, institute=school, is_superuser=False)
    ).order_by('username')


@management_required
def password_activation_view(request):
    """Activation / réinitialisation du mot de passe d'un utilisateur."""
    if request.method == 'POST':
        target = selected(_password_targets(request), request.POST.get('user_id'))
        new_pw = (request.POST.get('new_password') or '').strip()
        confirm_pw = (request.POST.get('confirm_password') or '').strip()
        try:
            validate_password(new_pw, target)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
            return redirect('school_modules:password_activation')
        if new_pw != confirm_pw:
            messages.error(request, 'Les deux mots de passe ne correspondent pas.')
        else:
            reopened = not target.is_active
            target.set_password(new_pw)
            target.is_active = True
            target.save()
            messages.success(request, f"Nouveau mot de passe activé pour {target.username}." + (
                ' Ce compte était révoqué : il peut de nouveau se connecter.' if reopened else ''))
        return redirect('school_modules:password_activation')

    return render(request, 'school_modules/password_activation.html', {
        'users': _password_targets(request),
    })


class CapacityForm(forms.Form):
    department = forms.ModelChoiceField(queryset=None)
    ac_session = forms.ModelChoiceField(queryset=AcademicSession.objects.all(), required=False)
    max_students = forms.IntegerField(min_value=1, max_value=2147483647)
    note = forms.CharField(max_length=200, required=False)

    def __init__(self, departments, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['department'].queryset = departments


@management_required
def class_capacity_view(request):
    """Limiter les classes et leurs plafonds au cycle choisi dans l’école."""
    from .views_stats_inscription import CAPACITY_CYCLES, capacity_cycle

    cycle = request.GET.get('cycle', request.POST.get('cycle', ''))
    departments = request.space.populated_departments()
    present = {capacity_cycle(name) for name in departments.values_list('name', flat=True)} | {cycle}
    if cycle:
        ids = [pk for pk, name in departments.values_list('pk', 'name') if capacity_cycle(name) == cycle]
        departments = departments.filter(pk__in=ids)
    if request.method == 'POST':
        action = request.POST.get('action')
        if not action and cycle in CAPACITY_CYCLES:
            return redirect(reverse('school_modules:class_capacity') + '?' + urlencode({'cycle': cycle}))
        if action == 'set_capacity':
            form = CapacityForm(departments, request.POST)
            if form.is_valid():
                data = form.cleaned_data
                ClassCapacity.objects.update_or_create(
                    department=data['department'], ac_session=data['ac_session'],
                    defaults={'max_students': data['max_students'], 'note': data['note']},
                )
                messages.success(request, 'Effectif maximum de la classe enregistré.')
            else:
                messages.error(request, 'Vérifiez la classe, l’année, le plafond positif et la limite de 200 caractères.')
            url = reverse('school_modules:class_capacity')
            return redirect(url + ('?' + urlencode({'cycle': cycle}) if cycle else ''))
        elif action == 'reinscrire':
            st = selected(request.space.students, request.POST.get('student_id'))
            session_id = request.POST.get('ac_session') or ''
            semester_id = request.POST.get('semester') or ''
            if (session_id and session_id != str(st.ac_session_id)) or not semester_id:
                # Le passage d'année exige moyenne annuelle, décision du conseil et place disponible.
                messages.info(request, 'Vérifiez les résultats annuels puis validez la réinscription.')
                return redirect('school_modules:reinscription_ancien_detail', student_id=st.pk)
            st.semester = selected(Semester.objects, semester_id)
            st.save(update_fields=['semester'])
            messages.success(request, f"Période de {st.admission_student.name} mise à jour.")
        return redirect('school_modules:class_capacity')

    q = (request.GET.get('q') or '').strip()
    students = request.space.students.select_related('admission_student', 'semester', 'ac_session')
    if q:
        students = students.filter(
            Q(admission_student__name__icontains=q) | Q(registration_number__icontains=q)
        )

    return render(request, 'school_modules/class_capacity.html', {
        'cycles': {key: label for key, label in CAPACITY_CYCLES.items() if key in present},
        'cycle': cycle,
        'capacities': ClassCapacity.objects.filter(department__in=departments).select_related('department', 'ac_session').all(),
        'departments': departments,
        'sessions': AcademicSession.objects.all().order_by('-year'),
        'semesters': Semester.objects.all(),
        'students': students[:60],
        'query': q,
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
            target = selected(InstituteProfile.objects, school_id)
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
            target = selected(InstituteProfile.objects, school_id)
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
            target = selected(InstituteProfile.objects, school_id)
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
            target = selected(InstituteProfile.objects, school_id)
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
            target = selected(InstituteProfile.objects, school_id)
            if role not in dict(invitation_roles()):
                raise PermissionDenied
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
        'recent_invitations': recent_invitations, 'invitation_roles': invitation_roles(),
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
    if not space.can_plan:
        raise PermissionDenied
    can_edit = space.planner
    if request.method == 'GET' and 'continuite' in request.GET:
        from .continuity import continuity_view
        return continuity_view(request, space, can_edit)
    personal = space.role in ('teacher', 'student')
    action = request.POST.get('action')
    managing_blocks = can_manage_unavailability(space)
    block_actions = ('add_unavailability', 'edit_unavailability', 'delete_unavailability')
    if request.method == 'POST' and not (managing_blocks if action in block_actions else can_edit):
        raise PermissionDenied

    departments = space.populated_departments()
    teachers = space.teachers.order_by('name')
    school_slots = TimetableSlot.objects.filter(department__institute=space.school)
    slots = visible_slots(space)
    filter_subjects = school_subjects(space.school)
    if personal:
        filter_subjects = filter_subjects.filter(pk__in=slots.values('subject_id'))
    selections = {}
    if request.GET.get('subject'):
        selections['subject'] = selected(filter_subjects, request.GET['subject'])
    if request.GET.get('department') and space.role != 'student':
        selections['department'] = selected(departments, request.GET['department'])
    if request.GET.get('teacher') and not personal:
        selections['teacher'] = selected(teachers, request.GET['teacher'])
    subject_filter = selections.get('subject')
    filters = {key: item.pk for key, item in selections.items()}
    base_url = reverse('school_modules:timetable_hub')

    def schedule_url(params):
        return base_url + ('?' + urlencode(params) if params else '')

    destination = schedule_url(filters)
    active_filters = [
        (item.name, schedule_url({key: pk for key, pk in filters.items() if key != removed}))
        for removed, item in selections.items()
    ]
    visible = slots.filter(**filters).select_related('department', 'teacher', 'subject')
    can_delete = not space.permissions or space.permissions.can_delete
    context = dict(can_create_schedule=space.can_create_schedule,
                   can_delete_schedule=can_edit and can_delete, can_print_schedule=space.can_print,
                   can_delete_block=can_delete, can_edit_block=space.can_edit,
                   filter_subjects=filter_subjects, subject_filter=subject_filter)
    if space.can_print:
        from .planning import pdf_targets
        if personal:
            context['pdf_classes'], context['pdf_teachers'] = pdf_targets(space)
        else:
            context.update(pdf_classes=departments, pdf_teachers=teachers,
                           pdf_rooms=Room.objects.filter(institute=space.school))
    if managing_blocks:
        blocked = teacher_blocks(space)
        if filters.get('teacher'):
            blocked = blocked.filter(teacher_id=filters['teacher'])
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
                if not space.can_edit:
                    raise PermissionDenied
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
            if filters.get('teacher'):
                form.fields['teacher'].queryset = teachers.filter(pk=filters['teacher'])
            if form.is_valid():
                saved = form.save(commit=False)
                if not saved.pk:
                    saved.created_by = request.user
                saved.save()
                messages.success(request, 'Indisponibilité hebdomadaire enregistrée.')
                return redirect(block_url)
        context.update(
            show_block_form=space.can_edit if block else space.can_create,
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
                    course = selected(planning_assignments(space), data['assignment'])
                    data['department'] = course.department_id or (course.batch and course.batch.department_id)
                    data['teacher'] = course.teacher_id
                    data['subject'] = course.subject_id
                if any(str(data.get(key)) != str(value) for key, value in filters.items()):
                    raise PermissionDenied('Le cours ne correspond pas à la sélection affichée.')
                form = TimetableForm(data, space=space)
                if form.is_valid():
                    saved = form.save()
                    messages.success(request, 'Créneau ajouté.')
                    for warning in add_warnings(space.school, space.session, [saved]):
                        messages.warning(request, warning)
                    return redirect(destination)
                messages.error(request, ' '.join(dict.fromkeys(
                    error for errors in form.errors.values() for error in errors)))

            courses = courses_for(planning_assignments(space))
            if filters.get('teacher'):
                courses = [a for a in courses if a.teacher_id == filters['teacher']]
            if filters.get('department'):
                courses = [a for a in courses if (a.department_id or a.batch.department_id) == filters['department']]
            if subject_filter:
                courses = [a for a in courses if a.subject_id == subject_filter.pk]
            chosen = params.get('assignment', '')
            target = params.get('target', '1')
            durations, usual = lesson_durations(space.school)
            duration = params.get('duration', usual)
            room = params.get('room', '').strip()
            known_rooms = Room.objects.filter(institute=space.school, kind__in=Room.TEACHING).exclude(condition=Condition.OUT)
            context.update(durations=durations, known_rooms=known_rooms,
                           own_periods=TimetablePeriod.objects.filter(institute=space.school).exists(), courses=courses, chosen=chosen, target=target, duration=duration, room=room)
            if chosen or action in ('preview', 'publish', 'add_slot'):
                batch = [a for a in courses if str(a.pk) == chosen] if chosen else courses
                if not batch:
                    messages.error(request, 'Sélectionnez une affectation disponible.')
                elif target not in ('1', '2', '3', '4', '5', '6') or duration not in durations or len(room) > 50:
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
                            for warning in add_warnings(space.school, space.session, proposals)[:5]:
                                messages.warning(request, warning)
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
        class_count=len({s.department_id for s in week}), management=space.management and 'profs' not in space.denied,
        assignment_query=urlencode(filters), active_filters=active_filters,
    )
    return render(request, 'school_modules/timetable_hub.html', context)
