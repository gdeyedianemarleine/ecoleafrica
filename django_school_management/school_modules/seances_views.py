"""Suivi des séances : état, motifs, rattrapages, jours sans cours et heures proposées à la paie."""
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import CahierDeTexteEntry, Department
from .planning import conflicts, selected
from .planning_grille import lock
from .seances import COLUMNS, FILTERS, MAX_DAYS, Register, allowed, clocking, count, month_hours, summary
from .seances_models import LessonFollowUp, LessonSettings, SchoolClosure, journal
from .services import fill_sheet, workbook_response
from .workspace import workspace

NOTE = 'Suivi des séances'
DATE = dict(input_formats=['%Y-%m-%d'], widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
HOUR = dict(input_formats=['%H:%M'], widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))


def _space(request):
    space = workspace(request)
    if not allowed(space):
        raise PermissionDenied
    space.manages = space.role != 'teacher'
    return space


def _day(value, default=None):
    try:
        found = date.fromisoformat(value or '')
    except ValueError:
        return default
    return found if 2000 <= found.year <= 2100 else default


def _period(space, params):
    """Du premier jour du mois à aujourd'hui, sauf dates choisies."""
    today = timezone.localdate()
    config = getattr(space.school, 'configuration_ecole', None)
    last = min(filter(None, (today, config and config.fin)))
    end = min(_day(params.get('au'), last), today)
    start = _day(params.get('du'), end.replace(day=1))
    start = min(start, end)
    return max(start, end - timedelta(days=MAX_DAYS - 1)), end


def _address(lesson):
    return reverse('school_modules:seance') + '?' + urlencode(dict(
        classe=lesson.department.pk, matiere=lesson.subject.pk, jour=lesson.day.isoformat(),
        heure=f'{lesson.start:%H:%M}'))


def _export(space, lessons, start, end):
    from openpyxl import Workbook

    book = Workbook()
    names = [label for _, label in COLUMNS]
    keys = [key for key, _ in COLUMNS]
    for sheet, title, by, first in ((book.active, 'Par professeur', 'teacher', 'Professeur'),
                                    (book.create_sheet(), 'Par classe', 'department', 'Classe')):
        sheet.title = title
        fill_sheet(sheet, [first, *names], [[row['name'], *(row['total'][key] for key in keys)]
                                            for row in summary(lessons, by)])
    fill_sheet(book.create_sheet('Séances'), [
        'Date', 'Début', 'Fin', 'Classe', 'Matière', 'Professeur', 'État', 'Assurée par', 'Suite', 'Motif', 'Suivi du motif'], [[
            row.day, row.start, row.end, row.department.name.split(' · ')[0], row.subject.name,
            row.teacher.name if row.teacher else '', row.state_label, row.replacement, row.follow_label,
            row.follow.reason if row.follow else '', row.follow.get_reason_status_display() if row.follow else '',
        ] for row in reversed(lessons)])
    return workbook_response(book, f'seances-{start:%Y%m%d}-{end:%Y%m%d}')


@login_required
@never_cache
@require_http_methods(['GET'])
def lessons(request):
    space, params = _space(request), request.GET
    start, end = _period(space, params)
    register = Register(space, start, end)
    classes = {row.department.pk: row.department for row in register.lessons}
    teachers = {row.teacher.pk: row.teacher for row in register.lessons if row.teacher}
    found, state = register.lessons, params.get('etat') if params.get('etat') in FILTERS else ''
    for name, field, known in (('classe', 'department', classes), ('professeur', 'teacher', teachers)):
        if params.get(name):
            found = [row for row in found if getattr(row, field) and str(getattr(row, field).pk) == params[name]]
    total = count(found)
    if 'export' in params:
        if not space.can_export:
            raise PermissionDenied
        return _export(space, [row for row in found if row.matches(state)], start, end)
    rows = Paginator([row for row in found if row.matches(state)], 25).get_page(params.get('page'))
    for row in rows:
        row.url = _address(row)
    makeups = {(f.makeup_date, f.department_id, f.subject_id) for f in LessonFollowUp.objects.filter(
        institute=space.school, makeup_date__range=(start, end))}
    config = getattr(space.school, 'configuration_ecole', None)
    return render(request, 'school_modules/seances/liste.html', {
        'space': space, 'start': start, 'end': end, 'today': timezone.localdate(), 'page_obj': rows, 'state': state,
        'filters': FILTERS, 'columns': COLUMNS,
        'totals': [(label, total[key]) for key, label in COLUMNS], 'replaced': total['replaced'],
        'tables': [(label, first, [(row['name'], [(c, row['total'][k]) for k, c in COLUMNS]) for row in summary(found, by)])
                   for label, first, by in ([('Par professeur', 'Professeur', 'teacher')] if space.manages else [])
                   + [('Par classe', 'Classe', 'department')]],
        'classes': sorted(classes.values(), key=lambda d: d.name), 'teachers': sorted(teachers.values(), key=lambda t: t.name),
        'class_id': params.get('classe', ''), 'teacher_id': params.get('professeur', ''),
        'closed': len(register.closed), 'no_start': not (config and config.rentree),
        'extras': sum((e.session_date, e.department_id, e.subject_id) not in makeups for e in register.extras),
        'query': urlencode([(k, v) for k, v in params.items() if k not in ('page', 'export')]),
    })


class ReasonForm(forms.Form):
    reason = forms.CharField(label='Motif', max_length=250)


class MakeupForm(forms.Form):
    makeup_date = forms.DateField(label='Date du rattrapage', **DATE)
    makeup_start = forms.TimeField(label='Début', **HOUR)
    makeup_end = forms.TimeField(label='Fin', **HOUR)


def _find(space, params):
    """La séance demandée, si elle existe dans l'emploi du temps visible par ce compte."""
    day = _day(params.get('jour'))
    try:
        start = time.fromisoformat(params.get('heure', ''))
    except ValueError:
        start = None
    if not day or not start or day > timezone.localdate():
        raise Http404
    department = selected(Department.objects.filter(institute=space.school), params.get('classe'))
    for row in Register(space, day, day, department).lessons:
        if row.start == start and str(row.subject.pk) == params.get('matiere'):
            return row
    raise Http404


def _makeup_clash(space, item):
    """Un rattrapage ne se place pas sur un autre cours, sauf un jour sans cours."""
    from .models import TimetableSlot

    day, start, end = item.makeup_date, item.makeup_start, item.makeup_end
    others = LessonFollowUp.objects.filter(
        institute=space.school, makeup_date=day, makeup_status__in=('pending', 'validated'),
        makeup_start__lt=end, makeup_end__gt=start).exclude(pk=item.pk)
    for other in others.select_related('department'):
        if other.department_id == item.department_id or (item.teacher_id and other.teacher_id == item.teacher_id):
            return (f'Un autre rattrapage est déjà prévu : {other.department.name.split(" · ")[0]}, '
                    f'de {other.makeup_start:%H:%M} à {other.makeup_end:%H:%M}.')
    if SchoolClosure.objects.filter(institute=space.school, start__lte=day, end__gte=day).exists():
        return ''
    slots = TimetableSlot.objects.filter(department__institute=space.school, day_of_week=day.isoweekday()).select_related(
        'department', 'subject', 'teacher')
    return conflicts(slots, item.department_id, item.teacher_id, '', start, end)


def _own(space, item):
    number = space.user.employee_or_student_id
    return bool(number and item.teacher and item.teacher.employee_id == number)


def _act(request, space, lesson, item):
    """Appliquer une action. Renvoie le message à afficher."""
    action, user = request.POST.get('action'), request.user
    today = timezone.localdate()

    def manager():
        if not space.manages:
            raise PermissionDenied
        if _own(space, item):
            raise ValidationError('Une autre personne de la direction doit décider pour vos propres cours.')
        item.decided_by, item.decided_at = user, timezone.now()

    def need(condition, text='Cette séance a changé entre-temps. Vérifiez son état.'):
        if not condition:
            raise ValidationError(text)

    if action == 'justifier':
        form = ReasonForm(request.POST)
        need(form.is_valid(), 'Indiquez le motif, en 250 caractères au plus.')
        need(space.manages or item.reason_status != 'accepted', 'Le motif est déjà accepté.')
        item.reason, item.reason_status = form.cleaned_data['reason'], 'pending'
        text = 'Motif transmis à la direction.'
        if space.manages and not _own(space, item):
            manager()
            item.reason_status, text = 'accepted', 'Séance justifiée.'
        journal(item, user, f'Motif : {item.reason}')
    elif action in ('accepter_motif', 'refuser_motif'):
        manager()
        need(item.reason and item.reason_status in ('pending', 'accepted', 'refused'))
        item.reason_status = 'accepted' if action == 'accepter_motif' else 'refused'
        text = item.get_reason_status_display() + '.'
        journal(item, user, text)
    elif action in ('dispenser', 'demander_rattrapage'):
        manager()
        need(item.makeup_status != 'validated')
        item.dispensed = action == 'dispenser'
        text = 'Séance classée sans rattrapage.' if item.dispensed else 'Séance de nouveau à rattraper.'
        journal(item, user, text)
    elif action == 'declarer':
        need(item.makeup_status != 'validated', 'Le rattrapage est déjà validé.')
        need(not item.dispensed, 'La direction a classé cette séance sans rattrapage.')
        form = MakeupForm(request.POST)
        need(form.is_valid(), 'Indiquez la date, le début et la fin du rattrapage.')
        for name, value in form.cleaned_data.items():
            setattr(item, name, value)
        item.clean()
        need(item.makeup_date <= today + timedelta(days=MAX_DAYS), 'Vérifiez la date du rattrapage.')
        clash = _makeup_clash(space, item)
        need(not clash, clash)
        item.makeup_status = 'pending'
        text = 'Rattrapage déclaré. La direction doit le valider une fois fait.'
        journal(item, user, f'Rattrapage déclaré le {item.makeup_date:%d/%m/%Y}, '
                            f'{item.makeup_start:%H:%M} – {item.makeup_end:%H:%M}')
    elif action == 'annuler_declaration':
        need(item.makeup_status == 'pending')
        item.makeup_status, item.makeup_date, item.makeup_start, item.makeup_end = '', None, None, None
        text = 'Déclaration annulée.'
        journal(item, user, text)
    elif action == 'valider':
        manager()
        need(item.makeup_status == 'pending')
        need((item.makeup_date, item.makeup_end) <= (today, timezone.localtime().time()) or item.makeup_date < today,
             'Le rattrapage n’a pas encore eu lieu. Validez-le ensuite.')
        item.makeup_status, text = 'validated', 'Rattrapage validé.'
        journal(item, user, text)
    elif action == 'refuser':
        manager()
        need(item.makeup_status in ('pending', 'validated'))
        form = ReasonForm(request.POST)
        need(form.is_valid(), 'Indiquez la raison du refus.')
        item.makeup_status, text = 'refused', 'Rattrapage refusé.'
        journal(item, user, f'Rattrapage refusé : {form.cleaned_data["reason"]}')
    else:
        raise PermissionDenied
    return text


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def lesson(request):
    space = _space(request)
    if request.method == 'POST':
        with transaction.atomic():
            lock(space)
            row = _find(space, request.GET)
            address = _address(row)
            item = row.follow or LessonFollowUp(
                institute=space.school, department=row.department, subject=row.subject, day=row.day,
                start_time=row.start, end_time=row.end)
            item.teacher = item.teacher or row.teacher
            try:
                if not row.missed:
                    raise ValidationError('Cette séance n’est pas comptée comme non faite.')
                text = _act(request, space, row, item)
                item.save()
                messages.success(request, text)
            except ValidationError as error:
                messages.error(request, ' '.join(error.messages))
        return redirect(address)
    row = _find(space, request.GET)
    item = row.follow
    recorded = bool(item and item.makeup_date and CahierDeTexteEntry.objects.filter(
        department=row.department, subject=row.subject, session_date=item.makeup_date).exists())
    return render(request, 'school_modules/seances/fiche.html', {
        'space': space, 'lesson': row, 'item': item, 'recorded': recorded, 'today': timezone.localdate(),
        'decides': space.manages and not (item and _own(space, item)), 'clocking': clocking(space, row.teacher, row.day),
        'closed_makeup': item and item.makeup_status == 'validated',
    })


class ClosureForm(forms.ModelForm):
    class Meta:
        model = SchoolClosure
        fields = ('kind', 'label', 'start', 'end')
        widgets = {name: forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}) for name in ('start', 'end')}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['end'].required = False
        self.fields['end'].help_text = 'Laissez vide pour un seul jour.'

    def clean(self):
        data = super().clean()
        if data.get('start') and 'end' not in self.errors:
            data['end'] = data.get('end') or data['start']
            if data['end'] < data['start']:
                self.add_error('end', 'Le dernier jour doit suivre le premier.')
            elif (data['end'] - data['start']).days > 150:
                self.add_error('end', 'Une fermeture dure 150 jours au plus. Vérifiez les dates.')
        return data


class SettingsForm(forms.ModelForm):
    class Meta:
        model = LessonSettings
        fields = ('valid_from',)
        widgets = {'valid_from': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})}

    def clean_valid_from(self):
        value = self.cleaned_data['valid_from']
        if value and value > timezone.localdate():
            raise ValidationError('Cette date ne peut pas être future.')
        return value


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def closures(request):
    space = _space(request)
    if not space.can_create_schedule:
        raise PermissionDenied
    rows = SchoolClosure.objects.filter(institute=space.school)
    settings = LessonSettings.objects.filter(institute=space.school).first() or LessonSettings(institute=space.school)
    action = request.POST.get('action')
    form, options = ClosureForm(), SettingsForm(instance=settings)
    if request.method == 'POST':
        if action == 'delete_closure':
            row = selected(rows, request.POST.get('jour'))
            row.delete()
            messages.success(request, f'« {row.label} » retiré. Les cours de ces jours comptent de nouveau.')
            return redirect('school_modules:seances_conges')
        if action == 'add_closure':
            form = ClosureForm(request.POST)
            if form.is_valid():
                form.instance.institute, form.instance.created_by = space.school, request.user
                form.save()
                messages.success(request, 'Jours sans cours enregistrés.')
                return redirect('school_modules:seances_conges')
        elif action == 'debut':
            options = SettingsForm(request.POST, instance=settings)
            if options.is_valid():
                options.instance.updated_by, options.instance.saved_on = request.user, timezone.localdate()
                options.save()
                messages.success(request, 'Date enregistrée.')
                return redirect('school_modules:seances_conges')
        else:
            raise PermissionDenied
    return render(request, 'school_modules/seances/conges.html', {
        'space': space, 'form': form, 'options': options, 'page_obj': Paginator(rows.order_by('-start'), 30).get_page(
            request.GET.get('page')), 'can_delete': not space.permissions or space.permissions.can_delete})


def _propose(request, space, first, rows, eligible):
    """Déposer un élément « à valider » dans la paie. Une valeur saisie ou validée n'est jamais remplacée."""
    from django_school_management.payroll.models import MonthlyVariable, StaffFile
    from django_school_management.payroll.services.variables import record

    row = next((r for r in rows if str(r['teacher'].pk) == request.POST.get('professeur')), None)
    staff = row and eligible.get(row['teacher'].pk)
    kind = request.POST.get('nature')
    if not staff or kind not in ('course', 'vacation'):
        raise Http404
    try:
        shown = Decimal(request.POST.get('heures', ''))
    except InvalidOperation:
        shown = None
    if shown != row['total']:
        raise ValidationError('Les heures ont changé depuis l’affichage. Vérifiez-les avant de les proposer.')
    if not row['total']:
        raise ValidationError('Aucune heure à proposer.')
    StaffFile.objects.select_for_update().get(pk=staff.pk)
    known = {v.kind: v for v in MonthlyVariable.objects.filter(staff=staff, period=first, kind__in=('course', 'vacation'))}
    other = known.get('vacation' if kind == 'course' else 'course')
    if other and other.note.startswith(NOTE) and other.status != 'rejected':
        raise ValidationError('Ces heures sont déjà proposées sous une autre nature. Refusez d’abord cette proposition dans la paie.')
    old = known.get(kind)
    if old and old.status != 'rejected' and (
            old.status == 'validated' or (old.source != 'timetable' and not old.note.startswith(NOTE))):
        raise ValidationError(f'La paie contient déjà {old.value} h, saisies ou validées. Corrigez-les dans la paie si besoin.')
    record(MonthlyVariable(
        institute=space.school, staff=staff, period=first, kind=kind, value=row['total'],
        note=f'{NOTE} : {row["done"]} h faites, {row["made_up"]} h rattrapées.'), request.user, request)


@login_required
@never_cache
@require_http_methods(['GET', 'POST'])
def lesson_hours(request):
    from django_school_management.payroll.models import MonthlyVariable
    from django_school_management.payroll.rights import capabilities
    from django_school_management.payroll.services.runs import eligible as eligible_staff

    space = _space(request)
    today = timezone.localdate()
    first = min(_day((request.POST.get('mois') or request.GET.get('mois', '')) + '-01', today.replace(day=1)),
                today.replace(day=1))
    last = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    proposes = (space.manages and 'hours' in capabilities(request) and space.can_create and space.can_edit
                and space.policy.finance_mode == 'open')
    if request.method == 'POST' and not proposes:
        raise PermissionDenied
    register, rows = month_hours(space, first, last)
    staff = {s.teacher_id: s for s in eligible_staff(space.school, first) if s.teacher_id} if proposes else {}
    if request.method == 'POST':
        try:
            with transaction.atomic():
                _propose(request, space, first, rows, staff)
            messages.success(request, 'Heures proposées à la paie. Elles restent à valider dans « Heures et absences ».')
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        return redirect(reverse('school_modules:seances_heures') + f'?mois={first:%Y-%m}')
    known = {}
    for value in MonthlyVariable.objects.filter(
            staff__in=staff.values(), period=first, kind__in=('course', 'vacation')).order_by('kind'):
        known.setdefault(value.staff_id, []).append(value)
    contracts = {}
    if staff:
        from django_school_management.payroll.models import StaffContract
        for contract in StaffContract.objects.filter(staff__in=staff.values(), start__lte=last).order_by('start', 'pk'):
            contracts[contract.staff_id] = contract.kind
    for row in rows:
        person = staff.get(row['teacher'].pk)
        row.update(staff=person, payroll=known.get(person.pk, []) if person else [],
                   vacation=bool(person and contracts.get(person.pk) == 'vacation'))
    return render(request, 'school_modules/seances/heures.html', {
        'space': space, 'rows': rows, 'month': first, 'current': first == today.replace(day=1), 'proposes': proposes,
        'closed': len(register.closed), 'today': today})
