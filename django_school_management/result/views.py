"""Écrans historiques de résultats, soumis aux mêmes droits que l’espace scolaire."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.cache import never_cache
from django.utils.html import escape
from django.views.decorators.http import require_GET

from django_school_management.academics.models import Semester
from django_school_management.school_modules.planning import school_assignments, school_subjects, selected
from django_school_management.school_modules.views_academic import _assignment_students, _check_deadline
from django_school_management.school_modules.workspace import workspace
from .models import Result, SubjectGroup


def result_scope(request, personal=False):
    space = workspace(request)
    if not space.school or 'notes' in space.denied or not (
        space.can_grade or (personal and space.role == 'student')
    ):
        raise PermissionDenied
    if space.role == 'teacher' and (not space.user.employee_or_student_id or space.teachers.count() != 1):
        raise PermissionDenied
    return space


def _assignments(space):
    rows = school_assignments(space.school).filter(teacher__in=space.teachers)
    if space.session:
        rows = rows.filter(Q(batch=None) | Q(batch__year=space.session))
    return rows.exclude(department=None, batch=None)


def _subjects(space):
    subjects = school_subjects(space.school)
    if space.role == 'teacher':
        subjects = subjects.filter(pk__in=_assignments(space).values('subject_id'))
    return subjects


def visible_results(space):
    results = Result.objects.filter(student__in=space.current_students, subject__in=_subjects(space))
    if space.role == 'teacher':
        matches = _assignments(space).filter(
            Q(department_id=OuterRef('student__admission_student__choosen_department_id')) | Q(department=None),
            Q(batch_id=OuterRef('student__batch_id')) | Q(batch=None),
            Q(semester_id=OuterRef('semester_id')) | Q(semester=None),
            subject_id=OuterRef('subject_id'),
        )
        results = results.filter(Exists(matches))
    return results.select_related('subject', 'student__admission_student', 'semester')


@login_required
@never_cache
@require_GET
def result_view(request):
    space = result_scope(request, personal=True)
    return redirect('school_modules:my_schooling' if space.role == 'student' else 'school_modules:notes_hub')


@login_required
@never_cache
@require_GET
def result_detail_view(request, student_pk):
    space = result_scope(request, personal=True)
    student = get_object_or_404(space.current_students, pk=student_pk)
    if space.role == 'student':
        return redirect('school_modules:my_schooling')
    return redirect('school_modules:student_dossier', pk=student.pk)


@login_required
@never_cache
@require_GET
def find_student(request, student_id):
    space = result_scope(request)
    matches = list(space.current_students.filter(temporary_id=student_id)[:2])
    if len(matches) > 1:
        return JsonResponse({'error': 'Identifiant ambigu.'}, status=409)
    if not matches:
        return JsonResponse({'error': 'Aucun élève trouvé pour cet identifiant.'}, status=404)
    student = matches[0]
    admission = student.admission_student
    return JsonResponse({'data': {
        # Le formulaire historique rend ces valeurs via innerHTML.
        'student_name': escape(admission.name),
        'student_batch': escape(student.batch.number) if student.batch_id else '',
        'image_url': admission.photo.url if admission.photo else '',
    }})


def _save_results(request, space):
    if not space.can_create or not space.can_edit or not (
        space.management or space.role in ('teacher', 'academic_officer', 'directeur_etudes') or space.added('notes', 'create')
    ):
        raise PermissionDenied
    identifier = request.POST.get('student_id', '').strip()
    if not identifier:
        raise ValueError
    matches = list(space.current_students.filter(temporary_id=identifier)[:2])
    if not matches:
        from django.http import Http404
        raise Http404
    if len(matches) != 1:
        raise ValueError
    student = matches[0]
    terms = set(request.POST.getlist('semester'))
    if len(terms) != 1 or '' in terms:
        raise ValueError
    semester = selected(Semester.objects.filter(number__in=(1, 2, 3)), terms.pop())
    if not _check_deadline(space, semester):
        raise PermissionDenied
    subjects = _subjects(space).filter(pk__in=SubjectGroup.objects.filter(
        department=student.admission_student.choosen_department, semester=semester,
    ).values('subjects'))
    keys = {key.partition('.')[2] for key in request.POST if key.startswith(('practical_marks.', 'theory_marks.'))}
    if not keys:
        raise ValueError
    rows = []
    for key in keys:
        practical = request.POST.get('practical_marks.' + key, '').strip()
        theory = request.POST.get('theory_marks.' + key, '').strip()
        if not practical and not theory:
            continue
        subject = selected(subjects, key)
        if space.role == 'teacher' and not _assignment_students(
            space.current_students, _assignments(space), subject.pk, semester.pk
        ).filter(pk=student.pk).exists():
            raise PermissionDenied
        if (practical and not practical.isdecimal()) or (theory and not theory.isdecimal()):
            raise ValueError
        practical, theory = int(practical or 0), int(theory or 0)
        if not (0 <= practical <= subject.practical_marks and 0 <= theory <= subject.theory_marks
                and practical + theory <= 20):
            raise ValueError
        rows.append(Result(student=student, semester=semester, subject=subject,
                           practical_marks=practical, theory_marks=theory))
    if not rows:
        raise ValueError
    with transaction.atomic():
        for row in rows:
            row.save()


@login_required
@never_cache
def result_entry(request):
    space = result_scope(request)
    if request.method == 'POST':
        try:
            _save_results(request, space)
        except IntegrityError:
            messages.error(request, 'Un résultat existe déjà. Aucune note ajoutée.')
        except ValueError:
            messages.error(request, 'Vérifiez l’élève, le trimestre et les points sur 20. Aucune note ajoutée.')
        else:
            messages.success(request, 'Résultats enregistrés avec succès.')
    return redirect('school_modules:notes_hub')


@login_required
@transaction.atomic
def create_subject_group(request):
    space = result_scope(request)
    if not (space.management or space.role in ('academic_officer', 'directeur_etudes')
            or space.added('notes', 'create')) or not space.can_create:
        raise PermissionDenied
    semesters = Semester.objects.filter(number__in=(1, 2, 3))
    subjects = _subjects(space)
    if request.method == 'POST':
        department = selected(space.departments.select_for_update(), request.POST.get('department'))
        semester = selected(semesters, request.POST.get('semester'))
        subjects_to_add = [selected(subjects, pk) for pk in set(request.POST.getlist('subject'))]
        if not subjects_to_add:
            messages.error(request, 'Choisissez au moins une matière.')
        elif SubjectGroup.objects.filter(department=department, semester=semester).exists():
            messages.error(request, 'Un groupe existe déjà pour cette classe et ce trimestre.')
        else:
            group = SubjectGroup.objects.create(department=department, semester=semester)
            group.subjects.add(*subjects_to_add)
            messages.success(request, 'Groupe de matières créé.')
    return _subjects_page(space)


def _subjects_page(space):
    # Les matières de chaque classe se règlent sur la page Matières, réservée à la direction.
    return redirect('school_modules:matieres' if space.management else 'school_modules:notes_hub')


@login_required
@never_cache
@require_GET
def subject_group_list(request):
    return _subjects_page(result_scope(request))
