import csv
import io
from datetime import datetime

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from django_school_management.financial_documents.payroll_rules import compute_all_retentions
from .models import UserSchoolMembership
from .personnel_models import ClockBadge, Payslip, StaffDay, ZKTimeConfig

NON_STAFF = ('student', 'parent', 'subscriber', '')


def employees(school):
    memberships = UserSchoolMembership.objects.filter(institute=school)
    home = get_user_model().objects.filter(institute=school).exclude(
        pk__in=memberships.values('user')
    ).exclude(requested_role__in=NON_STAFF)
    active = memberships.filter(is_active=True).exclude(role__in=NON_STAFF)
    return get_user_model().objects.filter(
        Q(pk__in=home.values('pk')) | Q(pk__in=active.values('user')),
        approval_status='a', is_active=True, is_superuser=False,
    ).order_by('last_name', 'first_name', 'username')


class EmployeeChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f'{obj.get_full_name()} ({obj.username})'


class EmployeeForm(forms.ModelForm):
    user = EmployeeChoice(queryset=None, label='Salarié')

    def __init__(self, users, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['user'].queryset = users


class PayrollForm(EmployeeForm):
    month = forms.DateField(label='Mois', input_formats=['%Y-%m'],
                            widget=forms.DateInput(format='%Y-%m', attrs={'type': 'month'}))

    class Meta:
        model = Payslip
        labels = {'deductions': 'Retenues supplémentaires'}
        fields = ['user', 'month', 'base', 'bonus', 'deductions', 'note']

    def clean(self):
        data = super().clean()
        if all(k in data for k in ('base', 'bonus', 'deductions')):
            statutory = compute_all_retentions(data['base'], data['bonus'])
            data['deductions'] += sum(statutory.values())
            net = data['base'] + data['bonus'] - data['deductions']
            if not 0 < net <= 9999999999:
                raise forms.ValidationError('Le net doit être compris entre 1 et 9 999 999 999 FCFA.')
        return data


class DayForm(EmployeeForm):
    class Meta:
        model = StaffDay
        fields = ['user', 'date', 'status', 'arrival_time', 'departure_time', 'note']
        widgets = {
            'date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
            'arrival_time': forms.TimeInput(attrs={'type': 'time'}),
            'departure_time': forms.TimeInput(attrs={'type': 'time'}),
        }
        labels = {'status': 'Statut', 'arrival_time': 'Arrivée', 'departure_time': 'Sortie'}

    def clean(self):
        data = super().clean()
        if data.get('date') and data['date'] > timezone.localdate():
            raise forms.ValidationError('La date ne peut être future.')
        start, end = data.get('arrival_time'), data.get('departure_time')
        if data.get('status') == 'present':
            if not start or (end and end <= start):
                raise forms.ValidationError('Indiquez une arrivée et, si connue, une sortie ultérieure.')
        elif start or end:
            raise forms.ValidationError('Aucun horaire pour une absence ou un congé.')
        return data


class ClockForm(forms.ModelForm):
    class Meta:
        model = ZKTimeConfig
        exclude = ['institute']

    def clean(self):
        data = super().clean()
        if data.get('badge_column') == data.get('time_column'):
            raise forms.ValidationError('Choisissez deux colonnes distinctes.')
        return data


class BadgeForm(EmployeeForm):
    class Meta:
        model = ClockBadge
        fields = ['user', 'badge']


class ImportForm(forms.Form):
    file = forms.FileField(label='Journal CSV ou TXT en UTF-8 (2 Mo maximum)')

    def read_logs(self, config, users):
        upload = self.cleaned_data['file']
        if not config or not config.enabled:
            raise forms.ValidationError('Configurez et activez la pointeuse.')
        if upload.size > 2 * 1024 * 1024:
            raise forms.ValidationError('Fichier trop volumineux.')
        badges = dict(ClockBadge.objects.filter(
            institute=config.institute, user__in=users
        ).values_list('badge', 'user_id'))
        delimiter = {'semi': ';', 'comma': ',', 'tab': '\t'}[config.delimiter]
        days = {}
        try:
            reader = csv.DictReader(io.StringIO(upload.read().decode('utf-8-sig')), delimiter=delimiter, strict=True)
            header = reader.fieldnames or []
            if len(header) != 2 or set(header) != {config.badge_column, config.time_column}:
                raise forms.ValidationError('Exportez uniquement les deux colonnes configurées, avec leurs en-têtes.')
            today = timezone.localdate()
            for row in reader:
                badge = (row.get(config.badge_column) or '').strip()
                stamp = (row.get(config.time_column) or '').strip()
                if reader.line_num > 10001:
                    raise forms.ValidationError('Limite de 10 000 lignes dépassée.')
                if None in row or badge not in badges:
                    raise forms.ValidationError(f'Ligne {reader.line_num} : matricule inconnu ou colonne supplémentaire.')
                fmt = config.date_format + (' %H:%M:%S' if stamp.count(':') == 2 else ' %H:%M')
                dt = datetime.strptime(stamp, fmt)
                if dt.date() > today:
                    raise forms.ValidationError(f'Ligne {reader.line_num} : date future.')
                days.setdefault((badges[badge], dt.date()), set()).add(dt.time())
        except (csv.Error, UnicodeError, ValueError) as error:
            raise forms.ValidationError('Vérifiez les dates, les heures et le codage UTF-8 du journal.') from error
        if not days:
            raise forms.ValidationError('Journal vide.')
        return days
