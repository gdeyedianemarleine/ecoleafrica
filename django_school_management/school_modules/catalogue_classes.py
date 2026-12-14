"""Classes de l’école, avec ouverture dans le plan et plafonds par année."""
from collections import defaultdict
import re

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from django_school_management.academics.models import Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Enrollment, Student
from .models import ClassCapacity, ProfesseurPrincipal, SchoolConfiguration
from .planning import school_assignments
from .school_setup import LEVELS, class_name, class_plan, configured_classes, indices, school_session
from .workspace import management_required


def _next_classes(config):
    if not config or sum(config['plan'].values()) >= 200:
        return {}
    result = {}
    for level in LEVELS:
        count = config['plan'].get(level, 0)
        if count < 26:
            index = indices(config['nommage'], count + 1)[-1]
            result[class_name(level, index)] = level
    return result


def _counts(school, year, departments):
    """Même règle que la réinscription, sans doubler les dossiers déjà convertis."""
    enrolled = Enrollment.objects.filter(
        institute=school, department_id__in=departments, academic_session=year,
        status__in=('approved', 'completed'),
    ).filter(student=None)
    students = Student.objects.filter(
        admission_student__choosen_department_id__in=departments,
        admission_student__choosen_department__institute=school, ac_session=year,
    )
    result = defaultdict(int)
    for queryset, key in ((students, 'admission_student__choosen_department_id'), (enrolled, 'department_id')):
        for pk, total in queryset.order_by().values_list(key).annotate(total=Count('pk')):
            result[pk] = max(result[pk], total)
    return result


def _open(school, user, name):
    config = SchoolConfiguration.objects.select_for_update().filter(institute=school).first()
    if not config:
        raise ValidationError('Configurez le nommage des classes avant de continuer.')
    level = _next_classes({'nommage': config.nommage, 'plan': config.plan}).get(name)
    if not level:
        raise ValidationError('Ce nom ne correspond plus à la prochaine classe disponible. Vérifiez le plan.')
    scoped = f'{name} · {school.pk}'
    # Réutiliser aussi les classes sorties d’un plan précédent.
    department = school.departments.filter(name__in=(name, scoped)).first()
    if department is None:
        occupied = Department.objects.filter(name=name).exists()
        department = Department.objects.create(
            institute=school, created_by=user, name=scoped if occupied else name,
            code=(Department.objects.aggregate(last=Max('code'))['last'] or 100) + 1,
            short_name=re.sub('[^A-Z0-9]', '', name.upper())[:5],
        )
    config.plan[level] = config.plan.get(level, 0) + 1
    config.updated_by = user
    config.save(update_fields=['plan', 'updated_by', 'updated_at'])
    return department


@transaction.atomic
def _save(request, space):
    action = request.POST.get('action')
    if request.POST.get('ecole') != str(space.school.pk):
        raise PermissionDenied
    school = get_object_or_404(InstituteProfile.objects.select_for_update(), pk=space.school.pk, active=True)
    year = school_session(school)
    if not year or request.POST.get('annee') != str(year.pk):
        raise ValidationError('Vérifiez l’année scolaire active avant de continuer.')
    if action == 'create_class':
        if not (space.configure and space.can_create):
            raise PermissionDenied
        department = _open(school, request.user, request.POST.get('nom'))
        return f'La classe {department.name} est ouverte aux inscriptions.'
    if action != 'set_capacity' or not (space.enrollment and space.can_edit):
        raise PermissionDenied
    pk = forms.IntegerField(min_value=1, max_value=2147483647).clean(request.POST.get('classe'))
    department = get_object_or_404(school.departments.select_for_update(), pk=pk)
    maximum = forms.IntegerField(min_value=1, max_value=2147483647).clean(request.POST.get('places'))
    occupied = _counts(school, year, [pk])[pk]
    if maximum < occupied:
        raise ValidationError(f'{department.name} compte déjà {occupied} élèves. Augmentez le plafond.')
    limits = ClassCapacity.objects.filter(department=department, ac_session=year)
    if limits.count() > 1:
        raise ValidationError('Plusieurs plafonds existent pour cette classe et cette année. Vérifiez les doublons.')
    limits.update_or_create(department=department, ac_session=year, defaults={'max_students': maximum})
    return f'Plafond de {department.name} enregistré pour {year}.'


def _rows(space):
    year, school = space.session, space.school
    departments = list(space.departments.order_by('name'))
    ids = [dept.pk for dept in departments]
    counts = _counts(school, year, ids) if year else {}
    limits = {}
    for cap in ClassCapacity.objects.filter(
        Q(ac_session=year) | Q(ac_session=None), department_id__in=ids
    ).order_by('pk'):
        limits.setdefault((cap.department_id, cap.ac_session_id), cap.max_students)
    principals = defaultdict(list)
    for pp in ProfesseurPrincipal.objects.filter(
        Q(ac_session=year) | Q(ac_session=None), department_id__in=ids, teacher__institute=school,
    ).select_related('teacher'):
        principals[pp.department_id].append(pp.teacher.name)
    subjects = defaultdict(set)
    for assignment in school_assignments(school).filter(Q(batch=None) | Q(batch__year=year)):
        pk = assignment.department_id or (assignment.batch.department_id if assignment.batch_id else None)
        subjects[pk].add((assignment.subject.name, assignment.teacher.name))
    plan = configured_classes(school)
    rows = []
    for dept in departments:
        used = counts.get(dept.pk, 0)
        limit = limits.get((dept.pk, year.pk if year else None), limits.get((dept.pk, None)))
        rows.append({
            'department': dept, 'count': used, 'limit': limit, 'minimum': max(used, 1),
            'free': max(0, limit - used) if limit is not None else None,
            'over': limit is not None and used > limit,
            'outside': bool(plan) and dept.name.split(' · ')[0] not in plan,
            'principals': principals[dept.pk], 'subjects': sorted(subjects[dept.pk]),
        })
    return rows


@never_cache
@management_required
@require_http_methods(['GET', 'POST'])
def classes(request):
    space = request.space
    if 'profs' in space.denied:
        raise PermissionDenied
    if request.method == 'POST':
        try:
            message = _save(request, space)
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages))
        except IntegrityError:
            messages.error(request, 'Ce nom est déjà réservé. Actualisez la liste des classes.')
        else:
            messages.success(request, message)
        return redirect('school_modules:classes')
    config = class_plan(space.school)
    rows = _rows(space)
    active_ids = set(space.populated_departments().values_list('pk', flat=True))
    query = request.GET.get('q', '').strip()[:100]
    from .views_stats_inscription import _division
    from .programme_lycee import LEVEL_KEYS
    level = request.GET.get('niveau', '')
    for row in rows:
        row['populated'] = row['department'].pk in active_ids
        row['level'], row['division'] = _division(row['department'].name)
        row['lycee'] = LEVEL_KEYS.get(row['level'])
    levels = {row['level'] for row in rows}
    choices = [name for name in LEVELS if name in levels] + sorted(levels.difference(LEVELS))
    state = request.GET.get('etat', '')
    filters = {
        'vides': lambda row: not row['populated'],
        'toutes': lambda row: True,
        'libres': lambda row: bool(row['free']) and not row['outside'],
        'pleines': lambda row: row['free'] == 0,
        'sans_pp': lambda row: not row['principals'],
        'hors_plan': lambda row: row['outside'],
    }
    needle = slugify(query).replace('-', '')
    visible = [row for row in rows if (row['populated'] or state in ('toutes', 'vides'))
               and (not level or row['level'] == level)
               and (not query or (needle and needle in slugify(row['department'].name).replace('-', '')))
               and (state not in filters or filters[state](row))]
    return render(request, 'school_modules/classes.html', {
        'space': space, 'rows': visible, 'levels': choices, 'level': level, 'query': query, 'state': state,
        'year': space.session, 'total': len(rows), 'count': sum(row['count'] for row in rows),
        'full': sum(row['free'] == 0 and row['populated'] for row in rows),
        'without_pp': sum(not row['principals'] and row['populated'] for row in rows),
        'config': config, 'choices': list(_next_classes(config)),
    })
