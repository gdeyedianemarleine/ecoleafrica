"""Consultation des années antérieures, limitée à l'école active et en lecture seule."""
from datetime import date

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Enrollment, Student

from .models import AnnualAcademicResult, PaymentAllocation, TuitionPayment, UserModulePermission, UserSchoolMembership
from .role_policy import DIRECTION, module_names
from .services import export_tabular_response
from .workspace import workspace

User = get_user_model()
PUPIL = 'admission_student__choosen_department__institute'
TABS = {'eleves': 'Élèves', 'resultats': 'Résultats', 'versements': 'Versements'}


class ArchiveLogin(forms.Form):
    username = forms.CharField(max_length=150)
    password = forms.CharField(required=False, max_length=128, strip=False)
    email = forms.EmailField(required=False)
    full_name = forms.CharField(required=False, max_length=120)


def school_sessions(space):
    """Années dans lesquelles l'école possède des données, limitées aux années autorisées à l'agent."""
    school = space.school
    used = Q(pk__in=Student._base_manager.filter(**{PUPIL: school}).order_by().values('ac_session_id'))
    used |= Q(pk__in=Enrollment.objects.filter(institute=school).order_by().values('academic_session_id'))
    used |= Q(pk__in=AnnualAcademicResult.objects.filter(institute=school).order_by().values('academic_session_id'))
    if space.session:
        used |= Q(pk=space.session.pk)
    sessions = list(AcademicSession.objects.filter(used).order_by('-year'))
    if space.management:
        return sessions
    allowed = set((space.permissions.archive_sessions if space.permissions else None) or [])
    return [item for item in sessions if str(item) in allowed]


def pupils(school, session):
    """Une ligne par élève, avec la classe de l'année consultée et non la classe actuelle."""
    rows = {}
    for enrollment in Enrollment.objects.filter(institute=school, academic_session=session).exclude(
        status__in=('draft', 'rejected')).select_related('student', 'department').order_by('pk'):
        key = enrollment.student_id or f'e{enrollment.pk}'
        student = enrollment.student
        rows[key] = dict(
            matricule=(student.registration_number or student.temporary_id if student else '') or enrollment.matricule or '',
            name=enrollment.full_name, classroom=str(enrollment.department), gender=enrollment.gender or '')
    current = Student._base_manager.filter(ac_session=session, **{PUPIL: school}).select_related(
        'admission_student__choosen_department', 'extended_profile')
    for student in current:
        person = student.admission_student
        section = getattr(getattr(student, 'extended_profile', None), 'classe_indice', '')
        name = str(person.choosen_department)
        row = rows.setdefault(student.pk, {})
        row.update(matricule=student.registration_number or student.temporary_id or '', name=person.name,
                   gender=person.gender or '',
                   classroom=name if not section or name.endswith(f' {section}') else f'{name} {section}')
    results = AnnualAcademicResult.objects.filter(institute=school, academic_session=session).select_related(
        'student__admission_student', 'department')
    for item in results:
        student = item.student
        row = rows.setdefault(item.student_id, dict(
            matricule=student.registration_number or student.temporary_id or '', name=student.admission_student.name,
            gender=student.admission_student.gender or '', classroom=''))
        row['classroom'] = item.classe_label or str(item.department or '') or row['classroom'] or item.level_code
        row['result'] = item
    return sorted(rows.values(), key=lambda row: ((row['name'] or '').casefold(), row['matricule']))


def payments(school, session):
    """Versements rattachés à l'année, ou datés de cette année scolaire pour les anciens reçus."""
    period = (date(session.year, 8, 1), date(session.year + 1, 7, 31))
    direct = TuitionPayment.objects.filter(
        is_deleted=False, **{'student__' + PUPIL: school}).filter(
        Q(ac_session=session) | Q(ac_session=None, payment_date__range=period)).select_related('student__admission_student')
    rows = [dict(receipt=p.receipt_number, name=p.student.admission_student.name, day=p.payment_date,
                 kind=p.get_payment_type_display(), amount=p.amount) for p in direct]
    billed = PaymentAllocation.objects.filter(
        transaction_status='completed', payment_date__date__range=period, **{'student__' + PUPIL: school}
    ).select_related('student__admission_student')
    rows += [dict(receipt=p.receipt_number, name=p.student.admission_student.name,
                  day=timezone.localtime(p.payment_date).date(), kind='Facture', amount=p.amount) for p in billed]
    return sorted(rows, key=lambda row: (row['day'], row['receipt']), reverse=True)


def readers(school):
    """Agents de l'école dont l'accès aux archives est explicitement ouvert."""
    accounts = User.objects.filter(
        institute=school, is_superuser=False, module_permission__isnull=False).select_related('module_permission')
    return [u for u in accounts.order_by('username')
            if 'archives' in (u.module_permission.allowed_modules or []) and u.module_permission.archive_sessions]


def _add_login(request, space, sessions):
    if not space.management or 'droits' in space.denied:
        raise PermissionDenied
    form = ArchiveLogin(request.POST)
    if not form.is_valid():
        raise ValidationError([error for errors in form.errors.values() for error in errors])
    data = form.cleaned_data
    chosen = request.POST.getlist('years')
    years = [str(s) for s in sessions if not chosen or str(s.pk) in chosen]
    if not years:
        raise ValidationError('Choisissez au moins une année à ouvrir.')
    user = User.objects.filter(username__iexact=data['username']).first()
    if user:
        # Un identifiant d'une autre école reçoit la même réponse qu'un identifiant indisponible.
        if user.institute_id != space.school.pk or user.is_superuser:
            raise ValidationError('Cet identifiant est indisponible.')
        role = UserSchoolMembership.objects.filter(user=user, institute=space.school).values_list('role', flat=True).first()
        role = role or user.requested_role
        if role in DIRECTION:
            raise ValidationError('La direction consulte déjà toutes les archives.')
        if 'archives' not in module_names(role, core=True):
            raise ValidationError('Le rôle de ce compte ne permet pas de consulter les archives.')
        permission = UserModulePermission.objects.filter(user=user).first() or UserModulePermission(
            user=user, allowed_modules=[key for key in module_names(role, core=True) if key != 'archives'])
        if 'archives' not in permission.allowed_modules:
            permission.allowed_modules = [*permission.allowed_modules, 'archives']
        permission.archive_sessions = sorted({*permission.archive_sessions, *years}, reverse=True)
        permission.updated_by = request.user
        permission.save()
        return f'Archives ouvertes au compte « {user.username} ».'
    from .views_academic import SchoolAgentForm

    account = SchoolAgentForm({**data, 'requested_role': 'academic_officer', 'user_type': 'utilisateur'})
    if not account.is_valid():
        raise ValidationError([error for errors in account.errors.values() for error in errors])
    user = account.agent
    user.institute = space.school
    user.set_password(data['password'])
    try:
        with transaction.atomic():
            user.save()
            UserModulePermission.objects.create(
                user=user, user_type='utilisateur', allowed_modules=['archives'], archive_sessions=years,
                can_create=False, can_edit=False, can_delete=False, can_print=True, can_export=False,
                updated_by=request.user)
    except IntegrityError:
        raise ValidationError('Cet identifiant est indisponible.') from None
    return f'Compte « {user.username} » créé, limité à la consultation des archives.'


def _post(request, space, sessions):
    action = request.POST.get('action')
    if not space.management:
        raise PermissionDenied
    if action == 'create_archive_session':
        year = forms.IntegerField(min_value=1990, max_value=timezone.localdate().year + 1).clean(request.POST.get('year'))
        session, created = AcademicSession.objects.get_or_create(year=year, defaults={'created_by': request.user})
        return (f'Année {session} disponible pour vos dossiers.' if created
                else f'L’année {session} existe déjà.')
    if action == 'add_archive_login':
        return _add_login(request, space, sessions)
    if action == 'remove_archive_login':
        user = next((u for u in readers(space.school) if str(u.pk) == request.POST.get('user_id')), None)
        if not user:
            raise PermissionDenied
        permission = user.module_permission
        permission.allowed_modules = [key for key in permission.allowed_modules if key != 'archives']
        permission.archive_sessions = []
        permission.updated_by = request.user
        permission.save()
        return f'Archives fermées au compte « {user.username} ».'
    raise PermissionDenied


@login_required
@never_cache
def archives_hub(request):
    space = workspace(request)
    sessions = school_sessions(space)
    if request.method == 'POST':
        try:
            messages.success(request, _post(request, space, sessions))
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        return redirect('school_modules:archives_hub')

    requested = request.GET.get('session')
    selected = next((s for s in sessions if str(s.pk) == requested), None)
    if requested and not selected:
        raise PermissionDenied
    # Sans choix, ouvrir la dernière année terminée plutôt que l'année en cours.
    past = [s for s in sessions if not space.session or s.year < space.session.year]
    selected = selected or next(iter(past or sessions), None)
    tabs = {key: label for key, label in TABS.items() if key != 'versements' or space.finance}
    tab = request.GET.get('vue', 'eleves')
    if tab not in tabs:
        raise PermissionDenied
    query = request.GET.get('q', '').strip()[:80]
    rows, total, decided = [], None, 0
    if selected and tab == 'versements':
        rows = payments(space.school, selected)
        total = sum(row['amount'] for row in rows)
    elif selected:
        rows = pupils(space.school, selected)
        if tab == 'resultats':
            rows = [row for row in rows if row.get('result')]
            rows.sort(key=lambda row: (row['classroom'], row['result'].annual_rank or 10**6, row['name']))
            decided = sum(row['result'].is_published for row in rows)
    if query:
        word = query.casefold()
        rows = [row for row in rows if word in ' '.join(
            str(row.get(key) or '') for key in ('name', 'matricule', 'classroom', 'receipt')).casefold()]
    if selected and 'export' in request.GET:
        if not space.can_export:
            raise PermissionDenied
        return _export(tab, selected, rows)
    return render(request, 'school_modules/archives_hub.html', dict(
        space=space, sessions=sessions, selected=selected, tabs=tabs, tab=tab, query=query, count=len(rows),
        link=f'session={selected.pk}&vue={tab}&' if selected else '',
        total=total, decided=decided, page=Paginator(rows, 50).get_page(request.GET.get('page')),
        readers=readers(space.school) if space.management else [],
    ))


def _export(tab, session, rows):
    if tab == 'versements':
        headers = ['Reçu', 'Élève', 'Date', 'Type', 'Montant (FCFA)']
        data = [[r['receipt'], r['name'], r['day'].strftime('%d/%m/%Y'), r['kind'], int(r['amount'])] for r in rows]
    elif tab == 'resultats':
        headers = ['Matricule', 'Élève', 'Classe', 'T1', 'T2', 'T3', 'Moyenne annuelle', 'Rang', 'Décision', 'État']
        number = lambda value: float(value) if value is not None else ''  # noqa: E731
        data = [[r['matricule'], r['name'], r['classroom'], number(r['result'].avg_t1), number(r['result'].avg_t2),
                 number(r['result'].avg_t3), number(r['result'].mga), r['result'].annual_rank or '',
                 r['result'].get_council_decision_display(), r['result'].get_validation_status_display()] for r in rows]
    else:
        headers = ['Matricule', 'Élève', 'Sexe', 'Classe']
        data = [[r['matricule'], r['name'], r['gender'], r['classroom']] for r in rows]
    return export_tabular_response(f'archives-{session.year}-{tab}.xlsx', headers, data)
