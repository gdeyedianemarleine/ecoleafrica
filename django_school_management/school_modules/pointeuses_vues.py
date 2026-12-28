"""Pages du pointage : pointeuses, codes à rattacher, passages du jour, bilan du mois et horaires."""
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Min
from django.http import FileResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import pointeuses
from .personnel_forms import EmployeeChoice, employees
from .personnel_models import ClockBadge
from .planning import selected
from .pointeuses_jour import (
    GROUPS, counts, day_rows, group_of, may_see, month_rows, read_day, read_month, refusals, roster, today,
)
from .presence import (
    MARK, Hours, in_days, local, match_unknown, own_marks, prepare_messages, settings_for, unknown, update_days,
)
from .presence_models import (
    WEEKDAYS, AccessCard, ClassHours, ClockDevice, Passage, PresenceDay, PresenceSettings,
)
from .role_policy import EDUCATORS
from .seances_models import SchoolClosure
from .seances_views import ClosureForm
from .services import export_tabular_response
from .vie_models import DailyAttendance
from .workspace import workspace

RELAY = Path(settings.BASE_DIR) / 'outils_pointeuse' / 'relais_pointeuse.py'
ABSENT = MARK + ' · aucun passage, journée clôturée'
STATES = {'passages': 'Avec un passage', 'presents': 'Encore présents', 'sortis': 'Sortis', 'retards': 'En retard',
          'sans': 'Sans passage'}


def clocks(view):
    """Pages techniques : direction et informaticien. Toute écriture demande le droit de modifier."""
    @login_required
    @never_cache
    @wraps(view)
    def checked(request, *args, **kwargs):
        space = workspace(request)
        if not space.school or not space.staff_time or (request.method == 'POST' and not space.can_edit):
            raise PermissionDenied
        return view(request, space, *args, **kwargs)
    return checked


# --- Pointeuses --------------------------------------------------------------------------------------------

class DeviceForm(forms.ModelForm):
    require_key = forms.BooleanField(label='Exiger la clé de l’appareil (envoi direct seulement)', required=False)

    class Meta:
        model = ClockDevice
        fields = ['name', 'serial', 'mode', 'direction', 'location']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['require_key'].initial = self.instance.details.get('require_key', False)
        if self.instance.pk and self.instance.passages.exists():
            # Changer d'appareil sous le même nom mélangerait deux historiques.
            del self.fields['serial']

    def clean_serial(self):
        serial = self.cleaned_data['serial'].strip()
        if not pointeuses.SERIAL.fullmatch(serial):
            raise ValidationError('Recopiez le numéro affiché par l’appareil : 4 à 40 lettres ou chiffres, sans espace.')
        if ClockDevice.objects.filter(serial=serial).exclude(pk=self.instance.pk).exists():
            raise ValidationError('Ce numéro est déjà enregistré. Vérifiez-le sur l’appareil ou contactez l’assistance.')
        return serial

    def save(self, commit=True):
        device = self.instance
        required = self.cleaned_data['require_key'] and self.cleaned_data['mode'] == 'push'
        device.details = {**device.details, 'require_key': required}
        if 'mode' in self.changed_data and device.pk:
            device.key_hash = ''  # la clé d'un mode ne vaut pas pour l'autre
        return super().save(commit)


def _state(device):
    if not device.enabled:
        return 'Désactivée'
    if not device.last_seen:
        return 'Jamais vue'
    return 'Muette' if pointeuses.silent([device]) else 'En service'


@clocks
def devices(request, space):
    form = DeviceForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        device = form.save(commit=False)
        # Seule la direction autorise un appareil à envoyer des passages.
        device.institute, device.created_by, device.enabled = space.school, request.user, space.management
        device.save()
        messages.success(request, 'Pointeuse enregistrée. Suivez le guide pour la raccorder.' if device.enabled else
                         'Pointeuse enregistrée. La direction doit encore l’autoriser.')
        return redirect('school_modules:pointeuse', device.pk)
    rows = list(ClockDevice.objects.filter(institute=space.school))
    for row in rows:
        row.state = _state(row)
    codes = unknown(space.school).order_by().values('pin').distinct().count()
    return render(request, 'school_modules/pointage/pointeuses.html', {
        'space': space, 'title': 'Pointeuses', 'rows': rows, 'form': form, 'codes': codes})


@clocks
def device_page(request, space, pk):
    device = selected(ClockDevice.objects.filter(institute=space.school), str(pk))
    action, key = request.POST.get('action'), ''
    form = DeviceForm(request.POST if action == 'modifier' else None, instance=device)
    if action == 'modifier' and form.is_valid():
        form.save()
        messages.success(request, 'Réglages enregistrés.')
    elif action == 'cle':
        # Affichée dans cette réponse seulement, jamais relue ensuite.
        key = pointeuses.new_key(device)
    elif action in ('activer', 'desactiver'):
        if not space.management:
            raise PermissionDenied
        device.enabled = action == 'activer'
        device.save(update_fields=['enabled', 'modified'])
        messages.success(request, 'Pointeuse autorisée.' if device.enabled else
                         'Pointeuse désactivée. Ses envois sont refusés, ses passages déjà reçus sont conservés.')
    elif action == 'revoquer':
        device.key_hash = ''
        device.save(update_fields=['key_hash', 'modified'])
        messages.success(request, 'Clé révoquée. Le relais ne peut plus rien envoyer.')
    elif action == 'effacer_refus':
        device.details = {name: value for name, value in device.details.items() if name != 'refused'}
        device.save(update_fields=['details', 'modified'])
        messages.success(request, 'Alerte effacée.')
    elif request.method == 'POST' and action != 'modifier':
        raise PermissionDenied
    if request.method == 'POST' and not key and not form.errors:
        return redirect('school_modules:pointeuse', device.pk)
    device.refresh_from_db()
    return render(request, 'school_modules/pointage/pointeuse.html', {
        'space': space, 'title': device.name, 'device': device, 'state': _state(device), 'form': form, 'key': key,
        'host': request.get_host(), 'api': request.build_absolute_uri(reverse('relais_pointeuse')),
        'refused': device.details.get('refused'), 'last': device.passages.first(),
        'today': device.passages.filter(in_days(today())).count(), 'now': local(timezone.now()),
    })


@clocks
def relay_script(request, space):
    return FileResponse(RELAY.open('rb'), as_attachment=True, filename=RELAY.name, content_type='text/x-python')


# --- Codes inconnus ----------------------------------------------------------------------------------------

class LinkForm(forms.Form):
    pin = forms.CharField(widget=forms.HiddenInput, max_length=32)
    user = EmployeeChoice(queryset=None, required=False, label='Compte du personnel', empty_label='Choisir un salarié')
    card = forms.CharField(label='Ou numéro de carte active', required=False, max_length=30)

    def __init__(self, school, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.school = school
        self.fields['user'].queryset = employees(school)

    def clean(self):
        data = super().clean()
        pin, user, number = data.get('pin'), data.get('user'), (data.get('card') or '').strip()
        if bool(user) == bool(number):
            raise ValidationError('Choisissez un salarié ou indiquez un numéro de carte.')
        if not unknown(self.school).filter(pin=pin).exists():
            raise ValidationError('Ce code n’est plus à rattacher.')
        held = AccessCard.objects.filter(institute=self.school, status='active', pin=pin).first()
        if held:
            raise ValidationError(f'Ce code est celui de la carte {held.number}, hors de sa période de validité. '
                                  'Corrigez les dates de la carte.')
        if user:
            other = ClockBadge.objects.filter(institute=self.school, user=user).first()
            if other:
                raise ValidationError(f'Ce salarié a déjà le code {other.badge}. Changez-le dans « Import ZKTime ».')
        else:
            data['held'] = AccessCard.objects.filter(institute=self.school, status='active', number__iexact=number).first()
            if not data['held']:
                raise ValidationError('Aucune carte active de votre école ne porte ce numéro.')
            data['held'].pin = pin
            data['held'].clean_fields(exclude=[f.name for f in AccessCard._meta.fields if f.name != 'pin'])
        return data


@clocks
def unknown_codes(request, space):
    school, form = space.school, None
    if request.method == 'POST' and request.POST.get('action') == 'retraiter':
        count = match_unknown(school)
        messages.success(request, f'{count} passage(s) repris.')
        return redirect('school_modules:codes_inconnus')
    if request.method == 'POST':
        form = LinkForm(school, request.POST)
        if form.is_valid():
            data = form.cleaned_data
            try:
                with transaction.atomic():
                    if data.get('held'):
                        data['held'].save(update_fields=['pin', 'modified'])
                    else:
                        ClockBadge.objects.create(institute=school, user=data['user'], badge=data['pin'])
                    count = match_unknown(school, data['pin'])
            except IntegrityError:
                form.add_error(None, 'Ce code vient d’être attribué à une autre personne.')
            else:
                messages.success(request, f'Code {data["pin"]} rattaché. {count} passage(s) repris.')
                return redirect('school_modules:codes_inconnus')
    rows = unknown(school).order_by().values('pin').annotate(
        total=Count('pk'), first=Min('at'), last=Max('at')).order_by('-last')
    page = Paginator(rows, 25).get_page(request.GET.get('page'))
    chosen = form['pin'].value() if form else request.GET.get('code')
    if chosen and not form and unknown(school).filter(pin=chosen).exists():
        form = LinkForm(school, initial={'pin': chosen})
    return render(request, 'school_modules/pointage/codes.html', {
        'space': space, 'title': 'Codes à rattacher', 'items': page, 'form': form, 'chosen': chosen,
        'refused': Passage.objects.filter(institute=school).exclude(refused='').count()})


# --- Horaires ----------------------------------------------------------------------------------------------

def days_field():
    return forms.TypedMultipleChoiceField(label='Jours de cours', choices=WEEKDAYS, coerce=int,
                                          widget=forms.CheckboxSelectMultiple)


class SettingsForm(forms.ModelForm):
    student_days = days_field()

    class Meta:
        model = PresenceSettings
        exclude = ('institute',)
        widgets = {name: forms.TimeInput(format='%H:%M', attrs={'type': 'time'})
                   for name in ('student_start', 'student_end', 'staff_start', 'staff_end')}

    def clean(self):
        data = super().clean()
        for who in ('student', 'staff'):
            start, end = data.get(who + '_start'), data.get(who + '_end')
            if start and end and end <= start:
                self.add_error(who + '_end', 'Le départ doit suivre l’arrivée.')
        for name, limit in (('tolerance', 120), ('repeat_minutes', 60)):
            if (data.get(name) or 0) > limit:
                self.add_error(name, f'Indiquez {limit} minutes au plus.')
        if data.get('mark_students') and not data.get('student_start') and not ClassHours.objects.filter(
                institute=self.instance.institute).exists():
            self.add_error('student_start', 'Indiquez l’heure d’arrivée des élèves, ou l’horaire d’une classe, pour remplir l’appel.')
        if data.get('notify_parents') and not data.get('mark_students'):
            self.add_error('notify_parents', 'Activez d’abord le remplissage de l’appel.')
        return data


class ClassHoursForm(forms.Form):
    classes = forms.ModelMultipleChoiceField(label='Classes', queryset=None, widget=forms.CheckboxSelectMultiple)
    days = days_field()
    start = forms.TimeField(label='Arrivée', widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))
    end = forms.TimeField(label='Départ', required=False, widget=forms.TimeInput(format='%H:%M', attrs={'type': 'time'}))

    def __init__(self, departments, *args, **kwargs):
        super().__init__(*args, prefix='classe', **kwargs)
        self.fields['classes'].queryset = departments
        if len(departments) == 1:
            self.fields['classes'].initial = [departments[0].pk]

    def clean(self):
        data = super().clean()
        if data.get('start') and data.get('end') and data['end'] <= data['start']:
            self.add_error('end', 'Le départ doit suivre l’arrivée.')
        return data

    def save(self, school):
        for department in self.cleaned_data['classes']:
            for day in self.cleaned_data['days']:
                ClassHours.objects.update_or_create(department=department, weekday=day, defaults={
                    'institute': school, 'start': self.cleaned_data['start'], 'end': self.cleaned_data['end']})


class NoClassForm(ClosureForm):
    """Même calendrier que les séances des professeurs : les congés ne se saisissent qu'une fois."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, prefix='conge', **kwargs)


def _plans(school):
    """Horaires propres, regroupés : [(classe, [(jours, arrivée, départ)])]."""
    names, plans = dict(WEEKDAYS), {}
    for row in ClassHours.objects.filter(institute=school).select_related('department').order_by(
            'department__name', 'department_id', 'weekday'):
        plans.setdefault(row.department, {}).setdefault((row.start, row.end), []).append(names[row.weekday].lower())
    return [(department, [(', '.join(days), start, end) for (start, end), days in found.items()])
            for department, found in plans.items()]


@login_required
@never_cache
def presence_settings(request):
    space = workspace(request)
    if not space.school or not space.management or 'staff_time' in space.denied:
        raise PermissionDenied
    if request.method == 'POST' and not space.can_edit:
        raise PermissionDenied
    school, action = space.school, request.POST.get('action')
    data = request.POST if request.method == 'POST' else None
    form = SettingsForm(data if not action else None, instance=settings_for(school))
    hours = ClassHoursForm(space.populated_departments(), data if action == 'classe' else None)
    closing = NoClassForm(data if action == 'conge' else None)
    change = None
    if data is None:
        pass
    elif not action:
        change = form.save if form.is_valid() else None
    elif action == 'classe':
        change = (lambda: hours.save(school)) if hours.is_valid() else None
    elif action == 'conge':
        closing.instance.institute, closing.instance.created_by = school, request.user
        change = closing.save if closing.is_valid() else None
    elif action == 'retirer_classe':
        change = ClassHours.objects.filter(
            institute=school, department=selected(space.departments, request.POST.get('classe'))).delete
    elif action == 'retirer_conge':
        change = selected(SchoolClosure.objects.filter(institute=school), request.POST.get('conge')).delete
    else:
        raise PermissionDenied
    if change:
        with transaction.atomic():
            change()
            # Les passages d'aujourd'hui suivent les nouveaux horaires. Les jours passés ne sont pas réécrits.
            update_days(school, Passage.objects.filter(in_days(today()), institute=school))
        messages.success(request, 'Horaires enregistrés.')
        return redirect('school_modules:pointage_reglages')
    return render(request, 'school_modules/pointage/reglages.html', {
        'space': space, 'title': 'Horaires et retards', 'form': form, 'hours': hours, 'closing': closing,
        'plans': _plans(school), 'closures': SchoolClosure.objects.filter(institute=school)})


# --- Clôture d'une journée ---------------------------------------------------------------------------------

def may_close(space):
    return bool(space.academic and space.can_edit and (
        space.management or space.role in EDUCATORS | {'directeur_etudes', 'academic_officer'}))


@transaction.atomic
def close_day(space, day, departments, user):
    """Marquer absents les élèves des classes choisies, ayant cours ce jour, sans passage et sans appel.

    Renvoie (absents, élèves au passage refusé). Ces derniers ne sont notés ni présents ni absents : à vérifier.
    """
    school, rules, now = space.school, settings_for(space.school), local(timezone.now())
    hours = Hours(school, rules)
    if not rules.mark_students or not hours.known:
        raise ValidationError('Activez le remplissage de l’appel et indiquez l’heure d’arrivée dans les horaires.')
    if not departments:
        raise ValidationError('Choisissez au moins une classe.')
    for department in departments:
        plan = hours.of(department.pk, day)
        if not plan:
            raise ValidationError(f'{department.name} n’a pas cours le {day:%d/%m/%Y}. Aucune absence n’a été enregistrée.')
        if not plan[0]:
            raise ValidationError(f'Indiquez l’heure d’arrivée de {department.name} dans les horaires.')
        if day > now.date() or (day == now.date() and now.time() <= plan[0]):
            raise ValidationError(f'Attendez la fin de l’arrivée des élèves de {department.name} pour clôturer.')
    students = {s.pk: s for s in roster(space).filter(admission_student__choosen_department__in=departments)}
    passages = Passage.objects.filter(in_days(day), institute=school, student__in=students)
    seen = passages.filter(refused='')
    update_days(school, seen)  # les réglages ont pu être activés après les passages
    known = set(DailyAttendance.objects.filter(institute=school, day=day, student__in=students)
                .values_list('student_id', flat=True)) | set(seen.values_list('student_id', flat=True))
    doubtful = set(passages.exclude(refused='').values_list('student_id', flat=True)) - known
    missing = [pk for pk in students if pk not in known | doubtful]
    # `bulk_create` n'émet pas de signal : aucun SMS automatique ne part de cette clôture.
    DailyAttendance.objects.bulk_create([DailyAttendance(
        institute=school, student_id=pk, day=day, status='absent', note=ABSENT,
        department_id=students[pk].admission_student.choosen_department_id) for pk in missing],
        ignore_conflicts=True, batch_size=500)
    closed, _ = PresenceDay.objects.select_for_update().get_or_create(institute=school, day=day)
    closed.departments = sorted({*closed.departments, *(d.pk for d in departments)})
    closed.absents, closed.closed_by = closed.absents + len(missing), user
    closed.save()
    if rules.notify_parents:
        prepare_messages(school, [(pk, day, 'absent', None) for pk in missing], user)
    return len(missing), len(doubtful)


@transaction.atomic
def reopen_day(space, day):
    """Retirer les seules absences créées par la clôture et jamais reprises par une personne."""
    from .models import SMSMessage
    rows = own_marks(space.school).filter(day=day, status='absent', note=ABSENT)
    SMSMessage.objects.filter(
        institute=space.school, student__in=rows.values('student'), category='absence', status='pending',
        queued_at=None, body__contains=f'aucun passage enregistre le {day:%d/%m/%Y}',
    ).update(status='cancelled', modified=timezone.now())
    count = rows.delete()[0]
    PresenceDay.objects.filter(institute=space.school, day=day).delete()
    return count


# --- Passages du jour et bilan du mois ---------------------------------------------------------------------

def _department(space, group, params):
    return selected(space.populated_departments(), params['classe']) if group == 'eleves' and params.get('classe') else None


def _back(day, department=None):
    query = {'jour': day.isoformat(), **({'classe': department.pk} if department else {})}
    return redirect(reverse('school_modules:passages_jour') + '?' + urlencode(query))


@login_required
@never_cache
def day_page(request):
    space, params = workspace(request), request.GET
    if not space.school:
        raise PermissionDenied
    group = group_of(space, params.get('groupe'))
    if request.method == 'POST':
        if not may_close(space):
            raise PermissionDenied
        day = read_day(request.POST.get('jour'))
        action = request.POST.get('action')
        if action == 'cloturer':
            chosen = [selected(space.populated_departments(), key) for key in request.POST.getlist('classes')]
            try:
                count, doubtful = close_day(space, day, chosen, request.user)
            except ValidationError as error:
                messages.error(request, error.messages[0])
            else:
                messages.success(request, f'Journée clôturée : {count} absence(s) enregistrée(s).')
                if doubtful:
                    messages.warning(request, f'{doubtful} élève(s) au passage refusé : ni présent(s) ni absent(s). '
                                              'Vérifiez puis faites leur appel.')
        elif action == 'rouvrir':
            messages.success(request, f'Journée rouverte : {reopen_day(space, day)} absence(s) retirée(s).')
        else:
            raise PermissionDenied
        return _back(day)
    day, department = read_day(params.get('jour')), _department(space, group, params)
    everyone = day_rows(space, group, day, department)
    state = params.get('etat') if params.get('etat') in STATES else ''
    rows = day_rows(space, group, day, department, state) if state else everyone
    if 'export' in params:
        if not space.can_export:
            raise PermissionDenied
        return export_tabular_response(
            f'passages_{group}_{day.isoformat()}',
            ['Nom', 'Classe' if group == 'eleves' else 'Fonction', 'Arrivée', 'Départ', 'Retard (minutes)',
             'Encore présent', 'Passages'],
            [[r['name'], r['detail'], f"{r['arrival']:%H:%M}" if r['arrival'] else '',
              f"{r['departure']:%H:%M}" if r['departure'] else '', r['late'] or '', 'Oui' if r['inside'] else '',
              r['count']] for r in rows], title=f'{GROUPS[group]} {day:%d-%m-%Y}')
    rules = settings_for(space.school)
    hours = Hours(space.school, rules)
    context = {
        'space': space, 'title': 'Passages du jour', 'groups': [(k, v) for k, v in GROUPS.items() if may_see(space, k)],
        'group': group, 'day': day, 'today': today(), 'states': STATES, 'state': state, 'counts': counts(everyone),
        'items': Paginator(rows, 50).get_page(params.get('page')), 'department': department, 'rules': rules,
        'departments': space.populated_departments() if group == 'eleves' else (),
        'start': hours.known if group == 'eleves' else rules.staff_start,
        'refused': refusals(space, group, day)[:50], 'closure': hours.closure(day) if group == 'eleves' else '',
        'params': urlencode({key: params[key] for key in ('groupe', 'jour', 'classe', 'etat') if params.get(key)}),
    }
    if group == 'eleves' and may_close(space):
        context['closed'] = PresenceDay.objects.filter(institute=space.school, day=day).select_related('closed_by').first()
        if rules.mark_students:
            active = set(Passage.objects.filter(
                in_days(day), institute=space.school, refused='').exclude(student=None).order_by(
                ).values_list('student__admission_student__choosen_department', flat=True).distinct())
            context['may_close'] = True
            # Seulement les classes qui ont cours ce jour-là et dont l'heure d'arrivée est passée.
            now = local(timezone.now())
            starts = [(row, hours.start(row.pk, day)) for row in space.populated_departments()]
            context['closing'] = [(row, row.pk in active) for row, start in starts
                                  if start and (day < now.date() or now.time() > start)]
            context['muted'] = pointeuses.silent(ClockDevice.objects.filter(institute=space.school, enabled=True))
    return render(request, 'school_modules/pointage/jour.html', context)


@login_required
@never_cache
def month_page(request):
    space, params = workspace(request), request.GET
    if not space.school:
        raise PermissionDenied
    group, month = group_of(space, params.get('groupe')), read_month(params.get('mois'))
    departments = list(space.populated_departments()) if group == 'eleves' else []
    department = _department(space, group, params) or (departments[0] if departments else None)
    rows = month_rows(space, group, month, department) if group != 'eleves' or department else []
    if 'export' in params:
        if not space.can_export:
            raise PermissionDenied
        last = ('Absences à l’appel', 'absences') if group == 'eleves' else ('Temps entre arrivée et départ', 'time')
        columns = [('Nom', 'name'), ('Classe' if group == 'eleves' else 'Fonction', 'detail'), ('Jours pointés', 'days'),
                   ('Retards', 'late'), ('Minutes de retard', 'late_time'), ('Arrivée moyenne', 'arrival'),
                   ('Jours sans départ', 'open'), last]
        return export_tabular_response(f'pointage_{group}_{month:%Y-%m}', [label for label, _ in columns],
                                       [[row[key] for _, key in columns] for row in rows], title=f'{GROUPS[group]} {month:%m-%Y}')
    rules = settings_for(space.school)
    return render(request, 'school_modules/pointage/mois.html', {
        'space': space, 'title': 'Bilan du mois', 'groups': [(k, v) for k, v in GROUPS.items() if may_see(space, k)],
        'group': group, 'month': month, 'today': today(), 'departments': departments, 'department': department,
        'items': Paginator(rows, 50).get_page(params.get('page')),
        'start': Hours(space.school, rules).known if group == 'eleves' else rules.staff_start,
        'params': urlencode({key: params[key] for key in ('groupe', 'mois', 'classe') if params.get(key)}),
    })
