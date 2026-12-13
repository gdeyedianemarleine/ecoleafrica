"""Gestion des affectations et des professeurs principaux de l'école sélectionnée."""
from collections import Counter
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
from .models import CLASS_INDICES, CYCLE_CHOICES, ProfesseurPrincipal, TeacherAssignment, TimetableSlot
from .planning import BulkAssignmentForm, assignment_in_use, for_class, school_assignments, school_subjects, selected
from .teaching_rules import current_principals, has_class_index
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
            item.delete()
            messages.success(request, 'Affectation retirée.')
        else:
            if not item.department_id and not item.batch_id:
                raise ValidationError('Seules les affectations à une classe sont transférables.')
            if post.get('ancien') != str(item.teacher_id):
                raise ValidationError('Cette affectation a changé. Rechargez la liste.')
            item.teacher = selected(space.teachers, post.get('teacher'))
            item.save()
            messages.success(request, f'{item.subject.name} · affectation transférée à {item.teacher.name}.')
    elif action == 'assign_pp':
        if post.get('ac_session') and post['ac_session'] != str(getattr(space.session, 'pk', '')):
            raise ValidationError('Sélectionnez l’année active de votre établissement.')
        if not space.session:
            raise ValidationError('Configurez d’abord l’année scolaire de votre établissement.')
        item = ProfesseurPrincipal.objects.create(
            department=selected(space.departments, post.get('department')),
            teacher=selected(space.teachers, post.get('teacher')), assigned_by=request.user,
            ac_session=space.session, classe_indice=post.get('classe_indice', '').strip(),
        )
        messages.success(request, f'{item.class_label} · {item.teacher.name} est professeur principal.')
    elif action == 'delete_pp':
        selected(current_principals(school), post.get('pp_id')).delete()
        messages.success(request, 'Désignation retirée pour cette année.')
    else:
        raise ValidationError('Opération inconnue.')


@management_required
@never_cache
@require_http_methods(['GET', 'POST'])
def profs_hub(request):
    space = request.space
    if 'profs' in space.denied:
        raise PermissionDenied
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
    departments = list(space.departments.order_by('name', 'pk'))
    subjects = list(school_subjects(school))
    assignments = school_assignments(school).select_related('semester')
    principals = current_principals(school).select_related('department','teacher','ac_session')
    covered = set()
    used_teachers = set()
    for teacher, subject, dept, batch_dept, term in assignments.values_list(
        'teacher_id','subject_id','department_id','batch__department_id', 'semester_id'
    ):
        if dept or batch_dept:
            used_teachers.add(teacher)
            covered.add((dept or batch_dept, subject, term))
    for dept in departments:
        dept.has_index = has_class_index(dept)
    assigned_classes = {pp.department_id for pp in principals}
    pp_teachers = {item.teacher_id for item in principals}
    pp_departments = {item.department_id for item in principals if not item.classe_indice}
    programme = SubjectGroup.objects.filter(
        department__institute=school, subjects__in=school_subjects(school), semester__number__in=(1, 2, 3)
    ).order_by('department__name','subjects__name','semester__number').values_list(
        'department_id', 'subjects__pk','department__name','subjects__name','semester_id','semester__number'
    ).distinct()
    gaps = [row for row in programme if (*row[:2], None) not in covered and (*row[:2], row[4]) not in covered]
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
        entry.lessons = hours[entry.teacher_id, entry.subject_id, getattr(entry.classe, 'pk', None)]
    query = criteria.copy()
    query.pop('page', None)
    bound = request.method == 'POST' and action in ('assign_bulk','preview_bulk')
    return render(request, 'school_modules/profs_hub.html', {
        'space': space, 'teachers': teachers, 'subjects': subjects, 'departments': departments,
        'semesters': Semester.objects.filter(number__in=(1,2,3)), 'cycles': CYCLE_CHOICES, 'indices': CLASS_INDICES,
        'active_pp_count': len(principals), 'principals': principals, 'pp_teachers': pp_teachers, 'pp_departments': pp_departments,
        'missing_pp': [d for d in departments if d.pk not in assigned_classes],
        'unused': [t for t in teachers if t.pk not in used_teachers],
        'gaps': gaps, 'service_count': len({row[:2] for row in covered}), 'preview': preview,
        'assignments': page, 'filters': query.urlencode(),
        'choice_term': request.POST.get('semester') if bound else criteria.get('semester'),
        'choice_teacher': request.POST.get('teacher') if bound else criteria.get('teacher'),
        'choice_departments': request.POST.getlist('department') if bound else criteria.getlist('department'),
        'choice_subjects': request.POST.getlist('subjects') if bound else criteria.getlist('subject'),
        'can_delete': not space.permissions or space.permissions.can_delete,
    })
