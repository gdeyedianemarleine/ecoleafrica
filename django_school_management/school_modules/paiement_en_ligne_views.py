"""Pages du paiement en ligne : parent, notification du prestataire, suivi comptable et réglage."""
from datetime import timedelta
from urllib.parse import urlencode
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from django_school_management.payroll import crypto
from .encaissement import CLOSED, francs
from .models import OnlinePayment, OnlinePaymentSettings, SchoolExpense
from .paiement_en_ligne import STEP, ProviderError, account_for, signature_valid, start, verify
from .planning import selected
from .views_finance import finance_required
from .workspace import workspace


# --- Espace parent ---------------------------------------------------------------------------------

def parent_context(space, student):
    """Bouton de paiement et derniers essais du parent. Vide tant que l'école n'a pas configuré son compte."""
    mine = OnlinePayment.objects.filter(institute=space.school, student=student, parent=space.user)
    allowed = not space.permissions or space.permissions.can_create
    return dict(online_open=bool(allowed and space.policy.finance_mode == 'open' and account_for(space.school)),
                online_token=uuid4().hex, online_step=STEP, online_attempts=mine.select_related('allocation')[:5])


@login_required(login_url='parents:login')
@never_cache
@require_POST
def pay(request, student_id):
    from .family import parent_links
    from .family_finance import _check_link

    space = workspace(request)
    link = get_object_or_404(parent_links(space), student_id=student_id)
    _check_link(space, link.student)
    if space.permissions and not space.permissions.can_create:
        raise PermissionDenied
    back = reverse('parents:home') + '?' + urlencode({'enfant': student_id, 'onglet': 'paiements'})
    try:
        payment = start(
            space.school, link.student, request.user, francs(request.POST.get('montant')), request.POST.get('jeton'),
            request.build_absolute_uri(reverse('school_modules:cinetpay_notification')),
            lambda item: request.build_absolute_uri(reverse('parents:pay_return', args=[item.reference])))
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect(back)
    return redirect(payment.payment_url)


@csrf_exempt
@never_cache
@require_http_methods(['GET', 'POST'])
def pay_return(request, reference):
    """Page de retour. CinetPay y renvoie le parent en POST, sans session : rien n'en est lu."""
    if request.method == 'POST':
        response = HttpResponse(status=303)
        response['Location'] = reverse('parents:pay_return', args=[reference])
        return response
    return _returned(request, reference)


@login_required(login_url='parents:login')
def _returned(request, reference):
    space = workspace(request)
    if not space.school or space.role != 'parent':
        raise Http404
    payment = get_object_or_404(OnlinePayment.objects.select_related('student__admission_student', 'allocation'),
                                reference=reference, institute=space.school, parent=request.user)
    recent = payment.checked_at and timezone.now() - payment.checked_at < timedelta(seconds=10)
    if payment.status in (payment.PENDING, payment.FAILED) and payment.payment_url and not recent:
        try:
            payment = verify(payment)
        except ProviderError:
            pass  # L'état affiché reste « en attente » : aucune réussite n'est supposée.
    return render(request, 'school_modules/family/paiement_retour.html', dict(
        payment=payment, space=space,
        back=reverse('parents:home') + '?' + urlencode({'enfant': payment.student_id, 'onglet': 'paiements'})))


# --- Notification de CinetPay ----------------------------------------------------------------------

@csrf_exempt
@never_cache
@require_http_methods(['GET', 'POST'])
def cinetpay_notification(request):
    """Adresse appelée par CinetPay. La notification ne fait que déclencher la vérification serveur à serveur."""
    if request.method == 'GET':
        return HttpResponse('ok', content_type='text/plain')  # contrôle de disponibilité par CinetPay
    payment = OnlinePayment.objects.select_related('institute', 'student').filter(
        reference=request.POST.get('cpm_trans_id', '')[:40]).first()
    account = payment and account_for(payment.institute, active_only=False)
    if not account or request.POST.get('cpm_site_id') != account.site_id or not signature_valid(
            account, request.POST, request.headers.get('x-token', '')):
        return HttpResponse('Signature refusée', status=403, content_type='text/plain')
    try:
        verify(payment)
    except ProviderError:
        return HttpResponse('Vérification impossible', status=503, content_type='text/plain')
    return HttpResponse('ok', content_type='text/plain')


# --- Comptabilité ----------------------------------------------------------------------------------

@finance_required
@never_cache
def paiements_en_ligne(request):
    space = request.space
    rows = OnlinePayment.objects.filter(institute=space.school).select_related(
        'institute', 'student__admission_student__choosen_department', 'allocation')
    if request.method == 'POST':
        if not space.can_collect:
            raise PermissionDenied
        _online_action(request, rows)
        return redirect(reverse('school_modules:paiements_en_ligne') + (
            '?' + urlencode({'etat': request.GET['etat']}) if request.GET.get('etat') else ''))
    state = request.GET.get('etat', '')
    if state in dict(OnlinePayment.STATUSES):
        rows = rows.filter(status=state)
    if request.GET.get('q', '').strip():
        word = request.GET['q'].strip()[:80]
        rows = rows.filter(Q(reference__icontains=word) | Q(operator_reference__icontains=word)
                           | Q(student__admission_student__name__icontains=word))
    return render(request, 'school_modules/paiements_en_ligne.html', dict(
        space=space, page=Paginator(rows, 40).get_page(request.GET.get('page')), state=state,
        states=OnlinePayment.STATUSES, query=request.GET.get('q', ''), configured=bool(account_for(space.school)),
        can_fee=space.can_collect and space.role != 'caissiere'))


def _online_action(request, rows):
    action = request.POST.get('action')
    try:
        if action == 'verifier_tout':
            waiting = list(rows.filter(status=OnlinePayment.PENDING).order_by('checked_at', 'pk')[:5])
            done = sum(verify(item).status == item.DONE for item in waiting)
            messages.info(request, f'{len(waiting)} demande(s) vérifiée(s), {done} paiement(s) confirmé(s).')
            return
        payment = selected(rows, request.POST.get('paiement'))
        if action in ('verifier', 'affecter'):
            payment = verify(payment, reallocate=action == 'affecter')
            if payment.status == payment.DONE:
                messages.success(request, f'Paiement confirmé · Reçu {payment.allocation.receipt_number}.')
            else:
                messages.warning(request, f'{payment.get_status_display()}. {payment.detail}')
        elif action == 'frais':
            if request.space.role == 'caissiere':
                raise PermissionDenied
            _save_fee(request, payment)
        else:
            raise ValidationError('Action non reconnue. Actualisez la page et recommencez.')
    except (ValidationError, ProviderError) as error:
        messages.error(request, error.messages[0] if isinstance(error, ValidationError) else str(error))


@transaction.atomic
def _save_fee(request, payment):
    """Porter une seule fois en dépense les frais relevés chez CinetPay, pour un solde net exact."""
    if request.space.policy.finance_mode != 'open':
        raise ValidationError(CLOSED)
    fee = francs(request.POST.get('frais'), 'Frais')
    payment = OnlinePayment.objects.select_for_update(of=('self',)).get(pk=payment.pk)
    if payment.status != payment.DONE or payment.fee is not None:
        raise ValidationError('Les frais se saisissent une seule fois, sur un paiement réussi.')
    if fee >= payment.amount:
        raise ValidationError('Les frais doivent être inférieurs au paiement.')
    payment.fee = fee
    payment.fee_expense = SchoolExpense.objects.create(
        institute=payment.institute, category='autre', label=f'Frais CinetPay {payment.reference}', beneficiary='CinetPay',
        amount=fee, expense_date=timezone.localdate(), recorded_by=request.user)
    payment.save(update_fields=['fee', 'fee_expense', 'modified'])
    messages.success(request, 'Frais enregistrés en dépense.')


class MerchantForm(forms.Form):
    site_id = forms.RegexField(r'^[0-9]{3,40}$', label='Identifiant du site (site_id)', required=False,
                               error_messages={'invalid': 'Le site_id ne contient que des chiffres.'})
    api_key = forms.CharField(label='Clé API (apikey)', max_length=200, required=False,
                              widget=forms.PasswordInput(attrs={'autocomplete': 'off'}))
    secret_key = forms.CharField(label='Clé secrète (Secret Key)', max_length=200, required=False,
                                 widget=forms.PasswordInput(attrs={'autocomplete': 'off'}))
    active = forms.BooleanField(label='Proposer le paiement en ligne aux parents', required=False)


@finance_required
@never_cache
@transaction.atomic
def paiement_en_ligne_reglages(request):
    space = request.space
    if not space.management:
        raise PermissionDenied
    record = OnlinePaymentSettings.objects.filter(institute=space.school).first() or OnlinePaymentSettings(institute=space.school)
    if request.method == 'POST':
        form = MerchantForm(request.POST)
        if request.POST.get('action') == 'delete_cles':
            record.active, record.api_key_secret, record.secret_key_secret = False, '', ''
            record.updated_by = request.user
            record.save()
            messages.success(request, 'Clés effacées. Le paiement en ligne est arrêté.')
            return redirect('school_modules:paiement_en_ligne_reglages')
        if form.is_valid():
            data = form.cleaned_data
            record.site_id = data['site_id']
            # Un champ laissé vide conserve la clé enregistrée, qui n'est jamais réaffichée.
            if data['api_key']:
                record.api_key_secret = crypto.encrypt(data['api_key'])
            if data['secret_key']:
                record.secret_key_secret = crypto.encrypt(data['secret_key'])
            if data['active'] and not (record.site_id and record.api_key_secret and record.secret_key_secret):
                form.add_error('active', 'Renseignez le site_id et les deux clés avant d’activer le paiement.')
            else:
                record.active, record.updated_by = data['active'], request.user
                record.save()
                messages.success(request, 'Réglages enregistrés.')
                return redirect('school_modules:paiement_en_ligne_reglages')
    else:
        form = MerchantForm(initial={'site_id': record.site_id, 'active': record.active})
    saved = OnlinePaymentSettings.objects.filter(institute=space.school).first()
    return render(request, 'school_modules/paiement_en_ligne_reglages.html', dict(
        space=space, form=form, record=saved, ready=bool(account_for(space.school)),
        has_api=bool(saved and saved.api_key_secret), has_secret=bool(saved and saved.secret_key_secret),
        notify_url=request.build_absolute_uri(reverse('school_modules:cinetpay_notification'))))
