"""
Formulaires pour le module de gestion des frais scolaires ECOLE PRO AFRICA.
"""

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import (
    FeeSchedule,
    FeeInvoice,
    FeeInstallment,
    PaymentAllocation,
    TimetableSlot,
    CashRegisterSession,
    CashMovement,
    CashCount,
    SMSTransactionNotification,
    AutoSMSReminderPolicy,
    PaymentRefund,
)


from .fee_rules import (
    EXAM_KINDS,
    FEE_FIELDS, billing_students, fee_levels, breakdown, level_code, matches, previously_billed, restriction, student_terms,
)


class FeeScheduleForm(forms.ModelForm):
    """Formulaire pour créer/modifier un calendrier tarifaire."""

    class Meta:
        model = FeeSchedule
        labels = {
            'academic_session': 'Année scolaire',
            'level': 'Niveau',
            'batch': 'Classe',
            'assignment_status': 'Affectation',
            'registration_fee': 'Inscription',
            'tuition_fee': 'Scolarité annuelle',
            'canteen_fee': 'Cantine',
            'transport_fee': 'Transport',
            'uniform_fee': 'Tenue',
            'other_fees': 'Autres frais',
            'status': 'Statut',
            'valid_from': 'Valide du',
            'valid_to': 'Au',
            'effective_reason': 'Motif',
        }
        fields = [
            'academic_session',
            'level',
            'batch',
            'assignment_status',
            'registration_fee',
            'annex_fee', 'bepc_fee', 'bac_fee', 'tuition_fee',
            'canteen_fee',
            'transport_fee',
            'uniform_fee',
            'other_fees',
            'status',
            'valid_from',
            'valid_to',
            'effective_reason',
        ]
        widgets = {
            'academic_session': forms.Select(attrs={'class': 'form-control'}),
            'level': forms.Select(attrs={'class': 'form-control'}),
            'batch': forms.Select(attrs={'class': 'form-control'}),
            'assignment_status': forms.Select(attrs={'class': 'form-control'}),
            'registration_fee': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'tuition_fee': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'canteen_fee': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'transport_fee': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'uniform_fee': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'other_fees': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'valid_from': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'valid_to': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'effective_reason': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, institute=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch'].queryset = self.fields['batch'].queryset.filter(department__institute=institute)
        self.institute = self.instance.institute = institute
        self.fields['batch'].queryset = self.fields['batch'].queryset.select_related('department', 'year')
        self.fields['batch'].empty_label = 'Toutes les classes du niveau'
        self.fields['batch'].label_from_instance = (
            lambda b: f'{b.department.name} · groupe {b.number} · {b.year}'
        )
        self.fields['academic_session'].queryset = self.fields['academic_session'].queryset.order_by('-year')
        self.fields['level'].choices = [('', 'Choisir un niveau'), *fee_levels(institute)]
        self.fields['valid_from'].initial = timezone.localdate
        for field in FEE_FIELDS.values():
            self.fields[field].required = False
            self.fields[field].widget.attrs.update({'class': 'form-control', 'step': 1, 'min': 0})
        for key in ('valid_from', 'valid_to'):
            self.fields[key].widget.format = '%Y-%m-%d'

    def clean(self):
        data = super().clean()
        for kind, field in FEE_FIELDS.items():
            amount = data[field] = data.get(field) or 0
            error = restriction(kind, data.get('level'), data.get('assignment_status'))
            if amount < 0 or amount % 1:
                self.add_error(field, 'Indiquez un montant entier et positif ou nul.')
            elif amount and error:
                self.add_error(field, error)
        batch = data.get('batch')
        if batch and batch.year != data.get('academic_session'):
            self.add_error('batch', 'Cette classe appartient à une autre année.')
        if batch and data.get('level') and level_code(batch.department.name) != data['level']:
            self.add_error('batch', 'Cette classe ne correspond pas au niveau sélectionné.')
        if self.instance.pk and self.instance.invoices.exists():
            if any(data.get(key) != getattr(self.instance, key) for key in self.fields
                   if key not in {'status', 'valid_to', 'effective_reason'} and key in data):
                raise ValidationError("Ce tarif a déjà servi à facturer. Créez une nouvelle grille pour modifier ses montants.")
        if not self.errors and data['status'] == 'active':
            from django.db.models import Q
            previous = FeeSchedule.objects.filter(
                institute=self.institute, academic_session=data['academic_session'], status='active',
                level=data['level'], assignment_status=data['assignment_status'], batch=batch,
            ).exclude(pk=self.instance.pk).filter(Q(valid_to=None) | Q(valid_to__gte=data['valid_from']))
            if data.get('valid_to'):
                previous = previous.filter(valid_from__lte=data['valid_to'])
            if previous.exists():
                raise ValidationError("Un tarif actif couvre déjà cette période pour ce niveau et cette affectation.")
        return data

    def clean_valid_to(self):
        """Valide que la date de fin est postérieure à la date de début."""
        valid_from = self.cleaned_data.get('valid_from')
        valid_to = self.cleaned_data.get('valid_to')

        if valid_to and valid_from and valid_to < valid_from:
            raise ValidationError('La date de fin doit être postérieure à la date de début.')

        return valid_to


class FeeInvoiceForm(forms.ModelForm):
    """Formulaire pour créer/modifier une facture."""

    class Meta:
        model = FeeInvoice
        fields = [
            'student',
            'enrollment',
            'invoice_type',
            'issue_date',
            'due_date',
            'total_amount',
            'status',
            'fee_schedule',
            'notes',
        ]
        widgets = {
            'student': forms.Select(attrs={'class': 'form-control'}),
            'enrollment': forms.Select(attrs={'class': 'form-control'}),
            'invoice_type': forms.Select(attrs={'class': 'form-control'}),
            'issue_date': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'due_date': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'total_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'fee_schedule': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, space, **kwargs):
        super().__init__(*args, **kwargs)
        self.space = space
        self.fields['student'].queryset = billing_students(space.students)
        self.fields['student'].label_from_instance = (
            lambda st: st.admission_student.name + ' · ' + (st.registration_number or str(st.pk))
        )
        self.fields['enrollment'].queryset = self.fields['enrollment'].queryset.filter(institute=space.school)
        self.fields['fee_schedule'].queryset = FeeSchedule.objects.filter(
            institute=space.school, status='active'
        )
        self.fields['invoice_type'].choices = [('', 'Choisir un poste'), *FeeInvoice.INVOICE_TYPE_CHOICES[:-1]]
        self.fields['total_amount'].widget.attrs.update({'step': 1, 'min': 1})
        # Une facture saisie est émise : un brouillon ne pourrait pas être encaissé.
        self.fields['status'].choices = FeeInvoice.INVOICE_STATUS_CHOICES[1:2]
        for key in ('issue_date', 'due_date'):
            self.fields[key].widget.format = '%Y-%m-%d'
        for key, label in zip(
            self.Meta.fields,
            (
                'Élève',
                'Inscription',
                'Type de frais',
                'Émission',
                'Échéance',
                'Montant (FCFA)',
                'Statut',
                'Tarif',
                'Observations',
            ),
        ):
            self.fields[key].label = label

    def clean(self):
        data = super().clean()
        student, enrollment, schedule = (data.get(k) for k in ('student', 'enrollment', 'fee_schedule'))
        kind = data.get('invoice_type')
        if student and enrollment and (enrollment.student_id != student.pk or enrollment.academic_session_id != student.ac_session_id):
            self.add_error('enrollment', "Cette inscription ne correspond pas à l’élève ou à son année.")
        if student and kind:
            error = restriction(kind, *student_terms(student))
            if error:
                self.add_error('invoice_type', error)
            elif schedule:
                issued = data.get('issue_date')
                if not matches(schedule, student) or (issued and (issued < schedule.valid_from or (schedule.valid_to and issued > schedule.valid_to))):
                    self.add_error('fee_schedule', "Vérifiez le niveau, l’affectation, la classe, l’année et la période du tarif.")
                elif breakdown(schedule, student).get(kind) != data.get('total_amount'):
                    self.add_error('fee_schedule', "Ce montant ou ce poste ne correspond pas au tarif applicable.")
            if kind in ('registration', 'annex', 'tuition', *EXAM_KINDS) and previously_billed(
                self.space.invoices, student.ac_session_id
            ).filter(student=student, invoice_type__in=[kind, 'total']).exists():
                self.add_error('invoice_type', "Ce poste est déjà facturé pour cette année.")
        amount = data.get('total_amount')
        if amount is not None and (amount < 1 or amount % 1):
            self.add_error('total_amount', "Indiquez un montant entier et positif en FCFA.")
        return data

    def clean_due_date(self):
        """Valide que la date d'échéance est postérieure à la date d'émission."""
        issue_date = self.cleaned_data.get('issue_date')
        due_date = self.cleaned_data.get('due_date')

        if due_date and issue_date and due_date < issue_date:
            raise ValidationError('La date d\'échéance doit être postérieure à la date d\'émission.')

        return due_date


class FeeInstallmentForm(forms.ModelForm):
    """Formulaire pour créer/modifier une échéance."""

    class Meta:
        model = FeeInstallment
        fields = ['installment_number', 'due_date', 'amount', 'status', 'payment_reference']
        widgets = {
            'installment_number': forms.NumberInput(attrs={'class': 'form-control'}),
            'due_date': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'payment_reference': forms.TextInput(attrs={'class': 'form-control'}),
        }

    def clean_due_date(self):
        """Valide la date d'échéance."""
        due_date = self.cleaned_data.get('due_date')

        if due_date and due_date < timezone.now().date():
            # Permettre les dates passées pour les échéances annulées
            if self.initial.get('status') != 'cancelled':
                raise ValidationError(
                    'La date d\'échéance ne peut pas être antérieure à aujour\'hui, sauf si l\'échéance est annulée.'
                )

        return due_date


class PaymentAllocationForm(forms.ModelForm):
    """Formulaire pour enregistrer un paiement."""

    class Meta:
        model = PaymentAllocation
        fields = [
            'student',
            'payment_method',
            'amount',
            'transaction_reference',
            'receipt_number',
            'payment_date',
            'allocations_json',
            'notes',
        ]
        widgets = {
            'student': forms.Select(attrs={'class': 'form-control'}),
            'payment_method': forms.Select(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'transaction_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'receipt_number': forms.TextInput(attrs={'class': 'form-control'}),
            'payment_date': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'allocations_json': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 4,
                    'placeholder': 'Ex: [{"invoice_id": 1, "amount": 50000}]',
                }
            ),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def clean_receipt_number(self):
        """Vérifie que le numéro de reçu est unique."""
        receipt_number = self.cleaned_data.get('receipt_number')
        if receipt_number:
            if PaymentAllocation.objects.filter(receipt_number=receipt_number).exists():
                raise ValidationError('Ce numéro de reçu existe déjà.')
        return receipt_number


class BulkPaymentForm(forms.Form):
    """Formulaire pour paiement groupé."""

    payment_method = forms.ChoiceField(
        choices=PaymentAllocation.PAYMENT_METHOD_CHOICES, widget=forms.Select(attrs={'class': 'form-control'})
    )
    transaction_reference = forms.CharField(
        max_length=50, widget=forms.TextInput(attrs={'class': 'form-control'})
    )
    allocations = forms.JSONField(
        widget=forms.Textarea(
            attrs={
                'class': 'form-control',
                'rows': 6,
                'placeholder': '[{"student_id": 1, "invoice_id": 1, "amount": 50000, "installment_id": 1}]',
            }
        ),
        help_text="Liste des allocations: [{'student_id': X, 'invoice_id': Y, 'amount': Z}]",
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2}))


class CashRegisterSessionForm(forms.ModelForm):
    """Formulaire pour créer ou clôturer une session de caisse."""

    class Meta:
        model = CashRegisterSession
        labels = {'starting_balance': 'Solde initial (FCFA)', 'notes': 'Observations'}
        fields = ['session_date', 'starting_balance', 'notes']
        widgets = {
            'session_date': forms.DateInput(format='%Y-%m-%d', attrs={'class': 'form-control', 'type': 'date'}),
            'starting_balance': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def clean_starting_balance(self):
        """Valide le solde de départ."""
        starting_balance = self.cleaned_data.get('starting_balance')
        if starting_balance is not None and starting_balance < 0:
            raise ValidationError('Le solde de départ ne peut pas être négatif.')
        return starting_balance


class CashMovementForm(forms.ModelForm):
    """Formulaire pour enregistrer un mouvement de caisse."""

    class Meta:
        model = CashMovement
        labels = {
            'movement_type': 'Mouvement',
            'amount': 'Montant (FCFA)',
            'description': 'Libellé',
            'related_payment': 'Versement associé',
            'related_expense': 'Dépense associée',
        }
        fields = ['movement_type', 'amount', 'description', 'related_payment', 'related_expense']
        widgets = {
            'movement_type': forms.Select(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'description': forms.TextInput(attrs={'class': 'form-control'}),
            'related_payment': forms.Select(attrs={'class': 'form-control'}),
            'related_expense': forms.Select(attrs={'class': 'form-control'}),
        }

    def clean_amount(self):
        """Valide le montant."""
        amount = self.cleaned_data.get('amount')
        if amount <= 0:
            raise ValidationError('Le montant doit être strictement positif.')
        if amount % 1:
            raise ValidationError('Indiquez un montant entier en FCFA.')
        return amount

    def clean(self):
        data = super().clean()
        kind, payment, expense = (data.get(k) for k in ('movement_type', 'related_payment', 'related_expense'))
        if payment and expense:
            self.add_error('related_expense', 'Associez un versement ou une dépense, pas les deux.')
        if payment and kind == 'inflow' and payment.transaction_status != 'completed':
            self.add_error('related_payment', 'Ce versement est remboursé. Il ne peut plus entrer en caisse.')
        if payment and kind == 'outflow' and payment.transaction_status != 'refunded':
            self.add_error('related_payment', 'Ce versement est valide. Remboursez-le avant de sortir l’argent.')
        if expense and kind == 'inflow' and not CashMovement.objects.filter(
                related_expense=expense, movement_type='outflow').exists():
            self.add_error('related_expense', 'Cette dépense n’est pas sortie de la caisse. Elle ne peut pas y revenir.')
        return data


class CashCountForm(forms.ModelForm):
    """Formulaire pour compter la caisse."""

    class Meta:
        model = CashCount
        fields = ['count_type', 'expected_amount', 'actual_amount', 'notes']
        widgets = {
            'count_type': forms.Select(attrs={'class': 'form-control'}),
            'expected_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'actual_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class BulkSMSForm(forms.Form):
    """Formulaire pour envoi de SMS groupé."""

    message = forms.CharField(
        widget=forms.Textarea(
            attrs={
                'class': 'form-control',
                'rows': 4,
                'placeholder': 'Message personnalisé avec {student_name} etc...',
            }
        ),
        help_text="Utilisez {student_name} pour personnaliser le message",
    )
    recipients = forms.ModelMultipleChoiceField(queryset=None, widget=forms.CheckboxSelectMultiple)
    scheduled_at = forms.DateTimeField(
        required=False,
        widget=forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
        help_text="Laisser vide pour envoi immédiat",
    )
    payment_status_filter = forms.ChoiceField(
        required=False,
        choices=[
            ('', 'Tous les élèves'),
            ('unsettled', 'Non réglé'),
            ('overdue', 'En retard'),
            ('pending', 'En attente'),
        ],
        widget=forms.Select(attrs={'class': 'form-control'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # recipients sera initialisé dans la vue


class RefundForm(forms.ModelForm):
    """Formulaire pour rembourser un paiement."""

    class Meta:
        model = PaymentRefund
        labels = {
            'reason': 'Motif',
            'amount': 'Montant (FCFA)',
            'reference': 'Référence',
            'notes': 'Observations',
        }
        fields = ['reason', 'amount', 'reference', 'notes']
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'reference': forms.TextInput(
                attrs={'class': 'form-control', 'placeholder': 'Référence du remboursement (optionnel)'}
            ),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def clean_amount(self):
        """Valide le montant du remboursement."""
        amount = self.cleaned_data.get('amount')
        # Vérification sera faite dans la vue pour connaître le paiement
        if amount <= 0:
            raise ValidationError('Le montant du remboursement doit être positif.')
        return amount


class SMSNotificationForm(forms.ModelForm):
    """Formulaire pour créer une notification SMS."""

    class Meta:
        model = SMSTransactionNotification
        fields = ['notification_type', 'recipient_phone', 'recipient_name', 'body', 'scheduled_at']
        widgets = {
            'notification_type': forms.Select(attrs={'class': 'form-control'}),
            'recipient_phone': forms.TextInput(attrs={'class': 'form-control'}),
            'recipient_name': forms.TextInput(attrs={'class': 'form-control'}),
            'body': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'scheduled_at': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
        }


class AutoSMSReminderPolicyForm(forms.ModelForm):
    """Formulaire pour configurer une politique de relance automatique."""

    class Meta:
        model = AutoSMSReminderPolicy
        fields = ['policy_name', 'reminder_days', 'message_template', 'is_active', 'max_reminders']
        widgets = {
            'policy_name': forms.Select(attrs={'class': 'form-control'}),
            'reminder_days': forms.NumberInput(attrs={'class': 'form-control'}),
            'message_template': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'max_reminders': forms.NumberInput(attrs={'class': 'form-control'}),
        }


class ReceiptForm(forms.Form):
    method = forms.ChoiceField(label="Mode de paiement", choices=PaymentAllocation.PAYMENT_METHOD_CHOICES)
    reference = forms.CharField(
        label="Référence du versement",
        max_length=50,
        help_text="Référence unique de la transaction ou du bordereau.",
    )
    notes = forms.CharField(label="Observations", required=False, widget=forms.Textarea(attrs={'rows': 2}))


class InvoiceLine(forms.Form):
    invoice = forms.ModelChoiceField(label="Facture à régler", queryset=FeeInvoice.objects.none())
    amount = forms.DecimalField(label="Montant (FCFA)", min_value=1, decimal_places=0, max_digits=10)

    def __init__(self, *args, invoices, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['invoice'].queryset = invoices


class ClosingForm(forms.Form):
    ending_balance = forms.DecimalField(
        label="Solde compté (FCFA)", min_value=0, decimal_places=2, max_digits=12
    )
    notes = forms.CharField(
        label="Motif de l’écart éventuel", required=False, widget=forms.Textarea(attrs={'rows': 2})
    )


class TimetableForm(forms.ModelForm):
    class Meta:
        model = TimetableSlot
        fields = ['day_of_week', 'start_time', 'end_time', 'department', 'teacher', 'subject', 'room']

    def __init__(self, *args, space, **kwargs):
        super().__init__(*args, **kwargs)
        from .planning import school_subjects

        self.space = space
        self.fields['department'].queryset = space.populated_departments()
        self.fields['teacher'].queryset = space.teachers
        self.fields['teacher'].required = True
        self.fields['subject'].queryset = school_subjects(space.school)

    def clean(self):
        from .models import TeacherUnavailability
        from .planning import conflicts, for_class, planning_assignments

        data = super().clean()
        if self.errors:
            return data
        if data['end_time'] <= data['start_time']:
            raise ValidationError("La fin du cours doit suivre l’heure de début.")
        teacher = data['teacher']
        subject = data['subject']
        assignments = planning_assignments(self.space).filter(teacher=teacher)
        # Les anciens dossiers utilisent uniquement le titulaire indiqué sur la matière.
        legacy = subject.instructor_id == teacher.pk and not teacher.class_assignments.exists()
        if not legacy and not for_class(assignments, data['department']).filter(subject=subject).exists():
            raise ValidationError("Affectez d’abord ce professeur à cette classe et à cette matière.")
        if TeacherUnavailability.objects.filter(
            teacher=teacher, day_of_week=data['day_of_week'],
            start_time__lt=data['end_time'], end_time__gt=data['start_time'],
        ).exists():
            raise ValidationError("Le professeur est indisponible sur cette plage.")
        slots = self.Meta.model.objects.filter(
            department__institute=self.space.school, day_of_week=data['day_of_week'],
            start_time__lt=data['end_time'], end_time__gt=data['start_time'],
        ).exclude(pk=self.instance.pk)
        error = conflicts(slots, data['department'].pk, teacher.pk, data['room'],
                          data['start_time'], data['end_time'])
        if error:
            raise ValidationError(error)
        return data
