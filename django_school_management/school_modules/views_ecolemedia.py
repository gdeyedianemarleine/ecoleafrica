"""
Vues métier des 5 modules complémentaires inspirés de membres.ecolemedia.net :
1. Cahier de texte numérique (`cahier_de_texte_view`)
2. Devoirs & Notifications Devoirs (`devoirs_notifications_view`)
3. Transfert d'élèves entre établissements (`transferts_eleves_view`)
4. Répartition automatique équilibrée des élèves en classes (`repartition_auto_view`)
5. Actualisation élèves & Contrôle qualité DESPS (`actualisation_eleves_view`)
6. Paramètre pédagogique : Inclusion de la note de conduite dans la moyenne (`toggle_conduite_moyenne_view`)
"""

from collections import Counter
from decimal import Decimal

from django import forms
from django.core.paginator import Paginator

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.core.exceptions import PermissionDenied, ValidationError
from .workspace import workspace
from .planning import school_subjects, school_assignments, selected
from .services import calculate_sms_segments
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Student

from .models import (
    CLASS_INDICES_ALPHA,
    CLASS_INDICES_NUMERIC,
    STATUT_ELEVE_CHOICES,
    CahierDeTexteEntry,
    DevoirMaison,
    SMSMessage,
    SchoolModuleSettings,
    StudentExtendedProfile,
    StudentTransferRequest,
)
from .transfers import accept, class_choices, to_process as transfers_to_process


def _can_teach(space):
    return space.management or space.role in ('teacher', 'academic_officer', 'directeur_etudes')


def _assignments(space, departments):
    """Une option par classe, matière et professeur, indépendamment des trimestres."""
    rows = school_assignments(space.school)
    if space.session:
        rows = rows.filter(Q(batch=None) | Q(batch__year=space.session))
    if space.role == 'teacher':
        if not space.user.employee_or_student_id or space.teachers.count() != 1:
            return {}
        rows = rows.filter(teacher__in=space.teachers)
    options = {}
    for row in rows:
        dept = row.department or (row.batch and row.batch.department)
        if not dept or dept.pk not in departments or (row.batch and row.batch.department_id != dept.pk):
            continue
        options[(dept.pk, row.subject_id, row.teacher_id)] = (dept, row.subject, row.teacher)
    return options


def _records(space, departments, options, model):
    records = model.objects.filter(
        Q(teacher=None) | Q(teacher__institute=space.school),
        department_id__in=departments, subject__in=school_subjects(space.school),
    )
    if space.role == 'teacher':
        allowed = Q(pk__in=[])
        for department, subject, teacher in options:
            allowed |= Q(department_id=department, subject_id=subject) & (
                Q(teacher_id=teacher) | Q(teacher=None, created_by=space.user)
            )
        records = records.filter(allowed)
    return records.select_related('department', 'teacher', 'subject')


class _CourseForm(forms.Form):
    assignment = forms.ChoiceField(label='Classe · Matière · Enseignant')
    title = forms.CharField(label='Intitulé', max_length=200)

    def __init__(self, *args, options, school, **kwargs):
        super().__init__(*args, **kwargs)
        self.options = {'-'.join(map(str, ids)): row for ids, row in options.items()}
        self.fields['assignment'].choices = [('', 'Choisir une affectation')] + [
            (key, f'{dept.name} · {subject.name} · {teacher.name}')
            for key, (dept, subject, teacher) in self.options.items()
        ]
        self.calendar = getattr(school, 'configuration_ecole', None)

    def clean(self):
        data = super().clean()
        key = self.date_key
        day = data.get(key)
        if day:
            if self.calendar and ((self.calendar.rentree and day < self.calendar.rentree)
                                  or (self.calendar.fin and day > self.calendar.fin)):
                self.add_error(key, 'Choisissez une date comprise entre la rentrée et la fin des cours.')
            elif key == 'due_date' and day < timezone.localdate():
                self.add_error(key, 'La date limite ne peut pas être passée.')
            elif key == 'session_date' and day > timezone.localdate():
                self.add_error(key, 'La séance doit avoir déjà eu lieu.')
        return data

    def save(self, model, user):
        data = dict(self.cleaned_data)
        department, subject, teacher = self.options[data.pop('assignment')]
        return model.objects.create(created_by=user, department=department, subject=subject, teacher=teacher, **data)


class LessonForm(_CourseForm):
    date_key = 'session_date'
    session_date = forms.DateField(label='Date de la séance', initial=timezone.localdate,
                                   widget=forms.DateInput(format='%Y-%m-%d', attrs={'type':'date'}))
    duration_hours = forms.DecimalField(label='Durée en heures', initial=1, min_value=Decimal('0.1'),
                                        max_value=24, max_digits=4, decimal_places=1)
    lesson_content = forms.CharField(label='Contenu de la séance', widget=forms.Textarea(attrs={'rows':3}))
    homework_assigned = forms.CharField(label='Travail à faire (facultatif)', required=False,
                                         widget=forms.Textarea(attrs={'rows':2}))


class HomeworkForm(_CourseForm):
    date_key = 'due_date'
    devoir_type = forms.ChoiceField(label='Type de devoir', choices=DevoirMaison.TYPE_CHOICES, initial='devoir_maison')
    due_date = forms.DateField(label='Date limite', widget=forms.DateInput(format='%Y-%m-%d', attrs={'type':'date'}))
    instructions = forms.CharField(label='Consignes', widget=forms.Textarea(attrs={'rows':3}))
    notify_parents = forms.BooleanField(label='Afficher dans l’espace Parents', required=False, initial=True)


def _prepare_notifications(request, space, homework, options):
    if not space.can_edit or 'sms' in space.denied or not homework.notify_parents:
        raise PermissionDenied
    if homework.is_notified or homework.due_date < timezone.localdate():
        messages.warning(request, 'Ce devoir a déjà été notifié ou sa date limite est passée.')
        return
    if (homework.department_id, homework.subject_id, homework.teacher_id) not in options:
        messages.error(request, 'L’affectation de ce devoir n’est plus active.')
        return
    students = space.current_students.filter(
        admission_student__choosen_department=homework.department,
    ).select_related('extended_profile', 'admission_student')
    body = (f'[DEVOIR {homework.department.name}] {homework.subject.name} — {homework.title} '
            f'(pour le {homework.due_date:%d/%m/%Y}).')
    pending = []
    for student in students:
        profile = getattr(student, 'extended_profile', None)
        phone = (getattr(profile, 'whatsapp_correspondant', '') or student.guardian_mobile or '').strip()
        if phone:
            pending.append(SMSMessage(
                direction='outbound', category='devoir', student=student, institute=space.school,
                recipient_phone=phone[:30], recipient_name=student.admission_student.name[:120],
                body=body, sms_count=calculate_sms_segments(body)['segments'], status='pending', sent_by=request.user,
            ))
    if not pending:
        messages.warning(request, 'Aucun destinataire avec un numéro de téléphone dans cette classe.')
        return
    SMSMessage.objects.bulk_create(pending)
    homework.is_notified = True
    homework.save(update_fields=['is_notified'])
    messages.success(request, f'{len(pending)} notification(s) en attente d’envoi.')


def _teaching_page(request, model, form_type, route):
    space = workspace(request)
    if not space.can_grade:
        raise PermissionDenied
    writing = request.method == 'POST'
    if writing:
        if not _can_teach(space):
            raise PermissionDenied
        InstituteProfile.objects.select_for_update().get(pk=space.school.pk)
    departments = {d.pk: d for d in space.populated_departments()}
    options = _assignments(space, departments)
    records = _records(space, departments, options, model)
    homework = model is DevoirMaison
    data = None
    if writing:
        action = request.POST.get('action', 'add')
        if action in ('delete', 'notify'):
            key = 'devoir_id' if homework else 'entry_id'
            row = selected(records.select_for_update(of=('self',)), request.POST.get(key))
            if space.role == 'teacher' and row.created_by_id != request.user.pk:
                raise PermissionDenied
            if action == 'delete':
                if space.permissions and not space.permissions.can_delete:
                    raise PermissionDenied
                row.delete()
                messages.info(request, 'Devoir supprimé.' if homework else 'Séance supprimée.')
            elif homework:
                _prepare_notifications(request, space, row, options)
            else:
                raise PermissionDenied
            return redirect('school_modules:' + route)
        if action not in ('add', 'create') or not space.can_create:
            raise PermissionDenied
        data = request.POST.copy()
        # Compatibilité des formulaires ouverts avant la sélection unique d’affectation.
        if 'assignment' not in data and data.get('department') and data.get('subject'):
            matches = [ids for ids in options if str(ids[0]) == data['department']
                       and str(ids[1]) == data['subject']
                       and (not data.get('teacher') or str(ids[2]) == data['teacher'])]
            if len(matches) != 1:
                raise PermissionDenied
            data['assignment'] = '-'.join(map(str, matches[0]))
            data.setdefault('duration_hours', '1')
            data.setdefault('devoir_type', 'devoir_maison')
    subjects = {s.pk: s for _, s, _ in options.values()}
    if space.role == 'teacher':
        departments = {d.pk: d for d, _, _ in options.values()}
    else:
        subjects.update({s.pk: s for s in school_subjects(space.school)})
    dept = request.GET.get('department', '')
    subject = request.GET.get('subject', '')
    if dept:
        records = records.filter(department_id=dept) if dept in map(str, departments) else records.none()
    if subject:
        records = records.filter(subject_id=subject) if subject in map(str, subjects) else records.none()
    choices = [ids for ids in options if (not dept or dept == str(ids[0]))
               and (not subject or subject == str(ids[1]))]
    initial = {'assignment': '-'.join(map(str, choices[0]))} if len(choices) == 1 else {}
    form = form_type(data, options=options, school=space.school, initial=initial)
    today = timezone.localdate()
    form.fields[form.date_key].widget.attrs['min' if homework else 'max'] = today.isoformat()
    if writing and form.is_valid():
        form.save(model, request.user)
        messages.success(request, 'Devoir programmé.' if homework else 'Séance enregistrée.')
        return redirect('school_modules:' + route)
    if homework:
        records = records.annotate(past=Q(due_date__lt=today)).order_by('past', 'due_date', 'pk')
    page = Paginator(records, 20).get_page(request.GET.get('page'))
    return render(request, f'school_modules/{route}.html', {
        'page_obj': page, 'form': form, 'homework': homework, 'today': today,
        'departments': sorted(departments.values(), key=lambda d:d.name),
        'subjects': sorted(subjects.values(), key=lambda s:s.name),
        'dept_filter': dept, 'subj_filter': subject, 'has_assignment': bool(options),
        'can_post': _can_teach(space) and space.can_create,
        'can_remove': _can_teach(space) and (not space.permissions or space.permissions.can_delete),
        'can_notify': _can_teach(space) and space.can_edit and 'sms' not in space.denied,
    })


@login_required
@transaction.atomic
def cahier_de_texte_view(request):
    return _teaching_page(request, CahierDeTexteEntry, LessonForm, 'cahier_de_texte')


@login_required
@transaction.atomic
def devoirs_notifications_view(request):
    return _teaching_page(request, DevoirMaison, HomeworkForm, 'devoirs_notifications')


@login_required
@transaction.atomic
def transferts_eleves_view(request):
    """Demandes de transfert d'élèves entre établissements (envoi / réception / validation)."""
    space = workspace(request)
    destinations = InstituteProfile.objects.filter(active=True).exclude(pk=space.school.pk)
    transfers = StudentTransferRequest.objects.filter(Q(from_institute=space.school) | Q(to_institute=space.school))
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_transfer':
            student_id = request.POST.get('student_id')
            from_id = request.POST.get('from_institute')
            to_id = request.POST.get('to_institute')
            reason = (request.POST.get('reason') or '').strip()
            if from_id and from_id != str(space.school.pk):
                raise PermissionDenied
            if student_id and to_id:
                student = selected(space.students.select_for_update(of=('self',)), student_id)
                selected(destinations, to_id)
                if transfers.filter(student=student, status=StudentTransferRequest.STATUS_PENDING).exists():
                    messages.warning(request, 'Une demande est déjà en attente pour cet élève.')
                    return redirect('school_modules:transferts_eleves')
                StudentTransferRequest.objects.create(
                    student_id=student_id,
                    from_institute=space.school,
                    to_institute_id=to_id,
                    reason=reason,
                    requested_by=request.user,
                )
                messages.success(request, "Demande de transfert d'élève enregistrée et transmise.")
            else:
                messages.error(request, "Veuillez choisir un élève et deux établissements distincts.")
            return redirect('school_modules:transferts_eleves')

        if action in ('approve', 'reject'):
            tr = selected(transfers_to_process(space.school).select_for_update(), request.POST.get('transfer_id'))
            name = Student._base_manager.select_related('admission_student').get(pk=tr.student_id).admission_student.name
            if action == 'reject':
                tr.status = StudentTransferRequest.STATUS_REJECTED
                tr.processed_by, tr.processed_at = request.user, timezone.now()
                tr.save(update_fields=['status', 'processed_by', 'processed_at'])
                messages.warning(request, f"Transfert de {name} refusé. L’élève reste dans son école.")
                return redirect('school_modules:transferts_eleves')
            try:
                with transaction.atomic():
                    student, reused = accept(
                        space, tr, request.POST.get('niveau_label', ''), request.POST.get('classe_indice', ''),
                        request.POST.get('statut_affecte', ''), request.user)
            except ValidationError as exc:
                messages.error(request, ' '.join(exc.messages))
            else:
                messages.success(request, f"{name} rejoint votre école en {student.batch.department.name}"
                                 + (' : son dossier existant a été repris.' if reused else '.'))
            return redirect('school_modules:transferts_eleves')

    _, levels, indices = class_choices(space.school)
    return render(request, 'school_modules/transferts_eleves.html', {
        'school': space.school,
        'transfers': transfers.select_related(
            'student__admission_student', 'from_institute', 'to_institute', 'new_student__batch__department'
        ).order_by('-created')[:60],
        'to_process': transfers_to_process(space.school).select_related(
            'student__admission_student__choosen_department', 'from_institute').order_by('created'),
        'levels': levels, 'indices': indices, 'statuses': STATUT_ELEVE_CHOICES,
        'students': space.current_students.select_related('admission_student').order_by('admission_student__name', 'pk'),
        'institutes': destinations.order_by('name'),
    })


@login_required
@transaction.atomic
def repartition_auto_view(request):
    """Répartition automatique et équilibrée des élèves en classes (indices 1..N ou A..Z)."""
    space = workspace(request)
    departments = space.populated_departments()
    selected_dept_id = request.POST.get('department') or request.GET.get('department') or ''
    summary = []

    if request.method == 'POST' and selected_dept_id:
        dept = selected(departments, selected_dept_id)
        naming_style = request.POST.get('naming_style') or 'numeric'  # numeric (1..20) or alpha (A..M)
        pool = CLASS_INDICES_NUMERIC if naming_style == 'numeric' else CLASS_INDICES_ALPHA
        requested = request.POST.get('num_classes') or '2'
        if not requested.isdecimal() or len(requested) > 3 or not 1 <= int(requested) <= len(pool):
            messages.error(request, f'Indiquez un nombre de classes entre 1 et {len(pool)}.')
            return redirect(f'{request.path}?department={dept.pk}')
        num_classes = int(requested)
        indices = pool[:num_classes]

        # Tri par genre puis nom pour équilibrer garçons/filles en serpentin (round-robin)
        students = list(
            space.current_students.filter(admission_student__choosen_department=dept)
            .select_related('admission_student')
            .order_by('admission_student__gender', 'admission_student__name')
        )
        counts = {idx: 0 for idx in indices}
        for i, st in enumerate(students):
            chosen_idx = indices[i % num_classes]
            ext, _ = StudentExtendedProfile.objects.get_or_create(student=st)
            ext.niveau_label = dept.name
            ext.classe_indice = chosen_idx
            ext.save(update_fields=['niveau_label', 'classe_indice'])
            counts[chosen_idx] += 1

        messages.success(
            request,
            f"{len(students)} élève(s) de {dept.name} réparti(s) équitablement dans {num_classes} classe(s) ({', '.join(indices)}).",
        )
        return redirect(f"{request.path}?department={dept.pk}")

    # Aperçu actuel par niveau / indice
    if selected_dept_id:
        dept = departments.filter(pk=selected_dept_id).first() if (
            selected_dept_id.isdecimal() and len(selected_dept_id) < 19) else None
        if dept:
            profiles = StudentExtendedProfile.objects.filter(
                student__in=space.current_students, student__admission_student__choosen_department=dept
            ).select_related('student__admission_student')
            grouped = {}
            for p in profiles:
                idx = p.classe_indice or 'Non attribué'
                grouped.setdefault(idx, {'total': 0, 'boys': 0, 'girls': 0})
                grouped[idx]['total'] += 1
                g = (p.student.admission_student.gender or '').lower()
                if g in ('male', 'm'):
                    grouped[idx]['boys'] += 1
                else:
                    grouped[idx]['girls'] += 1
            summary = sorted(grouped.items())

    return render(request, 'school_modules/repartition_auto.html', {
        'departments': departments,
        'selected_dept_id': str(selected_dept_id),
        'summary': summary,
    })


@login_required
def actualisation_eleves_view(request):
    """
    Module « Actualisation élèves » (DESPS) :
    Analyse automatique de la qualité des dossiers élèves et détection d'anomalies
    (matricule manquant/doublon, photo manquante, date de naissance manquante,
    LV2 manquante à partir de la 4ème, WhatsApp correspondant manquant).
    """
    students = list(
        workspace(request).current_students.select_related('admission_student', 'admission_student__choosen_department', 'extended_profile')
        .order_by('admission_student__name')
    )

    reg_counts = Counter(
        (st.registration_number or '').strip().upper()
        for st in students
        if (st.registration_number or '').strip()
    )
    lv2_required_levels = {'4ème', '3ème', '2nde A', '2nde C', '1ère A', 'Tle A'}

    anomalies = []
    stats = {
        'total': len(students),
        'missing_matricule': 0,
        'duplicate_matricule': 0,
        'missing_photo': 0,
        'missing_dob': 0,
        'missing_lv2': 0,
        'missing_whatsapp': 0,
    }

    for st in students:
        adm = st.admission_student
        ext = getattr(st, 'extended_profile', None)
        issues = []
        reg = (st.registration_number or '').strip().upper()

        if not reg:
            stats['missing_matricule'] += 1
            issues.append('Matricule manquant')
        elif reg_counts[reg] > 1:
            stats['duplicate_matricule'] += 1
            issues.append(f'Matricule en doublon ({reg})')

        if not adm.photo:
            stats['missing_photo'] += 1
            issues.append('Photo absente')

        if not getattr(adm, 'date_of_birth', None):
            stats['missing_dob'] += 1
            issues.append('Date de naissance manquante')

        niveau = (ext.niveau_label if ext and ext.niveau_label else (adm.choosen_department.name if adm.choosen_department else ''))
        if niveau in lv2_required_levels and not (ext and ext.lv2):
            stats['missing_lv2'] += 1
            issues.append('LV2 non renseignée')

        if not (ext and ext.whatsapp_correspondant) and not st.guardian_mobile:
            stats['missing_whatsapp'] += 1
            issues.append('Contact WhatsApp / parent manquant')

        if issues:
            anomalies.append({
                'student': st,
                'niveau': niveau or '—',
                'issues': issues,
            })

    conformes = stats['total'] - len(anomalies)
    taux_conformite = round((conformes / stats['total']) * 100, 1) if stats['total'] else 100.0

    return render(request, 'school_modules/actualisation_eleves.html', {
        'stats': stats,
        'anomalies': anomalies[:100],
        'conformes': conformes,
        'taux_conformite': taux_conformite,
    })


@login_required
def toggle_conduite_moyenne_view(request):
    """Active / désactive l'inclusion de la note de conduite dans la moyenne générale."""
    settings_obj = SchoolModuleSettings.for_school(workspace(request).school)
    if request.method == 'POST':
        settings_obj.include_conduite_in_average = request.POST.get('include_conduite') == 'on'
        settings_obj.updated_by = request.user
        settings_obj.save()
        state = 'incluse dans' if settings_obj.include_conduite_in_average else 'exclue de'
        messages.success(request, f"La note de conduite est désormais {state} la moyenne générale.")
    target = request.POST.get('next') or ''
    # Ne jamais renvoyer vers un autre site.
    safe = url_has_allowed_host_and_scheme(target, {request.get_host()}, request.is_secure())
    return redirect(target if safe else 'school_modules:parametrage_hub')


@login_required
def teacher_dashboard_ecolemedia_view(request):
    space = workspace(request)
    if not space.school and request.user.requested_role == 'teacher' and request.user.approval_status == 'a':
        return render(request, 'school_modules/teacher_dashboard_ecolemedia.html')
    if not space.can_grade:
        raise PermissionDenied
    departments = {d.pk: d for d in space.populated_departments()}
    options = _assignments(space, departments)
    entries = _records(space, departments, options, CahierDeTexteEntry)
    homework = _records(space, departments, options, DevoirMaison)
    classes = {dept.pk: dept for dept, _, _ in options.values()}
    return render(request, 'school_modules/teacher_dashboard_ecolemedia.html', {
        'my_entries_count': entries.count(), 'my_devoirs_count': homework.count(),
        'classes': sorted(classes.values(), key=lambda dept: dept.name),
        'courses': options.values(), 'can_post': _can_teach(space) and space.can_create and bool(options),
        'entries': entries.select_related('subject', 'department')[:6],
        'upcoming': homework.filter(due_date__gte=timezone.localdate()).order_by('due_date')[:6],
    })
