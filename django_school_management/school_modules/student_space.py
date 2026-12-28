"""Notes et emploi du temps du dossier élève ; espace personnel de l'élève."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .family_finance import account
from .family_study import _grades, _planning, study_data
from .workspace import workspace


def study_sections(space, student):
    """Notes et cours visibles par ce membre du personnel. Un professeur ne lit que ses matières."""
    from django_school_management.result.views import visible_results

    department_id = student.admission_student.choosen_department_id
    context = {}
    if space.can_grade:
        only = None
        if space.role == 'teacher':
            only = visible_results(space).filter(student=student).values('pk')
        context = _grades(space.school, student, department_id, only is None, only)
        # Une moyenne calculée sur une partie des matières tromperait le lecteur.
        context['own_subjects'] = only is not None
    if space.can_plan and space.role != 'teacher' and space.session and student.ac_session_id == space.session.pk:
        context.update(_planning(space.school, department_id, timezone.localtime(), {}))
    return context


@login_required
@never_cache
@require_GET
def my_schooling(request):
    space = workspace(request)
    if not space.school or space.role != 'student':
        raise PermissionDenied
    student = space.students.select_related('ac_session').first()
    denied = space.denied
    tabs = [(key, label, fragment) for key, label, fragment, blocked in (
        ('notes', 'Notes', 'notes', {'notes'}),
        ('absences', 'Absences', 'absences', {'notes', 'absences'}),
        ('devoirs', 'Devoirs', 'devoirs', {'notes', 'devoirs'}),
        ('planning', 'Emploi du temps', 'planning', {'emploi_du_temps', 'planning'}),
        ('paiements', 'Paiements', 'finance', {'comptabilite', 'paiements'}),
    ) if not blocked & denied]
    params = request.GET.dict()
    tab = params.setdefault('onglet', tabs[0][0] if tabs else '')
    context = {'space': space, 'student': student, 'tabs': tabs, 'tab': tab}
    if student and tabs:
        if tab not in [key for key, *_ in tabs]:
            raise PermissionDenied
        context['fragment'] = next(f'school_modules/family/{name}.html' for key, _, name in tabs if key == tab)
        if tab == 'paiements':
            context.update(account(space, student, receipts=False))
        else:
            context.update(study_data(
                space, student, params, student.admission_student.choosen_department_id, student.ac_session_id))
    return render(request, 'school_modules/student_space.html', context)
