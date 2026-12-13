from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from django_school_management.financial_documents.payroll_rules import compute_all_retentions
from .models import UserSchoolMembership
from .personnel_import import parse_journal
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
        labels = {'time_column': 'Colonne horodatage ou date', 'delimiter': 'Séparateur CSV / TXT'}

    def clean(self):
        data = super().clean()
        if data.get('badge_column', '').casefold() == data.get('time_column', '').casefold():
            raise forms.ValidationError('Choisissez deux colonnes distinctes.')
        return data


class BadgeForm(EmployeeForm):
    class Meta:
        model = ClockBadge
        fields = ['user', 'badge']


class ImportForm(forms.Form):
    file = forms.FileField(
        label='Journal CSV, TXT, TSV ou Excel (2 Mo maximum)',
        widget=forms.FileInput(attrs={'accept': '.csv,.txt,.tsv,.xlsx,.xls'}),
    )
    date_format = forms.ChoiceField(
        label='Dates de ce fichier', required=False,
        choices=[('', 'Format configuré'), ('%d/%m/%Y', 'JJ/MM/AAAA'), ('%Y-%m-%d', 'AAAA-MM-JJ'),
                 ('%d-%m-%Y', 'JJ-MM-AAAA'), ('%Y/%m/%d', 'AAAA/MM/JJ'), ('%m/%d/%Y', 'MM/JJ/AAAA')],
    )
    hour_column = forms.CharField(
        label='Colonne heure séparée (facultatif)', required=False, max_length=50,
        widget=forms.TextInput(attrs={'placeholder': 'Ex. Heure de passage'}),
    )

    def read_logs(self, config, users):
        if not config or not config.enabled:
            raise forms.ValidationError('Configurez et activez la pointeuse.')
        badges = dict(ClockBadge.objects.filter(
            institute=config.institute, user__in=users
        ).values_list('badge', 'user_id'))
        return parse_journal(
            self.cleaned_data['file'], config, badges,
            self.cleaned_data['date_format'], self.cleaned_data['hour_column'],
        )
