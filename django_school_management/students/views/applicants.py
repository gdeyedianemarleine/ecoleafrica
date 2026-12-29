"""Candidatures reçues : examen, admission, puis inscription dans une classe existante."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from django_school_management.academics.models import Semester
from django_school_management.school_modules.anciens_dossiers import check_new
from django_school_management.school_modules.classes_ecole import lot_annuel
from django_school_management.school_modules.models import ClassCapacity
from django_school_management.school_modules.preinscription_famille_models import FamilyRequest
from django_school_management.school_modules.services_reinscription import class_headcount
from django_school_management.school_modules.workspace import workspace
from django_school_management.students.models import AdmissionStudent, Student

STATES = {
    'toutes': ('Toutes', Q()),
    'impayees': ('Frais non réglés', Q(paid=False, rejected=False)),
    'a-examiner': ('À examiner', Q(paid=True, admitted=False, rejected=False)),
    'admises': ('Admises, à inscrire', Q(admitted=True, paid=True, rejected=False)),
    'rejetees': ('Refusées', Q(rejected=True)),
}


def pending(space):
    rows = AdmissionStudent.objects.filter(
        Q(choosen_department__institute=space.school)
        | Q(choosen_department=None, department_choice__institute=space.school),
        assigned_as_student=False,
    )
    # Un agent limité à certaines classes ne traite que leurs candidats.
    return rows if space.scope is None else rows.filter(
        Q(choosen_department__in=space.scope) | Q(choosen_department=None, department_choice__in=space.scope))


def _space(request):
    space = workspace(request)
    if not space.school or not space.enrollment or (request.method == 'POST' and not space.can_create):
        raise PermissionDenied
    return space


@login_required
@require_GET
def applicant_list(request, state=None):
    space = _space(request)
    state = state or request.GET.get('etat')
    if state not in STATES:
        state = 'toutes'
    records = pending(space)
    tabs = [(key, label, records.filter(rule).count()) for key, (label, rule) in STATES.items()]
    rows = records.filter(STATES[state][1]).select_related('choosen_department', 'department_choice')
    return render(request, 'students/all_applicants.html', {
        'space': space, 'tabs': tabs, 'state': state,
        'family_requests': FamilyRequest.objects.filter(institute=space.school, status__in=('received', 'accepted')).count(),
        'page': Paginator(rows.order_by('-created', '-pk'), 25).get_page(request.GET.get('page')),
    })


@login_required
def enrol_applicants(request):
    """Inscrire les candidats admis dans la classe choisie à leur admission."""
    space = _space(request)
    if request.method != 'POST':
        return redirect('students:admitted_student_list')
    if not space.session:
        messages.error(request, 'Choisissez d’abord l’année scolaire de l’établissement dans la configuration.')
        return redirect('students:admitted_student_list')
    ids = [pk for pk in request.POST.getlist('registrant_choice') if pk.isdecimal() and len(pk) < 19]
    names = []
    with transaction.atomic():
        # L'effectif maximal se vérifie sur la classe verrouillée.
        chosen = pending(space).filter(STATES['admises'][1], pk__in=ids, choosen_department__isnull=False)
        departments = {d.pk: d for d in space.departments.select_for_update().order_by('pk').filter(
            pk__in=chosen.values('choosen_department'))}
        for person in chosen.select_for_update(of=('self',)).order_by('name', 'pk'):
            department = departments.get(person.choosen_department_id)
            if not department:
                continue
            limits = ClassCapacity.objects.filter(department=department)
            limit = limits.filter(ac_session=space.session).first() or limits.filter(ac_session=None).first()
            if limit and class_headcount(department, space.session) >= limit.max_students:
                messages.error(request, f'{person.name} : l’effectif maximum de {department.name} est atteint.')
                continue
            try:
                check_new(space.school, space.session, person.name, person.date_of_birth)
            except ValidationError as error:
                messages.error(request, error.messages[0])
                continue
            batch = lot_annuel(department, space.session)
            number = person.admit_to_semester if person.admit_to_semester in range(1, 9) else 1
            semester = Semester.objects.filter(number=number).first() or Semester.objects.get_or_create(
                number=1, defaults={'created_by': request.user})[0]
            Student.objects.create(
                admission_student=person, semester=semester, batch=batch, ac_session=space.session,
                guardian_mobile=(person.guardian_mobile_number or '')[:11], admitted_by=request.user)
            names.append(person.name)
    if names:
        messages.success(request, f'{len(names)} élève(s) inscrit(s) : {", ".join(names)}. '
                                  'Complétez leur matricule depuis « Matricules et LV2 ».')
    elif not ids:
        messages.error(request, 'Cochez au moins un candidat.')
    return redirect('students:admitted_student_list')
