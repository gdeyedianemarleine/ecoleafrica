"""Paiement en ligne par CinetPay : Orange Money, MTN MoMo, Moov Money et Wave.

Documentation officielle : docs.cinetpay.com (initialisation, notification, HMAC, vérification d'une transaction).
Règle unique : aucune écriture sans réponse ACCEPTED de l'API de vérification, avec le montant et la devise attendus.
"""
import hashlib
import hmac
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.utils import timezone

from django_school_management.payroll import crypto
from .billing import PAYABLE, balances
from .encaissement import CLOSED, closed, collect, distribute
from .models import FeeInvoice, OnlinePayment, OnlinePaymentSettings

API = 'https://api-checkout.cinetpay.com/v2/payment'
CURRENCY = 'XOF'
STEP = 5  # montant multiple de 5, d'après la page « Initialisation d'un paiement »
# Ordre imposé par la page « HMAC » de CinetPay.
SIGNED = ('cpm_site_id', 'cpm_trans_id', 'cpm_trans_date', 'cpm_amount', 'cpm_currency', 'signature', 'payment_method',
          'cel_phone_num', 'cpm_phone_prefixe', 'cpm_language', 'cpm_version', 'cpm_payment_config', 'cpm_page_action',
          'cpm_custom', 'cpm_designation', 'cpm_error_message')


class ProviderError(Exception):
    """CinetPay injoignable ou réponse illisible : l'état du paiement reste inconnu."""


class Account:
    def __init__(self, record):
        self.site_id = record.site_id
        self.api_key = crypto.decrypt(record.api_key_secret)
        self.secret = crypto.decrypt(record.secret_key_secret)

    @property
    def complete(self):
        return bool(self.site_id and self.api_key and self.secret)


def account_for(school, active_only=True):
    """Compte marchand utilisable, sinon None : la fonction est alors absente, jamais simulée."""
    record = OnlinePaymentSettings.objects.filter(institute=school).first()
    if not record or (active_only and not record.active):
        return None
    try:
        account = Account(record)
    except crypto.DecryptionError:
        return None
    return account if account.complete else None


def _post(url, payload):
    try:
        response = requests.post(url, json=payload, timeout=(4, 12), allow_redirects=False)
        data = response.json()
    except (requests.RequestException, ValueError):
        raise ProviderError('CinetPay ne répond pas. Réessayez dans quelques minutes.') from None
    if not isinstance(data, dict) or 'code' not in data:
        raise ProviderError('Réponse de CinetPay illisible.')
    return data


def signature_valid(account, post, given):
    text = ''.join(post.get(name, '') for name in SIGNED)
    expected = hmac.new(account.secret.encode(), text.encode(), hashlib.sha256).hexdigest()
    return bool(given) and hmac.compare_digest(expected.encode(), given.strip().lower().encode())


def open_bills(school, student):
    bills = balances(FeeInvoice.objects.filter(
        institute=school, student=student, status__in=PAYABLE).order_by('due_date', 'pk'))
    if any(bill.reconciliation for bill in bills):
        raise ValidationError('Un règlement est en cours de vérification. Contactez la comptabilité.')
    return [(str(bill.pk), bill.remaining_balance) for bill in bills if bill.remaining_balance]


def start(school, student, parent, amount, token, notify_url, return_url):
    """Créer la demande chez CinetPay. Rien n'est encaissé à cette étape."""
    if not re.fullmatch(r'[0-9a-f]{32}', token or ''):
        raise ValidationError('Actualisez la page avant de payer.')
    account = account_for(school)
    if not account:
        raise ValidationError('Le paiement en ligne n’est pas disponible dans cet établissement.')
    if closed(school):
        raise ValidationError(CLOSED)
    if amount % STEP:
        raise ValidationError(f'Le montant doit être un multiple de {STEP} FCFA.')
    lines = distribute(amount, open_bills(school, student))
    own = OnlinePayment.objects.filter(institute=school, parent=parent)
    if own.filter(created__gte=timezone.now() - timedelta(hours=1)).exclude(token=token).count() >= 10:
        raise ValidationError('Trop de demandes de paiement. Réessayez dans une heure.')
    payment, created = OnlinePayment.objects.get_or_create(institute=school, parent=parent, token=token, defaults=dict(
        student=student, amount=amount, lines=lines, reference=f'EPA{uuid4().hex[:24].upper()}'))
    if not created:
        if payment.student_id != student.pk or not payment.payment_url or payment.status != payment.PENDING:
            raise ValidationError('Cette demande de paiement est déjà traitée. Actualisez la page.')
        return payment
    try:
        data = _post(API, {
            'apikey': account.api_key, 'site_id': account.site_id, 'transaction_id': payment.reference,
            'amount': amount, 'currency': CURRENCY, 'description': f'Frais scolaires {payment.reference}',
            'notify_url': notify_url, 'return_url': return_url(payment), 'channels': 'ALL', 'lang': 'FR',
            'metadata': payment.reference})
    except ProviderError as error:
        # Le parent n'a reçu aucun lien : il ne peut pas avoir payé cette demande.
        OnlinePayment.objects.filter(pk=payment.pk).update(status=payment.FAILED, detail=str(error)[:255])
        raise ValidationError(str(error))
    body = data.get('data') if isinstance(data.get('data'), dict) else {}
    link = str(body.get('payment_url') or '')
    address = urlsplit(link)
    host = address.hostname or ''
    if str(data['code']) != '201' or address.scheme != 'https' or not (
            host == 'cinetpay.com' or host.endswith('.cinetpay.com')) or len(link) > 500:
        reason = f"{data['code']} {data.get('message', '')} {data.get('description', '')}"[:255]
        OnlinePayment.objects.filter(pk=payment.pk).update(status=payment.FAILED, detail=reason)
        raise ValidationError('CinetPay a refusé la demande. Aucun montant n’a été débité. Contactez l’établissement.')
    payment.payment_url = link
    payment.save(update_fields=['payment_url', 'modified'])
    return payment


def verify(payment, *, reallocate=False):
    """Demander l'état à CinetPay, serveur à serveur, puis l'appliquer une seule fois."""
    if payment.status == payment.DONE:
        return payment
    # Une école qui suspend le service doit encore pouvoir solder les demandes déjà ouvertes.
    account = account_for(payment.institute, active_only=False)
    if not account:
        raise ProviderError('Compte CinetPay non configuré : ce paiement ne peut pas être vérifié.')
    data = _post(API + '/check', {
        'apikey': account.api_key, 'site_id': account.site_id, 'transaction_id': payment.reference})
    return _apply(payment.pk, data, reallocate)


@transaction.atomic
def _apply(pk, data, reallocate):
    from django_school_management.financial_documents.services import issue_receipt_document

    payment = OnlinePayment.objects.select_for_update().get(pk=pk)
    if payment.status == payment.DONE:
        return payment
    body = data.get('data') if isinstance(data.get('data'), dict) else {}
    state, code = str(body.get('status') or ''), str(data['code'])
    payment.checked_at = timezone.now()
    payment.operator = str(body.get('payment_method') or '')[:40]
    payment.operator_reference = str(body.get('operator_id') or '')[:80]
    if code == '00' and state == 'ACCEPTED':
        payment.status, payment.detail = _settle(payment, body, reallocate, issue_receipt_document)
    elif payment.status != payment.REVIEW:
        # Un refus peut être provisoire selon l'opérateur : une confirmation ultérieure reste acceptée.
        payment.status = payment.FAILED if state == 'REFUSED' else payment.PENDING
        payment.detail = f"{code} {data.get('message', '')}".strip()[:255]
    payment.save()
    return payment


def _settle(payment, body, reallocate, issue_receipt):
    try:
        exact = Decimal(str(body.get('amount'))) == payment.amount
    except InvalidOperation:
        exact = False
    if not exact or body.get('currency') != CURRENCY:
        return payment.REVIEW, 'Montant ou devise différents de la demande. Rien n’a été enregistré.'
    try:
        with transaction.atomic():
            lines = payment.lines
            if reallocate:
                lines = distribute(payment.amount, open_bills(payment.institute, payment.student))
            payment.allocation = collect(
                payment.institute, payment.student, {int(pk): Decimal(amount) for pk, amount in lines.items()},
                method='mobile_money', reference=payment.reference, notes='Paiement en ligne CinetPay',
                key=hashlib.sha256(f'enligne:{payment.reference}'.encode()).hexdigest())
            payment.lines = {str(pk): int(amount) for pk, amount in lines.items()}
            issue_receipt(payment.allocation, payment.institute, None)
    except (ValidationError, PermissionDenied, Http404) as error:
        payment.allocation = None
        reason = error.messages[0] if isinstance(error, ValidationError) else 'Reçu impossible à émettre.'
        return payment.REVIEW, f'Argent reçu par CinetPay, à affecter. {reason}'[:255]
    return payment.DONE, ''
