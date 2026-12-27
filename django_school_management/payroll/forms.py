import json

from django import forms
from django.core.exceptions import ValidationError

from .models import (
    AccountMapping, MonthlyVariable, PayrollBudget, PayrollRight, PayrollSettings, RegulatoryScale, Rubric, SalaryGrid,
    SalaryProfile, StaffContract, StaffDeduction, StaffDocument, StaffFile, StaffRubric,
)

DOCUMENT_TYPES = {b'%PDF-': 'application/pdf', b'\x89PNG\r\n\x1a\n': 'image/png', b'\xff\xd8\xff': 'image/jpeg'}


class SchoolForm(forms.ModelForm):
    """Formulaire limité aux données de l’école courante."""

    def __init__(self, *args, school, staff=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.institute = self.school = school
        if staff:
            self.instance.staff = staff
        for name, field in self.fields.items():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})
            if isinstance(field, forms.ModelChoiceField):
                model = field.queryset.model
                if hasattr(model, 'institute'):
                    field.queryset = model.objects.filter(institute=school)
                if model is StaffFile:
                    field.queryset = field.queryset.exclude(status='left')

    def validate_unique(self):
        try:
            self.instance.validate_unique()
            self.instance.validate_constraints()
        except ValidationError as error:
            self._update_errors(error)


class StaffForm(SchoolForm):
    id_number = forms.CharField(label='Numéro de pièce', max_length=60, required=False)

    class Meta:
        model = StaffFile
        exclude = ('institute', 'user', 'teacher', 'id_number_secret')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['id_number'].help_text = 'Déjà enregistré. Laissez vide pour le conserver.' if self.instance.id_number_secret else ''

    def clean(self):
        data = super().clean()
        if (data.get('tax_parts') or 1) > 1 and data.get('tax_parts_justified') and not (
                self.instance.pk and self.instance.documents.filter(kind='family').exists()):
            self.add_error('tax_parts_justified', 'Ajoutez d’abord un justificatif de charges de famille aux documents.')
        return data

    def save(self, commit=True):
        if self.cleaned_data.get('id_number'):
            self.instance.id_number = self.cleaned_data['id_number']
        return super().save(commit)


class ContractForm(SchoolForm):
    class Meta:
        model = StaffContract
        fields = ('kind', 'start', 'end', 'weekly_hours', 'monthly_hours', 'renewal_note')


class DocumentForm(forms.Form):
    kind = forms.ChoiceField(label='Nature', choices=StaffDocument.KINDS)
    file = forms.FileField(label='Fichier PDF, PNG ou JPEG', widget=forms.FileInput(attrs={'accept': '.pdf,.png,.jpg,.jpeg'}))

    def clean_file(self):
        upload = self.cleaned_data['file']
        if upload.size > 3 * 1024 * 1024:
            raise ValidationError('Fichier limité à 3 Mo.')
        self.content = upload.read()
        self.content_type = next((t for magic, t in DOCUMENT_TYPES.items() if self.content.startswith(magic)), None)
        if not self.content_type:
            raise ValidationError('Format refusé. Envoyez un PDF, un PNG ou un JPEG.')
        return upload


class SalaryForm(SchoolForm):
    bank_account = forms.CharField(label='Numéro de compte bancaire', max_length=40, required=False)
    momo_number = forms.CharField(label='Numéro Mobile Money', max_length=20, required=False)

    class Meta:
        model = SalaryProfile
        fields = ('effective_from', 'mode', 'grid', 'base_salary', 'hourly_rate', 'daily_rate', 'course_rate', 'vacation_rate',
                  'replacement_rate', 'supervision_rate', 'contractual_hours', 'contractual_days', 'frequency', 'currency',
                  'payment_method', 'bank_name', 'momo_operator', 'account', 'reason')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ('bank_account', 'momo_number'):
            if getattr(self.instance, name + '_secret'):
                self.fields[name].help_text = 'Déjà enregistré. Laissez vide pour le conserver.'

    def clean(self):
        data = super().clean()
        for name in ('bank_account', 'momo_number'):
            if data.get(name):
                setattr(self.instance, name, data[name].strip())
        if data.get('payment_method') == 'virement' and not self.instance.bank_account_secret:
            self.add_error('bank_account', 'Indiquez le compte à créditer.')
        if data.get('payment_method') == 'mobile_money' and not (self.instance.momo_number_secret and data.get('momo_operator')):
            self.add_error('momo_number', 'Indiquez le numéro et l’opérateur.')
        return data


class StaffRubricForm(SchoolForm):
    class Meta:
        model = StaffRubric
        fields = ('rubric', 'amount', 'percent', 'quantity', 'start', 'end', 'reason')


class DeductionForm(SchoolForm):
    class Meta:
        model = StaffDeduction
        fields = ('kind', 'total', 'monthly', 'installments', 'start', 'end', 'reason', 'legal_basis', 'document')

    def __init__(self, *args, staff, **kwargs):
        super().__init__(*args, staff=staff, **kwargs)
        self.fields['document'].queryset = StaffDocument.objects.filter(staff=staff).defer('content')
        self.fields['document'].label_from_instance = lambda d: d.filename


class GridForm(SchoolForm):
    class Meta:
        model = SalaryGrid
        exclude = ('institute', 'created_by')


class RubricForm(SchoolForm):
    class Meta:
        model = Rubric
        exclude = ('institute',)

    def clean_code(self):
        return self.cleaned_data['code'].strip().upper()

    def clean_account_key(self):
        value = self.cleaned_data['account_key'].strip()
        if value and not (value.isdigit() and value[0] == '6'):
            raise ValidationError('Indiquez un compte de charge, par exemple 6612.')
        return value


class ScaleForm(SchoolForm):
    parameters = forms.JSONField(label='Paramètres', widget=forms.Textarea(attrs={'rows': 10, 'spellcheck': 'false'}),
                                 help_text='Taux exprimés de 0 à 1 et entre guillemets. Exemple : {"employee_rate": "0.063"}')

    class Meta:
        model = RegulatoryScale
        fields = ('code', 'label', 'kind', 'valid_from', 'valid_to', 'parameters', 'beneficiary', 'source', 'legal_reference',
                  'note')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and self.instance.parameters:
            self.initial['parameters'] = self.instance.parameters
            self.fields['parameters'].prepare_value = lambda v: v if isinstance(v, str) else json.dumps(
                v, ensure_ascii=False, indent=1)

    def clean_code(self):
        return self.cleaned_data['code'].strip().upper()


class VariableForm(SchoolForm):
    class Meta:
        model = MonthlyVariable
        fields = ('staff', 'kind', 'value', 'rate', 'note')

    def __init__(self, *args, period, kinds, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.period = period
        self.fields['kind'].choices = [c for c in MonthlyVariable.KINDS if c[0] in kinds]

    def validate_unique(self):
        pass  # Une nouvelle saisie remplace la valeur du mois et revient en attente de validation.


class SettingsForm(SchoolForm):
    class Meta:
        model = PayrollSettings
        fields = ('dual_control', 'proration', 'max_deduction_percent', 'require_cnps_number')


class AccountForm(SchoolForm):
    class Meta:
        model = AccountMapping
        fields = ('account',)

    def clean_account(self):
        value = self.cleaned_data['account'].strip()
        if not value.isdigit():
            raise ValidationError('Un compte ne contient que des chiffres.')
        return value


class BudgetForm(SchoolForm):
    month = forms.DateField(label='Mois', input_formats=['%Y-%m'], widget=forms.DateInput(attrs={'type': 'month'}))

    class Meta:
        model = PayrollBudget
        fields = ('month', 'amount')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['month'].widget = forms.DateInput(format='%Y-%m', attrs={'type': 'month'})

    def validate_unique(self):
        pass


class RightForm(SchoolForm):
    class Meta:
        model = PayrollRight
        fields = ('user', 'capability', 'granted')

    def __init__(self, *args, users, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['user'].queryset = users
        self.fields['user'].label = 'Compte'
        self.fields['user'].label_from_instance = lambda u: u.get_full_name() or u.username

    def validate_unique(self):
        pass
