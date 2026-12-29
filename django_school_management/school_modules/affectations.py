"""Gestion des affectations et des professeurs principaux de l'école sélectionnée."""
from collections import Counter, defaultdict
from hashlib import sha256
from django.db import models
from django.utils import timezone
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.academics.models import Semester
from django_school_management.institute.models import InstituteProfile
from django_school_management.result.models import SubjectGroup
from .models import CYCLE_CHOICES, ProfesseurPrincipal, TeacherAssignment, TimetableSlot
from .classes_ecole import classes_de, cle_classe, lire_classe, nom_court
from .enseignements import kind_of_class
from .planning import (BulkAssignmentForm, assignment_in_use, for_class, school_assignments,
                       school_subjects, selected, validate_distinct_subjects)
from .teaching_rules import current_principals
from .workspace import management_required


def _preview(form):
    """Valider le produit classes × matières sans écrire dans la base."""
    data = form.cleaned_data
    preview = []
    for department in data['department']:
        for subject in data['subjects']:
            criteria = dict(teacher=form.teacher, department=department, semester=data['semester'],
                            subject=subject, batch=None)
            existing = TeacherAssignment.objects.filter(**criteria).exists()
            if not existing:
                TeacherAssignment(**criteria).full_clean()
            preview.append((department, subject, existing))
    return preview


def _revision(rows):
    return sha256(repr(sorted(rows)).encode()).hexdigest()


def _transfer(space, item, post):
    """Changer ensemble les périodes et les groupes pour une même classe et matière."""
    department = item.department or (item.batch and item.batch.department)
    if not department:
        raise ValidationError('Seules les affectations à une classe sont transférables.')
    teacher = selected(space.teachers, post.get('teacher'))
    if post.get('ancien') != str(item.teacher_id):
        raise ValidationError('Cette affectation a changé. Rechargez la liste.')
    if teacher.pk == item.teacher_id:
        raise ValidationError('Choisissez un autre enseignant.')
    service = for_class(school_assignments(space.school), department).filter(
        teacher_id=item.teacher_id, subject_id=item.subject_id,
    )
    rows = list(service.values_list('pk', 'semester_id', 'batch_id', 'modified'))
    if (len(rows) > 1 or 'revision' in post) and post.get('revision') != _revision(rows):
        raise ValidationError('Les périodes ou les groupes ont changé. Rechargez la liste.')
    if TimetableSlot.objects.filter(department=department, teacher_id=item.teacher_id,
                                    subject_id=item.subject_id).exists():
        raise ValidationError('Des cours sont planifiés. Réorganisez les créneaux avant le transfert.')
    # Une sauvegarde ligne à ligne ferait coexister deux professeurs entre les trimestres.
    # Le verrou de l’école est acquis par profs_hub. Toute erreur annule le lot.
    group = TeacherAssignment.objects.filter(pk__in=[row[0] for row in rows])
    if models.QuerySet.update(group, teacher=teacher, modified=timezone.now()) != len(rows):
        raise ValidationError('Le service a changé. Rechargez la liste.')
    for assignment in group.select_related('teacher', 'department', 'subject', 'batch'):
        assignment.full_clean()
    return f'{department.nom_classe} · {item.subject.name} · service transféré à {teacher.name}.'


def _change(request, space, action):
    post = request.POST
    school = space.school
    if post.get('ecole', str(school.pk)) != str(school.pk):
        raise PermissionDenied
    if action in ('assign_bulk', 'preview_bulk'):
        teacher = selected(space.teachers, post.get('teacher'))
        form = BulkAssignmentForm(post, space=space, teacher=teacher)
        if not form.is_valid():
            raise ValidationError([error for errors in form.errors.values() for error in errors])
        if action == 'preview_bulk':
            return _preview(form)
        count = form.save()
        messages.success(request, f'{teacher.name} · {count} nouvelle(s) affectation(s).' if count else
                         'Les affectations demandées existent déjà.')
    elif action in ('delete_assignment', 'replace_teacher'):
        item = selected(school_assignments(school), post.get('assignment_id'))
        if assignment_in_use(item):
            raise ValidationError('Des cours sont planifiés. Réorganisez les créneaux concernés avant cette opération.')
        if action == 'delete_assignment':
            if post.get('version') != item.modified.isoformat():
                raise ValidationError('Cette affectation a changé. Rechargez la liste avant de la retirer.')
            item.delete()
            messages.success(request, 'Affectation retirée.')
        else:
            messages.success(request, _transfer(space, item, post))
    elif action == 'assign_pp':
        if post.get('ac_session') and post['ac_session'] != str(getattr(space.session, 'pk', '')):
            raise ValidationError('Sélectionnez l’année active de votre établissement.')
        if not space.session:
            raise ValidationError('Configurez d’abord l’année scolaire de votre établissement.')
        # Une ancienne classe partagée est désignée par « classe:indice ».
        department, _, section = post.get('department', '').partition(':')
        item = ProfesseurPrincipal.objects.create(
            department=selected(space.departments, department),
            teacher=selected(space.teachers, post.get('teacher')), assigned_by=request.user,
            ac_session=space.session, classe_indice=section or post.get('classe_indice', '').strip(),
        )
        small = kind_of_class(item.department.name) in ('prescolaire', 'primaire')
        messages.success(request, f'{item.class_label} · {item.teacher.name} est '
                                  + ('maître de la classe.' if small else 'professeur principal.'))
    elif action == 'delete_pp':
        selected(current_principals(school), post.get('pp_id')).delete()
        messages.success(request, 'Désignation retirée pour cette année.')
    else:
        raise ValidationError('Opération inconnue.')


def _specialties(request, space):
    """Ajouter des spécialités sans toucher aux classes ni aux services existants."""
    from .catalogue_enseignants import teacher_accounts

    school = space.school
    teachers = space.teachers.order_by('name', 'pk')
    accounts = teacher_accounts(school).exclude(employee_or_student_id__in=[''])
    term = request.GET.get('q', '').strip()
    if term:
        codes = accounts.filter(username__icontains=term).values('employee_or_student_id')
        teachers = teachers.filter(models.Q(name__icontains=term) | models.Q(employee_id__icontains=term)
                                   | models.Q(employee_id__in=codes))
    page = Paginator(teachers, 25).get_page(request.GET.get('page'))
    rows = {f'subjects_{teacher.pk}': teacher for teacher in page}
    logins = dict(accounts.filter(employee_or_student_id__in=[t.employee_id for t in page])
                  .values_list('employee_or_student_id', 'username'))
    subjects = {str(s.pk): s for s in school_subjects(school)}
    assigned = defaultdict(dict)
    post = request.POST
    writing = request.method == 'POST'
    if writing and (not space.can_create or post.get('action') != 'add_specialties'
                    or post.get('ecole') != str(school.pk)):
        raise PermissionDenied

    with transaction.atomic():
        if writing:
            InstituteProfile.objects.select_for_update().get(pk=school.pk, active=True)
        services = school_assignments(school).filter(teacher__in=page.object_list)
        for teacher_id, subject_id in services.values_list('teacher_id', 'subject_id'):
            assigned[teacher_id][str(subject_id)] = subjects[str(subject_id)]
        if writing:
            if any(key.startswith('subjects_') and key not in rows for key in post):
                raise PermissionDenied
            pending = []
            try:
                for key, teacher in rows.items():
                    current = assigned[teacher.pk]
                    choices = [value for value in post.getlist(key) if value]
                    if any(value not in subjects for value in choices):
                        raise ValidationError('Matière indisponible dans cet établissement.')
                    if len(choices) + len(current) > TeacherAssignment.MAX_SUBJECTS:
                        raise ValidationError('Le nombre maximal de matières est dépassé. Actualisez la page.')
                    selected_subjects = [subjects[value] for value in choices]
                    if selected_subjects:
                        validate_distinct_subjects([*current.values(), *selected_subjects])
                        pending.extend(TeacherAssignment(teacher=teacher, subject=s) for s in selected_subjects)
                # TeachingQuerySet.bulk_create valide chaque affectation et annule tout le lot en cas d’erreur.
                TeacherAssignment.objects.bulk_create(pending)
            except ValidationError as exc:
                messages.error(request, f"{teacher.name} · {' '.join(exc.messages)} Aucun ajout enregistré.")
            else:
                messages.success(request, f'{len(pending)} spécialité(s) ajoutée(s).' if pending
                                 else 'Aucune nouvelle matière sélectionnée.')
                return redirect(request.get_full_path())

    for key, teacher in rows.items():
        teacher.login = logins.get(teacher.employee_id)
        teacher.field = key
        current = assigned[teacher.pk]
        teacher.options = [subject for pk, subject in subjects.items() if pk not in current]
        available = TeacherAssignment.MAX_SUBJECTS - len(current)
        values = (post.getlist(key) + [''] * available)[:available]
        teacher.slots = [(s, '') for s in current.values()] + [(None, value) for value in values]
    return render(request, 'school_modules/profs_specialites.html', {
        'space': space, 'page': page, 'q': term, 'subject_limit': TeacherAssignment.MAX_SUBJECTS,
        'has_subjects': bool(subjects),
    })


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def profs_hub(request):
    space = request.space
    if 'profs' in space.denied:
        raise PermissionDenied
    if request.GET.get('specialites') == '1':
        return _specialties(request, space)
    school = space.school
    preview = None
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            with transaction.atomic():
                InstituteProfile.objects.select_for_update().get(pk=school.pk, active=True)
                preview = _change(request, space, action)
        except ValidationError as error:
            suffix = ' Aucune affectation du lot enregistrée.' if action in ('assign_bulk','preview_bulk') else ''
            messages.error(request, ' '.join(error.messages) + suffix)
        except IntegrityError:
            messages.error(request, 'Cette attribution est déjà enregistrée. Actualisez la liste.')
        else:
            if preview is None:
                return redirect('school_modules:profs_hub')

    teachers = list(space.teachers.order_by('name', 'pk'))
    departments = list(space.populated_departments())
    subjects = list(school_subjects(school))
    assignments = school_assignments(school).select_related('semester')
    principals = current_principals(school).select_related('department','teacher','ac_session')
    covered = set()
    used_teachers = set()
    services = defaultdict(list)
    for teacher, subject, dept, batch_dept, term, pk, batch, modified in assignments.values_list(
        'teacher_id','subject_id','department_id','batch__department_id', 'semester_id', 'pk', 'batch_id', 'modified'
    ):
        if dept or batch_dept:
            services[teacher, subject, dept or batch_dept].append((pk, term, batch, modified))
            used_teachers.add(teacher)
            covered.add((dept or batch_dept, subject, term))
    assigned_classes = {pp.department_id for pp in principals}
    pp_teachers = {item.teacher_id for item in principals}
    # Une classe entière déjà pourvue n'est plus proposée, ni une section déjà pourvue.
    taken = {str(item.department_id) for item in principals} | {
        f'{item.department_id}:{item.classe_indice}' for item in principals}
    whole = {item.department_id for item in principals if not item.classe_indice}
    pp_classes = [row for row in classes_de(space.current_students)
                  if row['value'] not in taken and lire_classe(row['value'])[0] not in whole]
    programme = SubjectGroup.objects.filter(
        department__in=departments, subjects__in=school_subjects(school), semester__number__in=(1, 2, 3)
    ).order_by('subjects__name', 'semester__number').values_list(
        'department_id', 'subjects__pk','department__name','subjects__name','semester_id','semester__number'
    ).distinct()
    gaps = [(*row[:2], nom_court(row[2]), *row[3:]) for row in sorted(programme, key=lambda row: cle_classe(row[2]))
            if (*row[:2], None) not in covered and (*row[:2], row[4]) not in covered]
    criteria = request.GET
    if criteria.get('teacher'):
        assignments = assignments.filter(teacher=selected(space.teachers, criteria['teacher']))
    if criteria.get('department'):
        assignments = for_class(assignments, selected(space.departments, criteria['department']))
    if criteria.get('subject'):
        assignments = assignments.filter(subject=selected(school_subjects(school), criteria['subject']))
    page = Paginator(assignments, 25).get_page(criteria.get('page'))
    hours = Counter(TimetableSlot.objects.filter(department__institute=school).values_list(
        'teacher_id', 'subject_id', 'department_id'
    ))
    for entry in page.object_list:
        entry.classe = entry.department or (entry.batch and entry.batch.department)
        key = entry.teacher_id, entry.subject_id, getattr(entry.classe, 'pk', None)
        entry.lessons = hours[key]
        entry.revision = _revision(services[key])
        entry.service_size = len(services[key])
    query = criteria.copy()
    query.pop('page', None)
    bound = request.method == 'POST' and action in ('assign_bulk','preview_bulk')
    return render(request, 'school_modules/profs_hub.html', {
        'subject_limit': TeacherAssignment.MAX_SUBJECTS,
        'space': space, 'teachers': teachers, 'subjects': subjects, 'departments': departments,
        'semesters': Semester.objects.filter(number__in=(1,2,3)), 'cycles': CYCLE_CHOICES,
        'active_pp_count': len(principals), 'principals': principals, 'pp_teachers': pp_teachers, 'pp_classes': pp_classes,
        'missing_pp': [d for d in departments if d.pk not in assigned_classes],
        'unused': [t for t in teachers if t.pk not in used_teachers],
        'gaps': gaps, 'service_count': len({row[:2] for row in covered}), 'preview': preview,
        'assignments': page, 'filters': query.urlencode(),
        'planning_departments': set(space.populated_departments().values_list('pk', flat=True)) if space.can_plan else set(),
        'choice_term': request.POST.get('semester') if bound else criteria.get('semester'),
        'choice_teacher': request.POST.get('teacher') if bound else criteria.get('teacher'),
        'choice_departments': request.POST.getlist('department') if bound else criteria.getlist('department'),
        'choice_subjects': request.POST.getlist('subjects') if bound else criteria.getlist('subject'),
        'can_delete': not space.permissions or space.permissions.can_delete,
    })
