"""
Formulaires pour le module de gestion des frais scolaires ECOLE PRO AFRICA.
"""
from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .models import (
    FeeSchedule, FeeInvoice, FeeInstallment, PaymentAllocation,
    CashRegisterSession, CashMovement, CashCount,
    SMSTransactionNotification, AutoSMSReminderPolicy,
    FeeTransactionStatus, PaymentRefund
)


class FeeScheduleForm(forms.ModelForm):
    """Formulaire pour créer/modifier un calendrier tarifaire."""

    class Meta:
        model = FeeSchedule
        fields = [
            'academic_session', 'level', 'batch', 'assignment_status',
            'registration_fee', 'tuition_fee', 'canteen_fee',
            'transport_fee', 'uniform_fee', 'other_fees',
            'status', 'valid_from', 'valid_to', 'effective_reason'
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
            'valid_from': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'valid_to': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'effective_reason': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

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
            'student', 'enrollment', 'invoice_type',
            'issue_date', 'due_date', 'total_amount',
            'status', 'fee_schedule', 'notes'
        ]
        widgets = {
            'student': forms.Select(attrs={'class': 'form-control'}),
            'enrollment': forms.Select(attrs={'class': 'form-control'}),
            'invoice_type': forms.Select(attrs={'class': 'form-control'}),
            'issue_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'due_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'total_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'status': forms.Select(attrs={'class': 'form-control'}),
            'fee_schedule': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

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
        fields = [
            'installment_number', 'due_date', 'amount',
            'status', 'payment_reference'
        ]
        widgets = {
            'installment_number': forms.NumberInput(attrs={'class': 'form-control'}),
            'due_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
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
                raise ValidationError('La date d\'échéance ne peut pas être antérieure à aujour\'hui, sauf si l\'échéance est annulée.')

        return due_date


class PaymentAllocationForm(forms.ModelForm):
    """Formulaire pour enregistrer un paiement."""

    class Meta:
        model = PaymentAllocation
        fields = [
            'student', 'payment_method', 'amount',
            'transaction_reference', 'receipt_number',
            'payment_date', 'allocations_json', 'notes'
        ]
        widgets = {
            'student': forms.Select(attrs={'class': 'form-control'}),
            'payment_method': forms.Select(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'transaction_reference': forms.TextInput(attrs={'class': 'form-control'}),
            'receipt_number': forms.TextInput(attrs={'class': 'form-control'}),
            'payment_date': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'allocations_json': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Ex: [{"invoice_id": 1, "amount": 50000}]'}),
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
        choices=PaymentAllocation.PAYMENT_METHOD_CHOICES,
        widget=forms.Select(attrs={'class': 'form-control'})
    )
    transaction_reference = forms.CharField(max_length=50, widget=forms.TextInput(attrs={'class': 'form-control'}))
    allocations = forms.JSONField(
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 6, 'placeholder': '[{"student_id": 1, "invoice_id": 1, "amount": 50000, "installment_id": 1}]'}),
        help_text="Liste des allocations: [{'student_id': X, 'invoice_id': Y, 'amount': Z}]"
    )
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 2}))


class CashRegisterSessionForm(forms.ModelForm):
    """Formulaire pour créer ou clôturer une session de caisse."""

    class Meta:
        model = CashRegisterSession
        fields = [
            'session_date', 'starting_balance', 'notes'
        ]
        widgets = {
            'session_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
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
        fields = [
            'movement_type', 'amount', 'description',
            'related_payment', 'related_expense'
        ]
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
        return amount


class CashCountForm(forms.ModelForm):
    """Formulaire pour compter la caisse."""

    class Meta:
        model = CashCount
        fields = [
            'count_type', 'expected_amount', 'actual_amount', 'notes'
        ]
        widgets = {
            'count_type': forms.Select(attrs={'class': 'form-control'}),
            'expected_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'actual_amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class BulkSMSForm(forms.Form):
    """Formulaire pour envoi de SMS groupé."""
    message = forms.CharField(
        widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Message personnalisé avec {student_name} etc...'}),
        help_text="Utilisez {student_name} pour personnaliser le message"
    )
    recipients = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=forms.CheckboxSelectMultiple
    )
    scheduled_at = forms.DateTimeField(
        required=False,
        widget=forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
        help_text="Laisser vide pour envoi immédiat"
    )
    payment_status_filter = forms.ChoiceField(
        required=False,
        choices=[
            ('', 'Tous les élèves'),
            ('unsettled', 'Non réglé'),
            ('overdue', 'En retard'),
            ('pending', 'En attente'),
        ],
        widget=forms.Select(attrs={'class': 'form-control'})
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # recipients sera initialisé dans la vue


class RefundForm(forms.ModelForm):
    """Formulaire pour rembourser un paiement."""

    class Meta:
        model = PaymentRefund
        fields = [
            'reason', 'amount', 'reference', 'notes'
        ]
        widgets = {
            'reason': forms.Select(attrs={'class': 'form-control'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Référence du remboursement (optionnel)'}),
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
        fields = [
            'notification_type', 'recipient_phone', 'recipient_name',
            'body', 'scheduled_at'
        ]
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
        fields = [
            'policy_name', 'reminder_days', 'message_template',
            'is_active', 'max_reminders'
        ]
        widgets = {
            'policy_name': forms.Select(attrs={'class': 'form-control'}),
            'reminder_days': forms.NumberInput(attrs={'class': 'form-control'}),
            'message_template': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'max_reminders': forms.NumberInput(attrs={'class': 'form-control'}),
        }