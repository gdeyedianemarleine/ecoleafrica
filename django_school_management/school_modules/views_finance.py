import uuid
from datetime import timedelta
from hashlib import sha256
from functools import wraps
from datetime import date
from decimal import Decimal
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator

from .classes_ecole import libelle_eleve
from .workspace import workspace
from .fee_rules import EXAM_KINDS, TUITION_ERROR, billing_students, level_code, preview, previously_billed, student_terms
from .billing import PAYABLE, balances, payment_parts, settle
from .encaissement import cash_in, cash_out, till
from .forms import InvoiceLine, ReceiptForm, ClosingForm

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Prefetch, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_safe

from django_school_management.academics.models import AcademicSession, Department, Batch
from django_school_management.students.models import Student

from .models import (
    SchoolConfiguration,
    CYCLE_CHOICES,
    STATUT_ELEVE_CHOICES,
    AutoReminderSchedule,
    FeeConfig,
    FeeInvoice,
    FeeReduction,
    InKindFee,
    SMSMessage,
    SchoolExpense,
    StaffAttendance,
    TuitionPayment,
    # ECOLE PRO AFRICA - Nouveaux modèles
    FeeSchedule,
    OnlinePayment,
    PaymentAllocation,
    CashRegisterSession,
    CashMovement,
    CashCount,
    SMSTransactionNotification,
    PaymentAuditLog,
)
from .services import calculate_sms_segments

# Import forms for use in views
from .forms import (
    FeeScheduleForm,
    FeeInvoiceForm,
    CashRegisterSessionForm,
    CashMovementForm,
    BulkSMSForm,
    RefundForm,
)

User = get_user_model()


# =====================================================================
# 7. COMPTABILITE & PARAMETRAGE CAISSE
# =====================================================================


def finance_required(view):
    @login_required
    @wraps(view)
    def checked(request, *args, **kwargs):
        request.space = workspace(request)
        if not request.space.finance:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return checked


def school_expenses(school):
    return SchoolExpense.objects.filter(Q(institute=school) | Q(institute=None, recorded_by__institute=school))


def anonymous_salaries(space, expenses):
    """Sans habilitation à la paie, un salaire reste compté mais son bénéficiaire n'est pas nommé."""
    rows = list(expenses)
    if not space.payroll:
        for expense in rows:
            if expense.category == 'salaire':
                expense.label, expense.beneficiary, expense.note = 'Salaire', '', ''
    return rows


def visible_expenses(space, expenses, limit=None):
    """Dépenses à afficher. Sans habilitation à la paie, les salaires sont réunis par mois : le total reste
    exact sans révéler le montant versé à chacun."""
    if space.payroll:
        return list(expenses[:limit])
    rows, months = list(expenses.exclude(category='salaire')), {}
    for day, amount in expenses.filter(category='salaire').values_list('expense_date', 'amount'):
        row = months.setdefault((day.year, day.month), SchoolExpense(
            category='salaire', label=f'Salaires · {day:%m/%Y}', amount=0, expense_date=day))
        row.amount += amount
        row.expense_date = max(row.expense_date, day)
    rows += months.values()
    rows.sort(key=lambda row: (row.expense_date, row.pk or 0), reverse=True)
    return rows[:limit]


def supervises(space):
    """La caisse encaisse. Corriger une écriture revient à la comptabilité et à la direction."""
    return space.role != 'caissiere'


def pays_salaries(request):
    from django_school_management.payroll.rights import capabilities

    return request.space.payroll and 'pay_execute' in capabilities(request)


def school_reminders(school):
    return AutoReminderSchedule.objects.filter(Q(institute=school) | Q(institute=None, created_by__institute=school))


def legacy_balances(space, students=None):
    students = space.students if students is None else students
    # Ne jamais utiliser le tarif d’une autre classe ou d’une autre affectation.
    prices = {}
    for config in FeeConfig.objects.filter(department__institute=space.school).order_by('modified'):
        level = level_code(config.niveau_label) if config.niveau_label else ''
        assigned = config.statut == 'Affecté'
        key = (config.department_id, config.ac_session_id, level, assigned)
        prices[key] = {
            'inscription': config.droit_inscription,
            'autres': config.autres_frais,
            'scolarite': 0 if assigned else config.scolarite_annuelle,
        }

    def amounts_by_type(queryset, field):
        rows = queryset.filter(student__in=students).order_by().values(
            'student_id', field, 'ac_session_id'
        ).annotate(total=Sum('amount'))
        return {(row['student_id'], row[field], row['ac_session_id']): row['total'] for row in rows}

    def total(amounts, student, kind):
        # Un versement affecté à une autre année ne solde pas l'année en cours.
        return sum(amounts.get((student.pk, kind, year), 0) for year in {None, student.ac_session_id})

    payments = amounts_by_type(TuitionPayment.objects.filter(is_deleted=False), 'payment_type')
    reductions = amounts_by_type(FeeReduction.objects.filter(is_active=True), 'reduction_type')
    for student in billing_students(students):
        level, status = student_terms(student)
        department = student.admission_student.choosen_department_id
        keys = ((department, year, lvl, status == 'assigned')
                for year in (student.ac_session_id, None) for lvl in (level, ''))
        fees = next((prices[key] for key in keys if key in prices), {})
        if not fees:
            continue
        # Un versement de scolarité ne solde pas automatiquement des droits d’inscription.
        paid = reduction = 0
        rest = {}
        for kind, due in fees.items():
            discount = min(due, total(reductions, student, kind))
            reduction += discount
            settled = min(due - discount, total(payments, student, kind))
            paid += settled
            rest[kind] = due - discount - settled
        gross = sum(fees.values())
        yield dict(student=student, tarif=fees, detail=rest, du=gross, paid=paid, reduction=reduction, reste=gross-paid-reduction)


def school_students(space):
    """Tous les dossiers de l'école, y compris les élèves sortis : leurs écritures restent consultables."""
    return space.limit(Student._base_manager.filter(admission_student__choosen_department__institute=space.school))


def billed_this_year(space):
    # Un droit d'examen facturé seul ne remplace ni l'inscription ni la scolarité.
    return previously_billed(FeeInvoice.objects.filter(
        institute=space.school, student=OuterRef('pk')).exclude(invoice_type__in=EXAM_KINDS), OuterRef('ac_session_id'))


def direct_balances(space, students):
    """Reliquats hors factures. Un élève facturé pour son année est suivi par ses seules factures."""
    return [row for row in legacy_balances(space, students.exclude(Exists(billed_this_year(space)))) if row['reste']]


def without_payment(space, students):
    """Élèves redevables n'ayant rien versé pour leur année, ni directement ni sur facture."""
    paid = set(TuitionPayment.objects.filter(is_deleted=False, student__in=students).filter(
        Q(ac_session=None) | Q(ac_session=F('student__ac_session'))).values_list('student_id', flat=True))
    rows = [row for row in direct_balances(space, students) if row['student'].pk not in paid]
    bills = {}
    for invoice in balances(previously_billed(
            space.invoices.filter(student__in=students), F('student__ac_session_id'))):
        bills.setdefault(invoice.student_id, []).append(invoice)
    known = {row['student'].pk: row for row in rows}
    for pk, invoices in bills.items():
        if pk in paid or any(inv.paid_amount or inv.reconciliation for inv in invoices):
            if pk in known:
                rows.remove(known[pk])
            continue
        due = sum(inv.total_amount for inv in invoices)
        if pk in known:
            known[pk]['du'] += due
            known[pk]['reste'] += due
            continue
        rows.append(dict(student=invoices[0].student, du=due, paid=0, reduction=0, reste=due))
    return sorted(rows, key=lambda row: (row['student'].admission_student.name, row['student'].pk))


def hub_rights(space):
    """Actions proposées dans la page : mêmes conditions que les contrôles du serveur."""
    is_open = space.policy.finance_mode != 'closed'
    edit = is_open and space.can_edit
    create = is_open and space.can_create
    delete = is_open and (not space.permissions or space.permissions.can_delete)
    sms = 'sms' not in space.denied
    senior = supervises(space)
    return dict(
        payer=create, ajouter=create, modifier=edit, retirer=delete and edit and senior,
        reduire=create and senior, effectif=edit and senior, facturer=edit and senior,
        annuler=edit and create and space.management,
        programmer=create and sms, relancer=edit and sms, supprimer=delete, sms=sms,
    )


def _choice(value, choices):
    if value not in dict(choices):
        raise ValidationError('Choix non reconnu. Actualisez la page et recommencez.')
    return value


def _text(request, key, size, label='', default=''):
    value = ' '.join(request.POST.get(key, '').split()) or default
    if label and not value:
        raise ValidationError(f'Renseignez le champ « {label} ».')
    return value[:size]


def _hub(tab):
    return redirect(reverse('school_modules:comptabilite_hub') + '#tab-' + tab)


HUB_TABS = {
    'record_payment': 'paiements', 'soft_delete_payment': 'paiements', 'add_inkind': 'paiements',
    'add_reduction': 'reductions', 'cancel_reduction': 'reductions', 'add_expense': 'depenses',
    'cancel_expense': 'depenses',
}


def _whole(value, minimum=1):
    try:
        return forms.IntegerField(min_value=minimum, max_value=9999999999).clean(value)
    except ValidationError:
        raise ValidationError('Indiquez un montant entier et positif en FCFA.')


def _check_direct(space, student, kind, amount, year):
    """Un versement direct ne double pas une facture et ne dépasse pas le tarif connu."""
    current = year in (None, student.ac_session)
    session = student.ac_session_id if current else year.pk
    due = previously_billed(space.invoices.filter(student=student, status__in=PAYABLE), session).exclude(
        invoice_type__in=EXAM_KINDS)
    if any(bill.remaining_balance for bill in due):
        raise ValidationError('Cet élève a une facture à régler. Utilisez « Encaisser une facture » : '
                              'un versement direct ne la solderait pas.')
    if current:
        row = next(legacy_balances(space, space.students.filter(pk=student.pk)), None)
        if row and row['tarif'].get(kind) and amount > row['detail'][kind]:
            raise ValidationError(f"Le reste dû pour ce poste est de {row['detail'][kind]:.0f} FCFA. "
                                  'Encaissez ce montant au plus. Le surplus se verse sur un autre poste.')


def _adjust_invoice(request):
    """Corriger ou annuler une facture après un changement de classe, de statut, une remise ou une sortie."""
    from .planning import selected

    space, post = request.space, request.POST
    pk = selected(space.invoices.filter(status__in=('draft', *PAYABLE, 'paid')), post.get('invoice_id')).pk
    FeeInvoice.objects.select_for_update().get(pk=pk)
    invoice = balances(space.invoices.filter(pk=pk))[0]
    total = _whole(post.get('amount'), 0)
    reason = _text(request, 'reason', 200, 'Motif')
    if invoice.reconciliation:
        raise ValidationError('Rapprochez les versements de l’élève avant de corriger sa facture.')
    paid = invoice.paid_amount
    if total < paid:
        raise ValidationError(f'{paid:.0f} FCFA sont déjà réglés sur cette facture. Remboursez d’abord le versement.')
    old, draft = invoice.total_amount, invoice.status == 'draft'
    if total == old and not draft:
        raise ValidationError('Indiquez un montant différent, ou 0 pour annuler la facture.')
    invoice.total_amount = total or old
    invoice.status = ('cancelled' if not total else 'paid' if total == paid
                      else 'partially_paid' if paid else 'issued')
    # L'échéancier ne correspond plus au montant : il se refait depuis le dossier de l'élève.
    if total != old:
        invoice.installments.exclude(status__in=('cancelled', 'paid')).update(status='cancelled')
    change = 'annulée' if not total else f'émise pour {total} FCFA' if draft else f'portée de {old:.0f} à {total} FCFA'
    author = request.user.get_full_name() or request.user.username
    trace = f'{timezone.localdate():%d/%m/%Y} · Facture {change} par {author} · {reason}'
    invoice.notes = '\n'.join(filter(None, (invoice.notes, trace)))
    invoice.save(update_fields=['total_amount', 'status', 'notes', 'modified'])
    messages.success(request, f'Facture {invoice.invoice_number} {change}.')
    return redirect(reverse('school_modules:fee_invoice_list') + f'?q={invoice.invoice_number}')


def _cancel_expense(request):
    """Contre-passer une dépense saisie par erreur : la ligne d'origine reste au journal."""
    from .planning import selected

    space, post = request.space, request.POST
    expense = selected(school_expenses(space.school).select_for_update(of=('self',)), post.get('expense_id'))
    reason = _text(request, 'reason', 200, 'Motif')
    if expense.category == 'salaire' or OnlinePayment.objects.filter(fee_expense=expense).exists():
        raise ValidationError('Cette dépense vient de la paie ou du paiement en ligne. Elle ne s’annule pas ici.')
    label = f'Annulation de la dépense n° {expense.pk}'
    if expense.amount <= 0 or school_expenses(space.school).filter(label=label).exists():
        raise ValidationError('Cette dépense est déjà annulée.')
    reverse_line = SchoolExpense.objects.create(
        institute=space.school, category=expense.category, label=label, beneficiary=expense.beneficiary,
        amount=-expense.amount, recorded_by=request.user, note=reason)
    messages.success(request, 'Dépense annulée par une écriture inverse.')
    moves = dict(CashMovement.objects.filter(related_expense=expense).order_by().values_list('movement_type').annotate(
        total=Sum('amount')))
    out = moves.get('outflow', 0) - moves.get('inflow', 0)
    if out > 0:
        session = till(space.school, request.user)
        if session:
            CashMovement.objects.create(session=session, movement_type='inflow', amount=out, related_expense=expense,
                                        recorded_by=request.user, description=reverse_line.label)
        else:
            messages.warning(request, f'{out:.0f} FCFA étaient sortis de la caisse. Ouvrez votre caisse et '
                                      'enregistrez leur retour en associant cette dépense.')


@transaction.atomic
def _hub_action(request, action):
    from .planning import selected

    space, post = request.space, request.POST
    rights = hub_rights(space)
    needed = {
        'record_payment': 'payer', 'soft_delete_payment': 'retirer', 'cancel_reduction': 'reduire',
        'add_reminder': 'programmer', 'send_bulk_arrears_sms': 'relancer',
        'toggle_reminder': 'relancer', 'delete_reminder': 'supprimer',
        'mark_dropped': 'effectif', 'reinstate': 'effectif', 'add_reduction': 'reduire',
        'adjust_invoice': 'facturer', 'cancel_expense': 'annuler',
    }.get(action, 'ajouter')
    if not rights[needed]:
        raise PermissionDenied
    in_school = {'student__admission_student__choosen_department__institute': space.school}

    if action in ('record_payment', 'add_reduction', 'add_expense'):
        amount = _whole(post.get('amount'))
    if action in ('record_payment', 'add_reduction'):
        student = selected(space.students, post.get('student'))
        field, choices = (('payment_type', TuitionPayment.PAYMENT_TYPE_CHOICES) if action == 'record_payment'
                          else ('reduction_type', FeeReduction.REDUCTION_TYPE_CHOICES))
        kind = _choice(post.get(field, 'scolarite'), choices)
        if kind == 'scolarite' and student_terms(student)[1] == 'assigned':
            raise ValidationError(TUITION_ERROR)
        billed = previously_billed(space.invoices.filter(student=student), student.ac_session_id).exists()

    if action == 'record_payment':
        year = post.get('ac_session') or ''
        paid_year = AcademicSession.objects.filter(pk=year).first() if year.isdecimal() and len(year) < 19 else None
        if year and not paid_year:
            raise ValidationError('Année scolaire inconnue.')
        method = _choice(post.get('payment_method', 'especes'), TuitionPayment.PAYMENT_METHOD_CHOICES)
        note = _text(request, 'note', 255)
        _lock_school(space)
        # Le numéro dérive du jeton du formulaire : un double envoi retombe sur le même reçu.
        token = post.get('jeton') or uuid.uuid4().hex
        digest = sha256(repr((space.school.pk, request.user.pk, token, student.pk, kind, amount, method, year,
                              note)).encode()).hexdigest()
        number = f"REC-{timezone.localdate():%Y%m%d}-{digest[:12].upper()}"
        if not TuitionPayment.objects.filter(receipt_number=number).exists():
            _check_direct(space, student, kind, amount, paid_year)
        payment, created = TuitionPayment.objects.get_or_create(
            receipt_number=number,
            defaults=dict(student=student, payment_type=kind, amount=amount, payment_method=method, note=note,
                          ac_session=paid_year, recorded_by=request.user),
        )
        if not created:
            messages.warning(request, f"Ce versement est déjà enregistré (Reçu {payment.receipt_number}).")
        else:
            messages.success(request, f"Versement enregistré (Reçu {payment.receipt_number}).")
            if not cash_in(payment, space.school, request.user):
                messages.warning(request, 'Aucune caisse ouverte à votre nom : ce versement en espèces reste à rattacher.')

    elif action == 'soft_delete_payment':
        from django_school_management.financial_documents.services import cancel_receipts

        payment = selected(TuitionPayment.objects.select_for_update(of=('self',)).filter(**in_school), post.get('payment_id'))
        if payment.is_deleted:
            # Conserver l'auteur et l'heure de la première suppression.
            messages.info(request, f"Le versement {payment.receipt_number} est déjà supprimé.")
        else:
            payment.is_deleted, payment.deleted_by, payment.deleted_at = True, request.user, timezone.now()
            payment.save(update_fields=['is_deleted', 'deleted_by', 'deleted_at'])
            cancel_receipts(payment, space.school, request)
            messages.warning(request, f"Versement {payment.receipt_number} supprimé (archivé).")
            if not cash_out(payment, space.school, request.user):
                messages.warning(request, 'Ce versement est encore en caisse. Enregistrez sa sortie.')
            if previously_billed(space.invoices.filter(student=payment.student), payment.student.ac_session_id).exists():
                messages.warning(request, 'Cet élève a des factures. Si ce versement en avait été déduit, '
                                          'facturez de nouveau ce montant.')

    elif action == 'add_reduction':
        values = dict(student=student, reduction_type=kind, amount=amount, reason=_text(request, 'reason', 255))
        if not _just_saved(request, FeeReduction, 'granted_by', values):
            row = None if billed else next(legacy_balances(space, space.students.filter(pk=student.pk)), None)
            if row and row['tarif'].get(kind) and amount > row['detail'][kind]:
                raise ValidationError(f"Le reste dû pour ce poste est de {row['detail'][kind]:.0f} FCFA. "
                                      'La réduction ne peut pas le dépasser.')
            FeeReduction.objects.create(granted_by=request.user, **values)
            messages.success(request, 'Réduction enregistrée.')
            if billed:
                messages.warning(request, "Cet élève a des factures. La réduction porte sur les droits hors facture "
                                          "et ne modifie pas les factures émises. Pour réduire une facture, "
                                          "ouvrez les factures et choisissez « Corriger ».")

    elif action == 'cancel_reduction':
        reduction = selected(FeeReduction.objects.select_for_update(of=('self',)).filter(**in_school), post.get('reduction_id'))
        if reduction.is_active:
            reduction.is_active = False
            reduction.cancelled_by, reduction.cancelled_at = request.user, timezone.now()
            reduction.save(update_fields=['is_active', 'cancelled_by', 'cancelled_at'])
        messages.info(request, 'Réduction annulée.')

    elif action == 'adjust_invoice':
        return _adjust_invoice(request)

    elif action == 'cancel_expense':
        _cancel_expense(request)

    elif action == 'add_expense':
        if post.get('category') == 'salaire':
            raise ValidationError('Un salaire se règle depuis la paie, après validation du bulletin.')
        values = dict(
            institute=space.school, amount=amount,
            category=_choice(post.get('category', 'ordinaire'), SchoolExpense.CATEGORY_CHOICES),
            label=_text(request, 'label', 200, 'Libellé de la dépense'),
            beneficiary=_text(request, 'beneficiary', 150), note=post.get('note', '').strip()[:2000],
        )
        if not _just_saved(request, SchoolExpense, 'recorded_by', values):
            expense = SchoolExpense.objects.create(recorded_by=request.user, **values)
            if post.get('caisse') == '1':
                session = till(space.school, request.user)
                if not session:
                    raise ValidationError('Ouvrez votre caisse avant d’y prendre l’argent de cette dépense.')
                if session.current_balance < amount:
                    raise ValidationError(f'La caisse contient {session.current_balance:.0f} FCFA. '
                                          'Cette dépense ne peut pas en sortir.')
                CashMovement.objects.create(
                    session=session, movement_type='outflow', amount=amount, related_expense=expense,
                    recorded_by=request.user, description=f'Dépense · {expense.label}'[:255])
            messages.success(request, 'Dépense enregistrée.')

    elif action == 'add_inkind':
        try:
            quantity = forms.IntegerField(min_value=1, max_value=100000).clean(post.get('quantity') or 1)
        except ValidationError:
            raise ValidationError('Indiquez une quantité entière et positive.')
        InKindFee.objects.create(
            student=selected(space.students, post.get('student')), quantity=quantity,
            item_name=_text(request, 'item_name', 150, default='Rame de papier'), note=_text(request, 'note', 255),
        )
        messages.success(request, 'Frais en nature enregistré.')

    elif action == 'add_reminder':
        try:
            day = forms.IntegerField(min_value=1, max_value=28).clean(post.get('day_of_month') or 25)
        except ValidationError:
            raise ValidationError('Choisissez un jour du mois entre 1 et 28.')
        today = timezone.localdate()
        AutoReminderSchedule.objects.create(
            institute=space.school, title=_text(request, 'title', 150, default='Relance mensuelle'),
            day_of_month=day, message_template=post.get('message_template', '')[:600], created_by=request.user,
            # Un jour déjà passé reporte la première relance au mois suivant.
            last_run_on=today if day <= today.day else None,
        )
        messages.success(request, f"Relance automatique programmée le {day} de chaque mois.")

    elif action in ('toggle_reminder', 'delete_reminder'):
        reminder = selected(school_reminders(space.school), post.get('reminder_id'))
        if action == 'delete_reminder':
            reminder.delete()
            messages.info(request, 'Relance automatique supprimée.')
        else:
            today = timezone.localdate()
            # Une ancienne programmation ne s'exécute qu'après cette activation explicite.
            reminder.is_active = not (reminder.is_active and reminder.institute_id)
            reminder.institute = space.school
            if reminder.is_active and reminder.day_of_month <= today.day:
                reminder.last_run_on = today
            reminder.save(update_fields=['is_active', 'institute', 'last_run_on'])
            messages.success(request, 'Relance activée.' if reminder.is_active else 'Relance suspendue.')

    elif action == 'reinstate':
        from .transfers import departed

        student = selected(school_students(space).filter(is_dropped=True), post.get('student_id'))
        if departed(Student._base_manager.filter(pk=student.pk)).exists():
            raise ValidationError('Cet élève a été transféré. Son école actuelle doit demander un transfert de retour.')
        student.is_dropped = False
        student.save(update_fields=['is_dropped'])
        messages.success(request, f"{student.admission_student.name} est de nouveau dans l'effectif.")

    elif action == 'mark_dropped':
        student = selected(space.students, post.get('student_id'))
        student.is_dropped = True
        student.save(update_fields=['is_dropped'])
        messages.warning(request, f"{student.admission_student.name} marqué comme abandon.")

    elif action == 'send_bulk_arrears_sms':
        from .sms_delivery import arrears

        _lock_school(space)
        # Ne pas préparer deux fois le même rappel tant que le premier attend son envoi.
        waiting = set(SMSMessage.objects.filter(
            institute=space.school, category='relance', status='pending',
        ).values_list('student_id', 'body'))
        prepared = 0
        for st, due in arrears(space):
            profile = getattr(st, 'extended_profile', None)
            phone = (getattr(profile, 'whatsapp_correspondant', '') or st.guardian_mobile
                     or st.admission_student.guardian_mobile_number or '').strip()
            body = f"{space.school.name} · {st.admission_student.name} · Solde restant de {due:.0f} FCFA."
            if phone and (st.pk, body) not in waiting:
                SMSMessage.objects.create(
                    institute=space.school, direction='outbound', category='relance', status='pending',
                    recipient_phone=phone, recipient_name=st.admission_student.name, student=st, body=body,
                    sms_count=max(1, calculate_sms_segments(body)['segments']), sent_by=request.user,
                )
                prepared += 1
        if prepared:
            messages.success(request, f"{prepared} SMS de relance préparé(s). Envoyez-les depuis Gestion des messages.")
        else:
            messages.info(request, "Aucune relance à préparer : aucun solde échu, numéro manquant ou SMS déjà en attente.")

    else:
        raise ValidationError('Action non reconnue. Actualisez la page et recommencez.')
    return _hub(HUB_TABS.get(action, 'recouvrement'))


def _lock_school(space):
    from django_school_management.institute.models import InstituteProfile

    InstituteProfile.objects.select_for_update().get(pk=space.school.pk)


def _just_saved(request, model, author, values):
    """Écarter le double envoi d'une même saisie par la même personne."""
    _lock_school(request.space)
    repeated = model.objects.filter(
        created__gte=timezone.now() - timedelta(seconds=30), **{author: request.user}, **values).exists()
    if repeated:
        messages.warning(request, 'Cette saisie vient déjà d’être enregistrée. Pour une seconde opération identique, '
                                  'attendez 30 secondes ou précisez-la dans l’observation.')
    return repeated


@finance_required
def comptabilite_hub(request):
    if request.method == 'POST':
        try:
            return _hub_action(request, request.POST.get('action', ''))
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            if request.POST.get('action') == 'adjust_invoice':
                return redirect('school_modules:fee_invoice_list')
            return _hub(HUB_TABS.get(request.POST.get('action'), 'recouvrement'))
    query = (request.GET.get('q') or '').strip()
    payments_qs = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .select_related('student__admission_student')
    )
    if query:
        payments_qs = payments_qs.filter(
            Q(receipt_number__icontains=query) | Q(student__admission_student__name__icontains=query)
        )

    dropped_students = (
        Student._base_manager.filter(
            admission_student__choosen_department__institute=request.space.school, is_dropped=True
        )
        .select_related('admission_student')
        .prefetch_related(Prefetch(
            'tuition_payments', TuitionPayment.objects.filter(is_deleted=False), 'kept_payments'))[:40]
    )
    fee_configs = (
        FeeConfig.objects.filter(department__institute=request.space.school).select_related('department').all()
    )

    reliquats = direct_balances(request.space, request.space.students)
    unpaid_students = [row['student'] for row in without_payment(request.space, request.space.current_students)]
    removed = TuitionPayment.objects.filter(
        student__admission_student__choosen_department__institute=request.space.school, is_deleted=True,
    )
    reductions = FeeReduction.objects.filter(
        student__admission_student__choosen_department__institute=request.space.school)
    expenses = school_expenses(request.space.school)

    total_recettes = (
        TuitionPayment.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_deleted=False)
        .aggregate(s=Sum('amount'))['s']
        or 0
    )
    paid_invoices = PaymentAllocation.objects.filter(
        student__admission_student__choosen_department__institute=request.space.school,
        transaction_status='completed',
    ).aggregate(total=Sum('amount'))['total'] or 0
    total_recettes += paid_invoices
    total_depenses = school_expenses(request.space.school).aggregate(s=Sum('amount'))['s'] or 0
    total_reductions = (
        FeeReduction.objects.filter(
            student__admission_student__choosen_department__institute=request.space.school
        )
        .filter(is_active=True)
        .aggregate(s=Sum('amount'))['s']
        or 0
    )

    from .finance_lists import lists_for
    from .subventions import manages, received

    shown = visible_expenses(request.space, expenses, 40)
    undone = set(expenses.filter(amount__lt=0).values_list('label', flat=True))
    for row in shown:
        row.reversed = -row.amount
        row.cancellable = bool(row.pk and row.amount > 0 and row.category != 'salaire'
                               and f'Annulation de la dépense n° {row.pk}' not in undone)

    return render(
        request,
        'school_modules/comptabilite_hub.html',
        {
            'recettes_etat': received(request.space.school) if manages(request.space) else None,
            'finance_lists': lists_for(request.space),
            'students': request.space.students.order_by('admission_student__name', 'pk'),
            'sessions': AcademicSession.objects.order_by('-year')[:6],
            'payments': payments_qs[:60],
            'payments_count': payments_qs.count(),
            'deleted_payments': removed.select_related(
                'student__admission_student', 'deleted_by').order_by('-deleted_at', '-pk')[:40],
            'deleted_count': removed.count(),
            'dropped_students': dropped_students,
            'reliquats': reliquats[:100],
            'reliquats_count': len(reliquats),
            'fee_configs': fee_configs,
            'reductions': reductions.select_related('student__admission_student')[:40],
            'reductions_count': reductions.count(),
            'expenses': shown,
            'expenses_count': expenses.count(),
            'inkind_fees': InKindFee.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            )
            .select_related('student__admission_student')
            .all()[:40],
            'reminders': school_reminders(request.space.school),
            'unpaid_students': unpaid_students,
            'total_recettes': total_recettes,
            'paid_invoices': paid_invoices,
            'total_depenses': total_depenses,
            'total_reductions': total_reductions,
            'solde_net': total_recettes - total_depenses,
            'query': query,
            'droits': hub_rights(request.space),
            'jeton': uuid.uuid4().hex,
        },
    )


@finance_required
def fee_config_view(request):
    """Paramétrage caisse : droits d'inscription et scolarité par cycle et statut."""
    if request.method == 'POST':
        from .planning import selected

        if not request.POST.get('department'):
            messages.error(request, "Choisissez une classe pour ce tarif.")
            return redirect('school_modules:fee_config')
        try:
            amounts = {
                key: forms.IntegerField(min_value=0, max_value=9999999999).clean(request.POST.get(key) or 0)
                for key in ('droit_inscription', 'scolarite_annuelle', 'autres_frais')
            }
            if request.POST.get('statut') not in dict(STATUT_ELEVE_CHOICES):
                raise ValidationError("Choisissez le statut d’affectation.")
            if request.POST['statut'] == 'Affecté' and amounts['scolarite_annuelle']:
                raise ValidationError(TUITION_ERROR)
            cycle = _choice(request.POST.get('cycle', 'SECONDAIRE GENERAL'), CYCLE_CHOICES)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect('school_modules:fee_config')
        FeeConfig.objects.create(
            cycle=cycle,
            statut=request.POST.get('statut', 'Affecté'),
            department=selected(Department.objects.filter(institute=request.space.school), request.POST['department']),
            niveau_label=_text(request, 'niveau_label', 60),
            **amounts,
        )
        messages.success(request, "Tarif d'inscription et de scolarité enregistré.")
        return redirect('school_modules:fee_config')

    return render(
        request,
        'school_modules/fee_config.html',
        {
            'configs': FeeConfig.objects.filter(department__institute=request.space.school)
            .select_related('department')
            .all(),
            'cycles': CYCLE_CHOICES,
            'statuts': STATUT_ELEVE_CHOICES,
            'departments': request.space.populated_departments(),
        },
    )


@finance_required
@never_cache
def print_receipt_view(request, pk):
    payment = get_object_or_404(
        TuitionPayment.objects.filter(
            is_deleted=False, student__admission_student__choosen_department__institute=request.space.school
        ).select_related('student__admission_student'),
        pk=pk,
    )
    institute = request.space.school
    return render(
        request,
        'school_modules/print_receipt.html',
        {
            'payment': payment,
            'institute': institute,
        },
    )


# =====================================================================
# 8. AUTRES ACTIONS & ARRIVEES/SORTIES DU PERSONNEL
# =====================================================================


@login_required
def autres_actions_hub(request):
    return render(
        request,
        'school_modules/autres_actions_hub.html',
        {
            'departments': workspace(request).populated_departments(),
        },
    )


@login_required
def staff_attendance_view(request):
    space = workspace(request)
    if not space.school or space.role in ('student', 'parent'):
        raise PermissionDenied
    users = User.objects.filter(institute=space.school, is_active=True, is_superuser=False)
    if not space.management:
        users = users.filter(pk=request.user.pk)
    if request.method == 'POST':
        StaffAttendance.objects.create(
            user=get_object_or_404(users, pk=request.POST.get('user') or request.user.pk),
            date=request.POST.get('date') or timezone.now().date(),
            arrival_time=request.POST.get('arrival_time') or None,
            departure_time=request.POST.get('departure_time') or None,
            note=request.POST.get('note', ''),
        )
        messages.success(request, 'Pointage enregistré.')
        return redirect('school_modules:staff_attendance')

    return render(
        request,
        'school_modules/staff_attendance.html',
        {
            'records': StaffAttendance.objects.filter(user__in=users).select_related('user')[:60],
            'users': users,
        },
    )


# =====================================================================
# 9. ESPACE DU PERSONNEL
# =====================================================================


def own_card(space):
    """Carte d'accès et photo de la personne connectée, en lecture seule."""
    from .cartes import attach, load_photos, refusal, staff_people
    from .cartes_vues import data_url
    from .personnel_forms import NON_STAFF

    if space.role in NON_STAFF:
        return {}
    person = next((p for p in staff_people(space.school) if space.user.pk in p.ids.get('user', ())), None)
    if not person:
        return {}
    attach(space.school, [person])
    return {'person': person, 'card': person.card, 'blocked': refusal(person.card, person) if person.card else '',
            'photo': data_url(load_photos(space.school, [person], (220, 280)).get(person.key))}


@login_required
def espace_personnel_hub(request):
    space = workspace(request)
    if not space.school:
        raise PermissionDenied
    if request.method == 'POST' and request.POST.get('action') == 'update_my_info':
        u = request.user
        u.first_name = ' '.join(request.POST.get('first_name', u.first_name).split())
        u.last_name = ' '.join(request.POST.get('last_name', u.last_name).split())
        if not (u.last_name or u.first_name) or any(len(getattr(u, key)) > User._meta.get_field(key).max_length
                                  for key in ('first_name', 'last_name')):
            messages.error(request, 'Indiquez votre nom et vos prénoms, sans dépasser 150 caractères.')
            return redirect('school_modules:espace_personnel')
        try:
            email = forms.EmailField().clean(request.POST.get('email', u.email))
            if User.objects.filter(email__iexact=email).exclude(pk=u.pk).exists():
                raise ValidationError('Adresse déjà attribuée.')
        except ValidationError:
            messages.error(request, "Adresse e-mail non valide ou déjà utilisée.")
            return redirect('school_modules:espace_personnel')
        u.email = email
        u.save(update_fields=['first_name', 'last_name', 'email'])
        messages.success(request, 'Vos informations personnelles ont été mises à jour.')
        return redirect('school_modules:espace_personnel')

    if not space.management:
        return render(request, 'school_modules/espace_personnel.html', own_card(space))
    from .planning import planning_assignments
    assignments = planning_assignments(space)
    return render(
        request,
        'school_modules/espace_personnel.html',
        {
            'secondary_assignments': assignments.filter(
                cycle='SECONDAIRE GENERAL'
            ).select_related('teacher', 'subject', 'department')[:20],
            'primary_assignments': assignments.filter(
                cycle='PRIMAIRE'
            ).select_related('teacher', 'subject', 'department')[:20],
            'admin_users': User.objects.filter(
                institute=space.school,
                is_superuser=False,
                requested_role__in=['admin', 'academic_officer', 'editor'],
            )[:20],
            'teachers_count': space.teachers.count(),
        },
    )


# =====================================================================
# 12. ARCHIVES
# =====================================================================


from .archives import archives_hub  # noqa: E402,F401


# =====================================================================
# ECOLE PRO AFRICA - MODULE DE GESTION DES FRAIS SCOLAIRES
# Views pour les nouveaux modèles de paiement et gestion avancée
# =====================================================================


@finance_required
def fee_schedule_list(request):
    """Afficher la couverture par niveau et affectation pour l’année choisie."""
    from .fee_rules import fee_levels
    from .niveaux import parse

    space = request.space
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'active')
    year = request.GET.get('annee', '')
    years = AcademicSession.objects.order_by('-year')
    session = space.session or years.first()
    if year:
        session = get_object_or_404(years, pk=int(year) if year.isdecimal() and len(year) <= 18 else 0)
    base = FeeSchedule.objects.filter(institute=space.school, academic_session=session)
    today = timezone.localdate()
    active = base.filter(status='active', batch=None, valid_from__lte=today).filter(
        Q(valid_to=None) | Q(valid_to__gte=today)
    )
    prices = {}
    for rate in active:
        prices.setdefault((rate.level, rate.assignment_status), []).append(rate)
    configured = SchoolConfiguration.objects.filter(institute=space.school).exists()
    matrix = []
    for key, label in fee_levels(space.school):
        if parse(key):
            # Séries techniques et spécialités : écoles concernées, ou tarif déjà enregistré.
            if not space.technical and not any(level == key for level, _ in prices):
                continue
        elif not configured and key not in ('6eme', '5eme', '4eme', '3eme', '2ndeA', '2ndeC', '1ereA', '1ereC', '1ereD',
                       'TleA', 'TleC', 'TleD'):
            continue
        cells = []
        for status, name in FeeSchedule.ASSIGNMENT_STATUS_CHOICES:
            entries = prices.get((key, status), [])
            cells.append((status, name, entries))
        matrix.append((key, label, cells))

    assignment = request.GET.get('affectation', '')
    qs = base.select_related('batch__department', 'batch__year', 'academic_session')
    if assignment:
        qs = qs.filter(assignment_status=assignment)
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if query:
        qs = qs.filter(Q(level__icontains=level_code(query)) | Q(batch__department__name__icontains=query))
    page = Paginator(qs.order_by('level', 'assignment_status', '-valid_from', 'pk'), 15).get_page(request.GET.get('page'))
    return render(request, 'school_modules/fee_schedule_list.html', {
        'page_obj': page, 'assignment': assignment, 'statuses': FeeSchedule.ASSIGNMENT_STATUS_CHOICES,
        'fee_schedules': page.object_list, 'query': query, 'status_filter': status_filter,
        'years': years, 'session': session, 'matrix': matrix,
        'create_rate': space.can_create and space.policy.finance_mode != 'closed',
        'edit_rate': space.can_edit and space.policy.finance_mode != 'closed',
    })


def _lock_rate_school(request):
    from django_school_management.institute.models import InstituteProfile

    if request.POST.get('ecole', str(request.space.school.pk)) != str(request.space.school.pk):
        raise PermissionDenied
    InstituteProfile.objects.select_for_update().get(pk=request.space.school.pk)


@finance_required
@transaction.atomic
def fee_schedule_create(request):
    """Créer un nouveau calendrier tarifaire."""
    if request.method == 'POST':
        _lock_rate_school(request)
        form = FeeScheduleForm(request.POST, institute=request.space.school)
        if form.is_valid():
            fee_schedule = form.save(commit=False)
            fee_schedule.institute = request.space.school
            fee_schedule.created_by = request.user
            fee_schedule.save()
            messages.success(request, f"Calendrier tarifaire {fee_schedule} créé avec succès.")
            return redirect(reverse('school_modules:fee_schedule_list') +
                            f'?annee={fee_schedule.academic_session_id}&status=all#grilles')
    else:
        initial = {'academic_session': request.space.session}
        for key in ('assignment_status', 'level'):
            if request.GET.get(key):
                initial[key] = request.GET[key]
        year = request.GET.get('annee', '')
        if year.isdecimal() and len(year) <= 18:
            initial['academic_session'] = get_object_or_404(AcademicSession, pk=year)
        form = FeeScheduleForm(institute=request.space.school, initial=initial)

    return render(
        request,
        'school_modules/fee_schedule_form.html',
        {
            'form': form,
            'title': 'Nouveau tarif scolaire',
        },
    )


@finance_required
@transaction.atomic
def fee_schedule_update(request, pk):
    """Mettre à jour un calendrier tarifaire existant."""
    queryset = FeeSchedule.objects.filter(institute=request.space.school)
    if request.method == 'POST':
        _lock_rate_school(request)
        queryset = queryset.select_for_update()
    fee_schedule = get_object_or_404(queryset, pk=pk)

    if request.method == 'POST':
        form = FeeScheduleForm(request.POST, institute=request.space.school, instance=fee_schedule)
        if form.is_valid():
            form.save()
            messages.success(request, "Calendrier tarifaire mis à jour avec succès.")
            return redirect(reverse('school_modules:fee_schedule_list') +
                            f'?annee={fee_schedule.academic_session_id}&status=all#grilles')
    else:
        form = FeeScheduleForm(institute=request.space.school, instance=fee_schedule)

    return render(
        request,
        'school_modules/fee_schedule_form.html',
        {
            'form': form,
            'title': f'Modifier {fee_schedule}',
        },
    )


@finance_required
@transaction.atomic
def fee_schedule_issue(request, pk):
    submitting = request.method == 'POST'
    schedules = FeeSchedule.objects.filter(institute=request.space.school)
    schedule = get_object_or_404(schedules.select_for_update() if submitting else schedules, pk=pk)
    today = timezone.localdate()
    try:
        rows, token = preview(request.space, schedule, lock=submitting)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect('school_modules:fee_schedule_list')
    count = sum(len(lines) for _, lines, _ in rows)
    if submitting:
        try:
            due = forms.DateField().clean(request.POST.get('due_date'))
            if due < today:
                raise ValidationError("L’échéance ne peut pas précéder l’émission.")
            if token != request.POST.get('preview') or not count:
                raise ValidationError("La liste a changé. Vérifiez l’aperçu avant de confirmer.")
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
        else:
            FeeInvoice.objects.bulk_create([
                FeeInvoice(
                    institute=request.space.school, student=student, fee_schedule=schedule,
                    ac_session_id=schedule.academic_session_id,
                    issue_date=today, due_date=due, status='issued', created_by=request.user,
                    invoice_type=kind, total_amount=amount,
                    invoice_number=f'FCT-{today.year}-{uuid.uuid4().hex[:14].upper()}',
                )
                for student, lines, _ in rows for kind, _, amount in lines
            ], batch_size=250)
            messages.success(request, f"{count} facture(s) émise(s).")
            return redirect('school_modules:fee_invoice_list')
    return render(request, 'school_modules/fee_schedule_issue.html', {
        'schedule': schedule, 'rows': rows, 'count': count, 'preview': token,
        'total': sum(total for _, _, total in rows), 'today': today,
    })


@finance_required
@require_safe
@never_cache
def payment_history(request):
    """Journal en lecture seule, séparant les versements directs des règlements sur facture."""
    from .cashier import matching_students
    from .planning import selected
    space = request.space
    params = request.GET
    legacy = params.get('source') == 'direct'
    model = TuitionPayment if legacy else PaymentAllocation
    query = params.get('q', '').strip()[:100]
    method = params.get('mode', '')
    status = '' if legacy else params.get('statut', '')
    students = school_students(space)
    pupil = selected(students, params['student']) if params.get('student') else None
    if pupil:
        students = students.filter(pk=pupil.pk)
    entries = model.objects.filter(student__in=students)
    if legacy:
        entries = entries.filter(is_deleted=False)
    elif status:
        entries = entries.filter(transaction_status=status)
    if method:
        entries = entries.filter(payment_method=method)
    if query:
        match = Q(receipt_number__icontains=query) | Q(student_id__in=matching_students(students, query))
        if not legacy:
            match |= Q(transaction_reference__icontains=query)
        entries = entries.filter(match)
    entries = entries.select_related('student__admission_student__choosen_department').order_by('-payment_date', '-pk')
    page = Paginator(entries, 25).get_page(params.get('page'))
    return render(request, 'school_modules/payment_history.html', {
        'page_obj': page, 'legacy': legacy, 'query': query, 'pupil': pupil, 'space': space,
        'method': method, 'methods': model.PAYMENT_METHOD_CHOICES,
        'status': status, 'statuses': PaymentAllocation.TRANSACTION_STATUS_CHOICES,
    })


@finance_required
@never_cache
def fee_invoice_list(request):
    """Liste des factures avec filtres avancés."""
    from .cashier import matching_students
    from .planning import selected
    departments = request.space.populated_departments(request.space.students)
    department = selected(departments, request.GET['classe']) if request.GET.get('classe') else None
    rate = selected(FeeSchedule.objects.filter(institute=request.space.school), request.GET['tarif']) if request.GET.get('tarif') else None
    # Une facture reste suivie après la sortie de l'élève, comme dans les rapports.
    students = school_students(request.space)
    if department:
        students = students.filter(admission_student__choosen_department=department)
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('type', 'all')

    qs = request.space.invoices.filter(student__in=students).order_by('-issue_date', '-pk')
    if rate:
        qs = qs.filter(fee_schedule=rate)
    if status_filter in ('payable', 'overdue'):
        qs = qs.filter(status__in=PAYABLE)
    elif status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(invoice_type__iexact=type_filter)
    perms = request.space.permissions
    can_print = not perms or perms.can_print
    matches = []
    if query:
        ids = matching_students(students, query[:100])
        qs = qs.filter(Q(invoice_number__icontains=query) | Q(student_id__in=ids))
        if can_print:
            matches = list(request.space.students.filter(pk__in=ids).order_by('admission_student__name', 'pk')[:16])

    if status_filter == 'overdue':
        qs = [inv for inv in balances(qs) if inv.overdue_amount]
    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    return render(
        request,
        'school_modules/fee_invoice_list.html',
        {
            'departments': departments, 'department': department, 'rate': rate,
            'invoices': page.object_list if status_filter == 'overdue' else balances(page.object_list),
            'statement_students': matches[:15],
            'more_students': len(matches) > 15,
            'can_print_statement': can_print,
            'receipts': PaymentAllocation.objects.filter(
                student__admission_student__choosen_department__institute=request.space.school
            ).select_related('student__admission_student')[:10],
            'page_obj': page,
            'droits': hub_rights(request.space),
            'query': query,
            'status_filter': status_filter,
            'type_filter': type_filter,
        },
    )


@finance_required
@require_safe
@never_cache
def student_statement(request, pk):
    """Relevé toutes années, limité aux factures de l’établissement sélectionné."""
    space = request.space
    if space.permissions and not space.permissions.can_print:
        raise PermissionDenied
    student = get_object_or_404(
        billing_students(school_students(space)).select_related(
            'ac_session', 'admission_student__choosen_department'), pk=pk
    )
    today = timezone.localdate()
    invoices = balances(space.invoices.filter(
        student=student, status__in=(*PAYABLE, 'paid')
    ).order_by('due_date', 'pk'))
    numbers = {str(invoice.pk): invoice.invoice_number for invoice in invoices}
    # Chaque ligne correspond à la part du reçu attribuée à une facture de ce relevé.
    entries = []
    payments = PaymentAllocation.objects.filter(
        student=student, transaction_status__in=['completed', 'refunded']
    ).order_by('payment_date', 'pk')
    reconciliation = 0
    for payment in payments:
        parts = payment_parts(payment, numbers)
        if not parts:
            if payment.transaction_status == 'completed':
                reconciliation += 1
            continue
        for key, amount in parts.items():
            entries.append((payment, numbers[key], amount))

    direct = list(TuitionPayment.objects.filter(
        student=student, is_deleted=False
    ).order_by('payment_date', 'pk'))
    from .niveaux import parse
    level, assignment = student_terms(student)
    return render(request, 'school_modules/student_statement.html', {
        'school': space.school,
        'student': student,
        'level': dict(FeeSchedule.LEVEL_CHOICES).get(level) or (level if parse(level) else ''),
        'classe': libelle_eleve(student),
        'assignment': dict(FeeSchedule.ASSIGNMENT_STATUS_CHOICES)[assignment],
        'today': today,
        'invoices': invoices,
        'entries': entries,
        'reconciliation': reconciliation,
        'billed': sum(invoice.total_amount for invoice in invoices),
        'paid': sum(invoice.paid_amount for invoice in invoices),
        'balance': sum(invoice.remaining_balance for invoice in invoices),
        'overdue': sum(invoice.overdue_amount for invoice in invoices),
        'direct': direct,
        'direct_total': sum(payment.amount for payment in direct),
    })


@finance_required
@transaction.atomic
def fee_invoice_create(request):
    """Créer une nouvelle facture."""
    if request.method == 'POST':
        student_id = request.POST.get('student', '')
        if student_id.isdecimal() and len(student_id) < 19:
            request.space.students.select_related(None).select_for_update().filter(pk=student_id).first()
        form = FeeInvoiceForm(request.POST, space=request.space)
        if form.is_valid():
            invoice = form.save(commit=False)
            # Génération du numéro de facture
            session_year = invoice.issue_date.year
            invoice_number = f"FCT-{session_year}-{uuid.uuid4().hex[:14].upper()}"
            invoice.invoice_number = invoice_number
            invoice.institute = request.space.school
            invoice.ac_session = (invoice.fee_schedule.academic_session if invoice.fee_schedule
                                  else invoice.student.ac_session)
            invoice.created_by = request.user
            invoice.save()
            messages.success(request, f"Facture {invoice_number} créée avec succès.")
            return redirect('school_modules:fee_invoice_list')
    else:
        form = FeeInvoiceForm(
            space=request.space, initial={'issue_date': timezone.localdate(), 'status': 'issued'}
        )

    return render(
        request,
        'school_modules/fee_invoice_form.html',
        {
            'form': form,
            'title': 'Nouvelle facture',
        },
    )


@finance_required
@never_cache
def record_payment_view(request):
    return _payment(request, bulk=False)


@finance_required
def bulk_payment_view(request):
    return _payment(request, bulk=True)


def _counter(request, student, bills, destination):
    """Guichet : encaissement ou échéancier, avec retour sur le dossier de l'élève."""
    from .encaissement import plan, receive

    try:
        if request.POST['action'] == 'echeancier':
            invoice, count = plan(request, bills)
            messages.success(request, f'{invoice.invoice_number} : {count} échéances enregistrées.')
            return redirect(destination)
        payment, created = receive(request, student, bills)
    except ValidationError as error:
        messages.error(request, ' '.join(error.messages))
        if request.GET.get('invoice', '').isdecimal():
            destination += f"&invoice={request.GET['invoice']}"
        return redirect(destination)
    if not created:
        messages.info(request, f'Ce versement est déjà enregistré (reçu {payment.receipt_number}).')
    else:
        messages.success(request, f'{payment.amount:.0f} FCFA encaissés · Reçu {payment.receipt_number}.')
        if not payment.in_till:
            messages.warning(request, 'Aucune caisse ouverte à votre nom. Ouvrez votre caisse puis rattachez ce versement '
                                      'en espèces depuis le tableau comptable.')
    return redirect(f'{destination}&recu={payment.pk}')


def _payment(request, bulk):
    invoices = request.space.invoices.filter(status__in=PAYABLE).order_by('due_date', 'pk')
    from .cashier import account, find_student, issue

    selected = request.GET.get('invoice', '')
    initial = []
    student, context = None, {}
    if not bulk:
        student, context = find_student(request, invoices)
        if student:
            destination = reverse('school_modules:record_payment') + f'?student={student.pk}'
            context = account(request.space, student, selected)
            invoices = invoices.filter(pk__in=[bill.pk for bill in context['bills']])
            if request.method == 'POST':
                if request.POST.get('pupil') != str(student.pk) or not request.space.can_collect:
                    raise PermissionDenied
                if context['reconcile']:
                    messages.error(request, 'Rapprochez les versements avant tout encaissement.')
                    return redirect(destination)
                if request.POST.get('action') == 'issue_fees':
                    try:
                        created = issue(request, student)
                    except ValidationError as error:
                        messages.error(request, ' '.join(error.messages))
                    else:
                        messages.success(request, f'{len(created)} facture(s) émise(s). Vous pouvez encaisser.')
                    return redirect(destination)
                if request.POST.get('action') in ('encaisser', 'echeancier'):
                    return _counter(request, student, context['bills'], destination)
        elif request.method == 'GET':
            return render(request, 'school_modules/record_payment.html', context)
        elif request.POST.get('action') or 'pupil' in request.POST:
            raise PermissionDenied
    if selected.isdecimal() and len(selected) < 19:
        invoice = get_object_or_404(invoices, pk=selected)
        initial = [{'invoice': invoice, 'amount': int(invoice.remaining_balance)}]
    if student and request.GET.get('recu', '').isdecimal() and len(request.GET['recu']) < 19:
        context['receipt'] = PaymentAllocation.objects.filter(
            pk=request.GET['recu'], student=student, transaction_status='completed').first()
    size = 5 if bulk else 1
    lines_form = forms.formset_factory(
        InvoiceLine,
        extra=size,
        min_num=1,
        validate_min=True,
        max_num=size,
        validate_max=True,
        absolute_max=size,
    )
    data = request.POST if request.method == 'POST' else None
    form = ReceiptForm(data)
    lines = lines_form(data, initial=initial, form_kwargs={'invoices': invoices})
    if student:
        lookup = {bill.pk: bill for bill in context['bills']}
        for line in lines:
            line.fields['invoice'].label_from_instance = lambda obj: (
                f'{lookup[obj.pk].label} · {obj.invoice_number} · {lookup[obj.pk].remaining_balance:.0f} FCFA'
            )
    if data is not None and form.is_valid() and lines.is_valid():
        try:
            receipts = settle(request.space, form.cleaned_data, [line for line in lines.cleaned_data if line])
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, "Versement enregistré · " + ", ".join(receipts))
            if student:
                return redirect(destination)
            return redirect('school_modules:fee_invoice_list')
    return render(
        request,
        'school_modules/record_payment.html',
        {**context, 'form': form, 'lines': lines, 'bulk': bulk, 'available': invoices.exists(),
         'resent': student and data is not None, 'chosen': selected if student and not context['older'] else ''},
    )


@finance_required
def cash_register_session_list(request):
    """Liste des sessions de caisse."""
    institute = request.space.school

    status_filter = request.GET.get('status', 'open')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')

    qs = CashRegisterSession.objects.filter(institute=institute)
    if status_filter == 'discrepancy':
        qs = qs.filter(status='closed', counts__count_type='closing').exclude(counts__discrepancy=0).distinct()
    elif status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if request.GET.get('operator', '').isdecimal() and len(request.GET['operator']) < 19:
        qs = qs.filter(opened_by_id=request.GET['operator'])
    try:
        if date_from:
            qs = qs.filter(session_date__gte=date.fromisoformat(date_from))
        if date_to:
            qs = qs.filter(session_date__lte=date.fromisoformat(date_to))
    except ValueError:
        messages.error(request, "Vérifiez les dates.")
    page = Paginator(qs.select_related('opened_by'), 30).get_page(request.GET.get('page'))
    for session in page:
        session.mine = supervises(request.space) or session.opened_by_id == request.user.pk
        if session.status == 'closed':
            session.discrepancy = session.ending_balance - session.current_balance

    return render(
        request,
        'school_modules/cash_session_list.html',
        {
            'title': 'Caisse',
            'page_obj': page,
            'operators': User.objects.filter(institute=institute),
            'status_filter': status_filter,
            'date_from': date_from,
            'date_to': date_to,
        },
    )


@finance_required
@transaction.atomic
def cash_register_open(request):
    """Ouvrir une nouvelle session de caisse."""
    if request.method == 'POST':
        User.objects.select_for_update().get(pk=request.user.pk)
        if CashRegisterSession.objects.filter(
            institute=request.space.school, opened_by=request.user, status='open'
        ).exists():
            messages.error(request, "Clôturez votre caisse ouverte avant d’en ouvrir une autre.")
            return redirect('school_modules:cash_register_session_list')
        form = CashRegisterSessionForm(request.POST)
        if form.is_valid():
            session = form.save(commit=False)
            session.institute = request.space.school
            session.opened_by = request.user
            session.status = 'open'
            session.save()
            messages.success(request, f"Session de caisse du {session.session_date} ouverte.")
            return redirect('school_modules:cash_register_session_list')
    else:
        form = CashRegisterSessionForm(initial={'session_date': timezone.now().date()})

    return render(
        request,
        'school_modules/cash_session_form.html',
        {
            'form': form,
            'title': 'Ouvrir une session de caisse',
        },
    )


@finance_required
@transaction.atomic
def cash_register_close(request, pk):
    session = get_object_or_404(
        CashRegisterSession.objects.select_for_update(), institute=request.space.school, pk=pk, status='open'
    )
    _own_till(request, session)
    expected = session.current_balance
    form = ClosingForm(request.POST if request.method == 'POST' else None)
    if form.is_valid():
        balance = form.cleaned_data['ending_balance']
        notes = form.cleaned_data['notes']
        if balance != expected and not notes:
            form.add_error('notes', "Justifiez l’écart entre le solde attendu et le comptage.")
        else:
            session.closed_by = request.user
            session.closed_at = timezone.now()
            session.status = 'closed'
            session.ending_balance = balance
            session.save()
            CashCount.objects.create(
                session=session,
                count_type='closing',
                expected_amount=expected,
                actual_amount=balance,
                counted_by=request.user,
                notes=notes,
            )
            messages.success(request, "Caisse clôturée et comptage enregistré.")
            return redirect('school_modules:cash_register_session_list')
    return render(
        request,
        'school_modules/cash_session_close.html',
        {'session': session, 'form': form, 'expected': expected},
    )


def _own_till(request, session):
    """Chaque caissière répond de sa caisse. La comptabilité et la direction peuvent intervenir sur toutes."""
    if session.opened_by_id != request.user.pk and not supervises(request.space):
        raise PermissionDenied


def _within_cash(form, session):
    """Une sortie ne dépasse jamais l'argent présent dans la caisse, verrouillée par l'appelant."""
    data, balance = form.cleaned_data, session.current_balance
    if data['movement_type'] == 'outflow' and data['amount'] > balance:
        form.add_error('amount', f"La caisse contient {balance:.0f} FCFA. La sortie de {data['amount']:.0f} FCFA est refusée.")
    return not form.errors


def _within_document(form):
    """Une même pièce ne peut entrer ou sortir de la caisse pour plus que son montant."""
    data = form.cleaned_data
    for key in ('related_payment', 'related_expense'):
        source = data.get(key)
        if not source:
            continue
        # Verrouiller la pièce : deux caisses peuvent la saisir en même temps.
        type(source).objects.select_for_update().get(pk=source.pk)
        used = CashMovement.objects.filter(
            movement_type=data['movement_type'], **{key: source}).aggregate(total=Sum('amount'))['total'] or 0
        if used + data['amount'] > source.amount:
            form.add_error(key, f"Déjà {used:.0f} FCFA en caisse sur {source.amount:.0f} FCFA pour cette pièce.")
    return not form.errors


@finance_required
@transaction.atomic
def cash_movement_create(request, pk):
    """Enregistrer un mouvement de caisse."""
    session = get_object_or_404(
        CashRegisterSession.objects.select_for_update(), institute=request.space.school, pk=pk, status='open'
    )

    _own_till(request, session)
    form = CashMovementForm(request.POST if request.method == 'POST' else None)
    form.fields['related_payment'].queryset = PaymentAllocation.objects.filter(
        student__in=school_students(request.space), payment_method='especes', transaction_status__in=('completed', 'refunded')
    )
    expenses = school_expenses(request.space.school)
    form.fields['related_expense'].queryset = (
        expenses if request.space.payroll else expenses.exclude(category='salaire'))
    if request.method == 'POST':
        if form.is_valid() and _within_document(form) and _within_cash(form, session):
            movement = form.save(commit=False)
            movement.session = session
            movement.recorded_by = request.user
            movement.recorded_at = timezone.now()
            movement.save()
            messages.success(
                request,
                f"Mouvement de {movement.get_movement_type_display()} {movement.amount} FCFA enregistré.",
            )
            return redirect('school_modules:cash_register_session_list')

    return render(
        request,
        'school_modules/cash_movement_form.html',
        {
            'form': form,
            'session': session,
        },
    )


@finance_required
def sms_notification_list(request):
    """Liste des notifications SMS."""
    status_filter = request.GET.get('status', 'all')
    type_filter = request.GET.get('notification_type', 'all')

    qs = SMSTransactionNotification.objects.filter(student__in=request.space.students).select_related(
        'student__admission_student'
    )
    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)
    if type_filter and type_filter != 'all':
        qs = qs.filter(notification_type__iexact=type_filter)

    return render(
        request,
        'school_modules/sms_notification_list.html',
        {
            'page_obj': Paginator(qs.order_by('-created'), 40).get_page(request.GET.get('page')),
            'statuses': SMSTransactionNotification.STATUS_CHOICES,
            'status_filter': status_filter,
            'type_filter': type_filter,
        },
    )


@finance_required
def sms_bulk_send(request):
    """Envoi de SMS aux élèves."""
    form = BulkSMSForm(request.POST if request.method == 'POST' else None)
    form.fields['recipients'].queryset = request.space.students
    if request.method == 'POST':
        if form.is_valid():
            body = form.cleaned_data['message']
            scheduled_at = form.cleaned_data.get('scheduled_at')
            payment_filter = form.cleaned_data.get('payment_status_filter')
            recipients = form.cleaned_data.get('recipients', [])

            if payment_filter:
                invoices = request.space.invoices.filter(status__in=PAYABLE)
                invoices = [inv for inv in balances(invoices.filter(student__in=recipients)) if not inv.reconciliation]
                overdue = {inv.student_id for inv in invoices if inv.overdue_amount}
                unpaid = {inv.student_id for inv in invoices if inv.first_amount}
                targets = {'overdue': overdue, 'pending': unpaid - overdue, 'unsettled': unpaid}[payment_filter]
                recipients = recipients.filter(pk__in=targets)
            from .family_alerts import ready
            from .sms_delivery import phone_of, send_queued

            queued_at = scheduled_at or timezone.now()
            targets = [(student, body.replace('{student_name}', student.admission_student.name), phone_of(student))
                       for student in recipients.select_related('admission_student', 'extended_profile')]
            entries = [entry for entry in targets if entry[2]]
            if payment_filter:
                messages_queue = SMSTransactionNotification.objects.filter(student__in=request.space.students)
                SMSTransactionNotification.objects.bulk_create([SMSTransactionNotification(
                    student=student, notification_type='payment_reminder', recipient_phone=phone,
                    recipient_name=student.admission_student.name, body=text, scheduled_at=scheduled_at,
                    queued_at=queued_at, sms_segments=calculate_sms_segments(text)['segments'],
                ) for student, text, phone in entries])
            else:
                # Un message général n'est pas un avis de paiement : il rejoint les SMS d'information.
                messages_queue = SMSMessage.objects.filter(institute=request.space.school)
                messages_queue.bulk_create([SMSMessage(
                    institute=request.space.school, category='info', student=student, recipient_phone=phone,
                    recipient_name=student.admission_student.name, body=text, sent_by=request.user,
                    queued_at=queued_at, sms_count=calculate_sms_segments(text)['segments'],
                ) for student, text, phone in entries])
            if not entries:
                messages.warning(request, 'Aucun SMS préparé : aucun élève choisi ne correspond au filtre avec un numéro valide.')
                return redirect('school_modules:sms_bulk_send')
            done, left = send_queued(messages_queue)
            text = (f'{len(entries)} SMS préparé(s), {done} remis au prestataire, {left} dans la file.' if ready()
                    else f'{len(entries)} SMS mis en attente. Aucun prestataire SMS configuré.')
            if len(entries) < len(targets):
                text += f' {len(targets) - len(entries)} élève(s) sans numéro valide.'
            messages.success(request, text)
            return redirect('school_modules:' + ('sms_notification_list' if payment_filter else 'sms_hub'))

    return render(
        request,
        'school_modules/sms_bulk_send.html',
        {
            'form': form,
        },
    )


@finance_required
def finance_reports(request):
    """Factures émises sur la période et règlements rapprochés à ce jour."""
    from collections import defaultdict

    space = request.space
    # Les archives restent consultables. Seuls les choix de classe dépendent de l’effectif.
    roster = space.students
    selected_year = request.GET.get('session', '')
    if selected_year.isdecimal() and len(selected_year) < 19:
        roster = roster.filter(ac_session_id=selected_year)
    classes = Batch.objects.filter(
        department__institute=space.school, pk__in=roster.order_by().values('batch_id'),
    ).select_related('department', 'year')
    sessions = AcademicSession.objects.order_by('-year')
    qs = space.invoices.filter(status__in=(*PAYABLE, 'paid'))
    payments = PaymentAllocation.objects.filter(
        student__admission_student__choosen_department__institute=space.school, transaction_status='completed'
    )
    direct = TuitionPayment.objects.filter(
        student__admission_student__choosen_department__institute=space.school, is_deleted=False)
    movements = CashMovement.objects.filter(session__institute=space.school)
    year_invoices = None
    for key, field in [('session', 'student__ac_session_id'), ('class', 'student__batch_id')]:
        value = request.GET.get(key, '')
        if value.isdecimal() and len(value) < 19:
            # L'année d'une facture vient de son tarif : elle ne change pas à la réinscription.
            if key == 'session':
                qs = previously_billed(qs, int(value))
                year_invoices = {str(pk) for pk in qs.values_list('pk', flat=True)}
                direct = direct.filter(Q(ac_session_id=int(value)) | Q(ac_session=None, student__ac_session_id=int(value)))
            else:
                qs = qs.filter(**{field: value})
                payments = payments.filter(**{field: value})
                direct = direct.filter(**{field: value})
    for key, lookup in [('date_from', 'gte'), ('date_to', 'lte')]:
        if request.GET.get(key):
            try:
                value = date.fromisoformat(request.GET[key])
            except ValueError:
                messages.error(request, "Date de rapport invalide.")
                continue
            qs = qs.filter(**{'issue_date__' + lookup: value})
            payments = payments.filter(**{'payment_date__date__' + lookup: value})
            direct = direct.filter(**{'payment_date__' + lookup: value})
            movements = movements.filter(**{'session__session_date__' + lookup: value})

    choices = {
        'overview': 'Factures',
        'by_student': 'Par élève',
        'by_class': 'Par classe',
        'by_invoice_type': 'Par type de frais',
        'by_status': 'Par affectation',
        'by_level': 'Par niveau',
        'aging': 'Retards',
        'by_payment_method': 'Encaissements par mode',
        'cash_flow': 'Mouvements de caisse',
    }
    mode = request.GET.get('report_type', 'overview')
    rows = defaultdict(lambda: [0, Decimal(0), Decimal(0)])
    total = paid = Decimal(0)
    for invoice in balances(qs):
        student = invoice.student
        if mode == 'aging' and not invoice.overdue_amount:
            continue
        label = f"{student.admission_student.name} · {student.registration_number or student.pk}"
        if mode == 'by_student':
            key = label
        elif mode == 'by_class':
            key = str(student.batch) if student.batch else "Sans classe"
        elif mode == 'by_status':
            key = invoice.fee_schedule.get_assignment_status_display() if invoice.fee_schedule else 'Sans tarif'
        elif mode == 'by_level':
            key = invoice.fee_schedule.get_level_display() if invoice.fee_schedule else 'Sans tarif'
        elif mode == 'by_invoice_type':
            key = invoice.get_invoice_type_display()
        elif mode == 'aging':
            days = (timezone.localdate() - invoice.first_due).days
            key = f"{label} · {invoice.invoice_number} · {days} j"
        else:
            key = f"{invoice.invoice_number} · {label}"
        rows[key][0] += 1
        billed = invoice.past_billed if mode == 'aging' else invoice.total_amount
        received = billed - invoice.overdue_amount if mode == 'aging' else invoice.paid_amount
        rows[key][1] += billed
        rows[key][2] += received
        total += billed
        paid += received
    details = [(key, n, billed, received, billed - received) for key, (n, billed, received) in rows.items()]
    received_by = defaultdict(lambda: [0, Decimal(0)])
    for payment in payments.select_related('student').only(
            'payment_method', 'amount', 'allocations_json', 'student__ac_session'):
        amount = payment.amount
        if year_invoices is not None:
            # Un règlement appartient à l'année des factures qu'il couvre, même après une réinscription.
            lines = payment.allocations_json if isinstance(payment.allocations_json, list) else []
            keys = [str(line['invoice_id']) for line in lines if isinstance(line, dict) and 'invoice_id' in line]
            parts = payment_parts(payment, set(keys))
            if parts:
                amount = sum(part for key, part in parts.items() if key in year_invoices)
            elif str(payment.student.ac_session_id) != selected_year:
                amount = 0
        if amount:
            received_by[payment.payment_method][0] += 1
            received_by[payment.payment_method][1] += amount
    # Les versements directs sont des recettes au même titre que les règlements de facture.
    for method, amount in direct.values_list('payment_method', 'amount'):
        received_by[method][0] += 1
        received_by[method][1] += amount
    movements = list(movements.select_related('related_expense'))
    if not space.payroll:
        for movement in movements:
            if movement.related_expense and movement.related_expense.category == 'salaire':
                movement.description = 'Salaire'
    methods = sorted(received_by.items(), key=lambda item: -item[1][1])
    return render(
        request,
        'school_modules/finance_reports.html',
        {
            'sessions': sessions,
            'classes': classes,
            'choices': choices,
            'mode': mode,
            'details': details,
            'billed': total,
            'received': paid,
            'outstanding': total - paid,
            'rate': paid * 100 / total if total else 0,
            'methods': [
                (
                    {**dict(TuitionPayment.PAYMENT_METHOD_CHOICES),
                     **dict(PaymentAllocation.PAYMENT_METHOD_CHOICES)}.get(method, method), count, amount,
                )
                for method, (count, amount) in methods
            ],
            'movements': movements,
            'methods_total': sum(row[1] for row in received_by.values()),
        },
    )


@finance_required
@transaction.atomic
def payment_refund_create(request, pk):
    """Initier un remboursement."""
    if not request.space.management:
        raise PermissionDenied
    payment = get_object_or_404(
        PaymentAllocation.objects.select_for_update(),
        student__in=school_students(request.space),
        pk=pk,
        transaction_status='completed',
    )

    if request.method == 'POST':
        form = RefundForm(request.POST)
        if form.is_valid():
            refund = form.save(commit=False)
            if refund.amount != payment.amount:
                form.add_error('amount', "Seul un remboursement intégral est possible.")
                return render(
                    request, 'school_modules/payment_refund_form.html', {'payment': payment, 'form': form}
                )
            refund.payment = payment
            refund.processed_by = request.user
            refund.save()

            # Mettre à jour le statut du paiement
            from django_school_management.financial_documents.services import cancel_receipts

            payment.transaction_status = 'refunded'
            payment.save()
            cancel_receipts(payment, request.space.school, request)
            if not cash_out(payment, request.space.school, request.user):
                messages.warning(request, 'Ce versement est encore en caisse. Enregistrez sa sortie depuis la caisse '
                                          'qui rend l’argent.')
            if hasattr(payment, 'online_payment'):
                messages.warning(request, 'Paiement en ligne : l’argent se rend depuis votre espace CinetPay. '
                                          'L’application ne déclenche aucun remboursement.')
            ids = [int(line['invoice_id']) for line in payment.allocations_json or []
                   if isinstance(line, dict) and str(line.get('invoice_id', '')).isdecimal()]
            # Une facture annulée ne redevient pas exigible à cause d'un remboursement.
            for invoice in request.space.invoices.select_related(None).select_for_update().filter(
                pk__in=ids, status__in=(*PAYABLE, 'paid'),
            ):
                invoice.status = 'partially_paid' if invoice.paid_amount else 'issued'
                invoice.save(update_fields=['status', 'modified'])
            PaymentAuditLog.objects.create(
                payment=payment,
                performed_by=request.user,
                action='refund',
                old_value={'status': 'completed'},
                new_value={'amount': str(refund.amount)},
            )

            messages.success(request, f"Remboursement de {refund.amount} FCFA enregistré.")
            return redirect('school_modules:payment_audit_trail', pk=pk)
    else:
        form = RefundForm(initial={'amount': payment.amount})

    return render(
        request,
        'school_modules/payment_refund_form.html',
        {
            'form': form,
            'payment': payment,
        },
    )


@finance_required
@require_GET
@never_cache
@transaction.atomic
def payment_receipt_pdf(request, pk):
    from django_school_management.financial_documents.views import receipt_response

    payment = get_object_or_404(
        PaymentAllocation, student__admission_student__choosen_department__institute=request.space.school,
        pk=pk, transaction_status='completed',
    )
    return receipt_response(request, payment)


@finance_required
@transaction.atomic
def payment_audit_trail(request, pk):
    """Historique d'audit d'un paiement."""
    payment = get_object_or_404(
        PaymentAllocation.objects.select_for_update(), student__in=school_students(request.space), pk=pk
    )
    audits = payment.audit_logs.order_by('-performed_at')

    return render(
        request,
        'school_modules/payment_audit_trail.html',
        {
            'payment': payment,
            'audits': audits,
        },
    )
