"""
Services métier du module Documents Financiers (ÉCOLE PRO AFRICA).
Gère l'isolation multi-établissements, les snapshots immuables, la numérotation,
la génération PDF (individuelle, collective, 2xA5 sur A4), la liaison comptabilité/paie,
l'envoi numérique et la journalisation d'audit.
"""

from decimal import Decimal
from urllib.parse import quote

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Q, Sum
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from django.core.exceptions import PermissionDenied
from django_school_management.school_modules.workspace import workspace
from django_school_management.school_modules.fee_rules import level_code, student_terms
from django_school_management.school_modules.models import (
    FeeConfig,
    FeeInstallment,
    FeeInvoice,
    FeeReduction,
    PreviousYearBalance,
    PaymentAllocation,
    SchoolExpense,
    TuitionPayment,
)

from .models import (
    DOC_TYPE_PAYSLIP,
    DOC_TYPE_RECEIPT,
    DocumentSequence,
    FinancialDocumentAuditLog,
    FinancialDocumentTemplate,
    IssuedFinancialDocument,
    PayrollEntry,
)
from .payroll_rules import payroll_breakdown
from .number_to_words import amount_to_fcfa_words, format_fcfa
from .pdf_engine import (
    merge_pdfs,
    render_payslip_pdf,
    render_receipt_pdf,
    render_two_up_a5_on_a4,
)


def resolve_institute(request, *, payroll=False, actions=()):
    """Check actual accounting operations, including PDF issuance via a GET request."""

    space = workspace(request)
    if not space.school or not space.finance or (payroll and not space.payroll):
        raise PermissionDenied
    if {'create', 'edit', 'delete'}.intersection(actions) and space.policy.finance_mode != 'open':
        raise PermissionDenied('Exercice clôturé')
    if space.permissions and any(not getattr(space.permissions, f'can_{action}') for action in actions):
        raise PermissionDenied
    return space.school


def payroll_controls(request):
    """The UI mirrors the same checks used by the financial views."""
    space = workspace(request)
    controls = {
        name: not space.permissions or getattr(space.permissions, f'can_{name}')
        for name in ('create', 'edit', 'delete', 'print', 'export')
    }
    if space.policy.finance_mode != 'open':
        controls.update(create=False, edit=False, delete=False)
    from django_school_management.payroll.rights import capabilities

    caps = capabilities(request) if space.school else ()
    controls['approve'] = controls['edit'] and 'approve' in caps
    controls['pay'] = controls['create'] and controls['edit'] and 'pay_execute' in caps
    return controls


def approval_refusal(request, institute, preparer_id):
    """Motif de refus de validation d'une paie, ou chaîne vide. Mêmes règles que le parcours de paie."""
    from django_school_management.payroll.models import PayrollSettings

    if not payroll_controls(request)['approve']:
        return 'La validation de la paie revient à la direction.'
    if preparer_id == request.user.pk and PayrollSettings.of(institute).dual_control:
        return 'Vous avez préparé ce bulletin. Une autre personne habilitée doit le valider.'
    return ''


def _check_issuance(request, institute, *, payroll):
    if request is not None and resolve_institute(request, payroll=payroll, actions=('create',)) != institute:
        raise PermissionDenied


def extract_client_meta(request):
    if not request:
        return ('', '')
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    ip = xff.split(',')[0].strip() if xff else request.META.get('REMOTE_ADDR', '')
    ua = (request.META.get('HTTP_USER_AGENT') or '')[:255]
    return (ip[:45], ua)


def log_document_action(
    institute,
    action,
    performed_by=None,
    document=None,
    paper_format='',
    is_duplicate=False,
    details='',
    request=None,
):
    ip, ua = extract_client_meta(request)
    return FinancialDocumentAuditLog.objects.create(
        institute=institute,
        document=document,
        action=action,
        performed_by=performed_by if (performed_by and getattr(performed_by, 'is_authenticated', False)) else None,
        paper_format=paper_format or '',
        is_duplicate=bool(is_duplicate),
        details=details or '',
        ip_address=ip,
        user_agent=ua,
    )


def template_to_style_dict(template):
    return {
        'paper_format': template.paper_format,
        'two_up_a5_on_a4': template.two_up_a5_on_a4,
        'primary_color': template.primary_color,
        'secondary_color': template.secondary_color,
        'accent_bg_color': template.accent_bg_color,
        'font_family': template.font_family,
        'border_style': template.border_style,
        'header_subtitle': template.get_effective_subtitle(),
        'footer_legal_note': template.get_effective_footer(),
        'logo_path': template.get_logo_path(),
        'stamp_path': template.get_stamp_path(),
        'signature_path': template.get_signature_path(),
        'optional_fields': template.get_effective_optional_fields(),
    }


def build_verify_url(issued_doc, request=None):
    path = reverse('financial_documents:verify_document', args=[issued_doc.verification_token])
    if request:
        return request.build_absolute_uri(path)
    return path


def _receipt_identity(student, institute, template, doc_number):
    adm = getattr(student, 'admission_student', None)
    ext = getattr(student, 'extended_profile', None)

    student_name = (adm.name if adm else str(student)) or 'Élève'
    internal_matricule = (
        getattr(student, 'registration_number', None)
        or getattr(student, 'roll', None)
        or f"EPA-{student.pk:06d}"
    )
    national_matricule = getattr(adm, 'matricule', '') if adm else ''

    dept = getattr(adm, 'choosen_department', None) if adm else None
    classe_label = (
        f"{ext.niveau_label} {ext.classe_indice}".strip()
        if ext and (ext.niveau_label or ext.classe_indice)
        else (dept.name if dept else '—')
    )
    statut_eleve = 'Affecté' if student_terms(student)[1] == 'assigned' else 'Non Affecté'

    # Parent / payeur
    payer_name = ''
    payer_link = ''
    if ext:
        if ext.correspondant_type == 'MERE':
            payer_name = getattr(adm, 'mothers_name', '') or 'Mère'
            payer_link = 'Mère'
        elif ext.correspondant_type == 'TUTEUR' and ext.nom_tuteur:
            payer_name = ext.nom_tuteur
            payer_link = 'Tuteur'
        else:
            payer_name = getattr(adm, 'fathers_name', '') or 'Père'
            payer_link = 'Père'
    elif adm:
        payer_name = getattr(adm, 'fathers_name', '') or getattr(adm, 'mothers_name', '') or ''
        payer_link = 'Parent'
    payer_info = f"{payer_name} / {payer_link}".strip(' /') or 'Parent / Tuteur'

    recipient_phone = (
        (ext.whatsapp_correspondant if ext else '')
        or getattr(student, 'guardian_mobile', '')
        or (getattr(adm, 'guardian_mobile_number', '') if adm else '')
        or ''
    ).strip()
    recipient_email = (getattr(adm, 'email', '') if adm else '') or ''

    # Année scolaire
    ac_session = getattr(student, 'ac_session', None) or getattr(institute, 'current_session', None)
    academic_year = str(ac_session) if ac_session else f"{timezone.localdate().year}-{timezone.localdate().year + 1}"

    return {
        'document_number': doc_number,
        'school_name': template.get_effective_school_name(),
        'school_address': template.school_address,
        'school_phone': template.school_phone,
        'academic_year': academic_year,
        'student_name': student_name,
        'student_matricule': str(internal_matricule),
        'student_national_matricule': str(national_matricule),
        'student_class': classe_label,
        'student_status': statut_eleve,
        'payer_info': payer_info,
        'recipient_phone': recipient_phone,
        'recipient_email': recipient_email,
    }


def build_receipt_snapshot(tuition_payment, institute, template, doc_number):
    student = tuition_payment.student
    identity = _receipt_identity(student, institute, template, doc_number)
    configs = FeeConfig.objects.filter(
        department__institute=institute,
        department=student.admission_student.choosen_department,
        statut=identity['student_status'],
    ).filter(Q(ac_session=student.ac_session) | Q(ac_session=None)).order_by('-modified')
    # Chaque reçu porte sur une seule année. Un montant sans année appartient à l'année en cours de l'élève.
    year = tuition_payment.ac_session_id or student.ac_session_id
    past = year != student.ac_session_id
    in_year = Q(ac_session=year) if past else Q(ac_session=year) | Q(ac_session=None)
    level, _ = student_terms(student)
    prices = {}
    for config in configs:
        key = (config.ac_session_id, level_code(config.niveau_label) if config.niveau_label else '')
        prices.setdefault(key, config)
    keys = ((year, name) for year in (student.ac_session_id, None) for name in (level, ''))
    fee_cfg = next((prices[key] for key in keys if key in prices), None)
    droit_ins_du = Decimal(fee_cfg.droit_inscription) if fee_cfg else Decimal(0)
    scolarite_du = Decimal(fee_cfg.scolarite_annuelle) if fee_cfg and identity['student_status'] == 'Non Affecté' else Decimal(0)
    autres_du = Decimal(fee_cfg.autres_frais) if fee_cfg else Decimal(0)

    # Réductions actives
    red_ins = FeeReduction.objects.filter(
        in_year, student=student, is_active=True, reduction_type='inscription'
    ).aggregate(s=Sum('amount'))['s'] or Decimal(0)
    red_scol = FeeReduction.objects.filter(
        in_year, student=student, is_active=True, reduction_type='scolarite'
    ).aggregate(s=Sum('amount'))['s'] or Decimal(0)

    droit_ins_du = max(Decimal(0), droit_ins_du - red_ins)
    scolarite_du = max(Decimal(0), scolarite_du - red_scol)

    # Un reçu demandé plus tard conserve le cumul à la date du versement.
    payments = TuitionPayment.objects.filter(in_year, student=student, is_deleted=False).filter(
        Q(payment_date__lt=tuition_payment.payment_date)
        | Q(payment_date=tuition_payment.payment_date, pk__lte=tuition_payment.pk)
    )
    cumulative = dict(payments.order_by().values('payment_type').annotate(
        total=Sum('amount')).values_list('payment_type', 'total'))
    paid_ins = cumulative.get('inscription', Decimal(0))
    paid_scol = cumulative.get('scolarite', Decimal(0))
    paid_autres = cumulative.get('autres', Decimal(0))

    fee_lines = []
    if past:
        # La classe a changé : le dû est celui conservé à la réinscription, jamais le tarif actuel.
        identity['academic_year'] = str(tuition_payment.ac_session)
        droit_ins_du = scolarite_du = autres_du = paid_ins = paid_scol = paid_autres = Decimal(0)
        saved = PreviousYearBalance.objects.filter(institute=institute, student=student, ac_session=year).first()
        if saved:
            due, paid = saved.due - saved.reduction, sum(cumulative.values())
            identity['student_class'] = saved.classroom or identity['student_class']
            fee_lines.append({
                'label': f'Reliquat {tuition_payment.ac_session}', 'due': int(due), 'paid': int(paid),
                'balance': int(max(Decimal(0), due - paid)),
            })
    if droit_ins_du > 0 or paid_ins > 0:
        fee_lines.append({
            'label': "Droit d'inscription",
            'due': int(droit_ins_du),
            'paid': int(paid_ins),
            'balance': int(max(Decimal(0), droit_ins_du - paid_ins)),
        })
    if scolarite_du > 0 or paid_scol > 0:
        fee_lines.append({
            'label': 'Scolarité',
            'due': int(scolarite_du),
            'paid': int(paid_scol),
            'balance': int(max(Decimal(0), scolarite_du - paid_scol)),
        })
    if autres_du > 0 or paid_autres > 0:
        fee_lines.append({
            'label': 'Autres frais',
            'due': int(autres_du),
            'paid': int(paid_autres),
            'balance': int(max(Decimal(0), autres_du - paid_autres)),
        })
    if not fee_lines:
        fee_lines.append({
            'label': tuition_payment.get_payment_type_display(),
            'due': int(tuition_payment.amount),
            'paid': int(tuition_payment.amount),
            'balance': 0,
        })

    total_due = sum(line['due'] for line in fee_lines)
    remaining_balance = sum(line['balance'] for line in fee_lines)

    # Prochaine échéance depuis FeeInstallment si existante
    next_inst = (
        FeeInstallment.objects.filter(
            invoice__student=student, invoice__institute=institute, status__in=('pending', 'overdue')
        )
        .order_by('due_date')
        .first()
    )
    next_due_str = next_inst.due_date.strftime('%d/%m/%Y') if next_inst else ('Soldé' if remaining_balance == 0 else 'À préciser')

    cashier = tuition_payment.recorded_by
    cashier_name = (
        (cashier.get_full_name() or cashier.username) if cashier else 'Caissier'
    )

    dt_ref = tuition_payment.created or timezone.now()
    pay_dt_str = f"{tuition_payment.payment_date.strftime('%d/%m/%Y')} - {timezone.localtime(dt_ref).strftime('%H:%M')}"

    amount_paid = int(tuition_payment.amount or 0)
    return {
        **identity,
        'payment_datetime': pay_dt_str,
        'fee_lines': fee_lines,
        'payment_type_label': tuition_payment.get_payment_type_display(),
        'total_due': total_due,
        'amount_paid': amount_paid,
        'remaining_balance': remaining_balance,
        'amount_in_words': amount_to_fcfa_words(amount_paid),
        'payment_method': tuition_payment.get_payment_method_display(),
        'payment_reference': tuition_payment.receipt_number,
        'next_due_date': next_due_str,
        'cashier_name': cashier_name,
        'observations': tuition_payment.note or (
            'Paiement partiel de la scolarité.' if remaining_balance > 0 else 'Règlement soldé.'
        ),
    }


def allocation_lines(payment, institute):
    """Valide la totalité de la ventilation avant de divulguer des informations de facture."""
    amounts = {}
    try:
        for line in payment.allocations_json:
            invoice_id, amount = int(line['invoice_id']), Decimal(str(line['amount']))
            if not 0 < invoice_id < 2**63 or not amount.is_finite() or amount <= 0 or amount % 1:
                raise Http404
            amounts[invoice_id] = amounts.get(invoice_id, 0) + amount
    except (KeyError, ArithmeticError, TypeError, ValueError):
        raise Http404
    invoices = FeeInvoice.objects.filter(
        institute=institute, student=payment.student, pk__in=amounts,
        status__in=('issued', 'partially_paid', 'paid'),
    ).order_by('pk')
    if not amounts or sum(amounts.values()) != payment.amount or len(invoices) != len(amounts):
        raise Http404
    return [(invoice, amounts[invoice.pk]) for invoice in invoices]


def _allocation_snapshot(payment, institute, template, doc_number, lines):
    identity = _receipt_identity(payment.student, institute, template, doc_number)
    # Un reçu émis tardivement ne doit pas incorporer les encaissements postérieurs.
    previous = PaymentAllocation.objects.filter(
        student=payment.student, transaction_status='completed',
    ).filter(Q(payment_date__lt=payment.payment_date) |
             Q(payment_date=payment.payment_date, pk__lt=payment.pk))
    from django_school_management.school_modules.billing import PAYABLE, payment_parts
    eligible = {str(pk) for pk in FeeInvoice.objects.filter(
        institute=institute, student=payment.student, status__in=(*PAYABLE, 'paid'),
    ).values_list('pk', flat=True)}
    prior = {}
    for earlier in previous.only('allocations_json', 'amount').iterator():
        for key, value in payment_parts(earlier, eligible).items():
            prior[key] = prior.get(key, 0) + value
    fees, dates = [], []
    for invoice, amount in lines:
        due = invoice.total_amount - prior.get(str(invoice.pk), 0)
        if due < amount or due % 1:
            raise Http404
        if due > amount:
            dates.append(invoice.due_date)
        fees.append({
            'invoice': invoice.invoice_number,
            'label': f"{invoice.get_invoice_type_display()} · {invoice.invoice_number}",
            'due': int(due), 'paid': int(amount), 'balance': int(due - amount),
        })
    cashier = payment.processed_by
    return {
        **identity,
        'payment_datetime': timezone.localtime(payment.payment_date).strftime('%d/%m/%Y - %H:%M'),
        'fee_lines': fees,
        'payment_type_label': fees[0]['label'] if len(fees) == 1 else 'Frais scolaires',
        'total_due': sum(line['due'] for line in fees),
        'amount_paid': int(payment.amount),
        'remaining_balance': sum(line['balance'] for line in fees),
        'amount_in_words': amount_to_fcfa_words(int(payment.amount)),
        'payment_method': payment.get_payment_method_display(),
        'payment_reference': payment.receipt_number,
        'next_due_date': min(dates).strftime('%d/%m/%Y') if dates else 'Soldé',
        'cashier_name': (cashier.get_full_name() or cashier.username) if cashier else '—',
        'observations': f"Référence du versement · {payment.transaction_reference}",
    }


def _payroll_bases(snapshot):
    """Figer les assiettes seulement si elles expliquent les retenues enregistrées."""
    fields = ('base_salary', 'primes', 'indemnites', 'overtime_amount', 'benefits_in_kind',
              'salary_advance', 'other_deductions')
    details = payroll_breakdown(**{k: Decimal(snapshot[k]) for k in fields})
    if snapshot['cnps_employee'] == details['cnps_employee']:
        rate = (details['cnps_rate'] * 100).normalize()
        snapshot.update(cnps_base=int(details['cnps_base']), cnps_rate_label=f'{rate:f}'.replace('.', ',')+' %')
    if snapshot['its_tax'] == details['its_tax']:
        snapshot.update(taxable_salary=int(details['taxable_salary']), its_rate_label='Progressif')
    if snapshot['benefits_in_kind'] and snapshot['net_to_pay'] == (
            snapshot['gross_salary'] - snapshot['total_deductions'] - snapshot['benefits_in_kind']):
        snapshot['in_kind_offset'] = snapshot['benefits_in_kind']
    return snapshot


def build_payslip_snapshot(payroll_entry, institute, template, doc_number):
    """Construit le snapshot réglementaire et financier complet d'un bulletin de paie."""
    observations = payroll_entry.observations or ''
    reference = ''
    if observations.startswith('Versement social : '):
        reference, _, observations = observations.partition('\n')
    snapshot = {
        'document_number': doc_number,
        'employer_name': template.get_effective_school_name(),
        'employer_address': template.school_address,
        'employer_cnps': template.cnps_employer_number or 'À renseigner',
        'employer_tax_number': template.tax_number or 'À renseigner',
        'employee_name': payroll_entry.employee_name,
        'employee_matricule': payroll_entry.employee_matricule or 'À renseigner',
        'employee_cnps': payroll_entry.employee_cnps or 'À renseigner',
        'employee_address': payroll_entry.employee_address or '',
        'job_title': payroll_entry.job_title,
        'professional_category': payroll_entry.professional_category,
        'period_label': payroll_entry.period_label,
        'payment_date': payroll_entry.payment_date.strftime('%d/%m/%Y'),
        'payment_method': payroll_entry.get_payment_method_display(),
        'payment_reference': payroll_entry.payment_reference or '',
        'base_qty_label': payroll_entry.base_qty_label,
        'base_salary': int(payroll_entry.base_salary or 0),
        'primes': int(payroll_entry.primes or 0),
        'indemnites': int(payroll_entry.indemnites or 0),
        'overtime_hours': payroll_entry.overtime_hours or '0 h',
        'overtime_amount': int(payroll_entry.overtime_amount or 0),
        'benefits_in_kind': int(payroll_entry.benefits_in_kind or 0),
        'gross_salary': int(payroll_entry.gross_salary or 0),
        'cnps_employee': int(payroll_entry.cnps_employee or 0),
        'its_tax': int(payroll_entry.its_tax or 0),
        'cmu_employee': int(payroll_entry.cmu_employee or 0),
        'salary_advance': int(payroll_entry.salary_advance or 0),
        'other_deductions': int(payroll_entry.other_deductions or 0),
        'total_deductions': int(payroll_entry.total_deductions or 0),
        'net_to_pay': int(payroll_entry.net_to_pay or 0),
        'net_in_words': amount_to_fcfa_words(payroll_entry.net_to_pay or 0),
        'cnps_employer': int(payroll_entry.cnps_employer or 0),
        'other_employer_charges': int(payroll_entry.other_employer_charges or 0),
        'total_employer_charges': int(payroll_entry.total_employer_charges or 0),
        'employer_total_cost': int(payroll_entry.employer_total_cost or 0),
        'observations': observations,
        'social_reference': reference,
    }
    detail = payroll_entry.engine_detail
    if not detail:
        return _payroll_bases(snapshot)
    snapshot['lines'] = [{k: line[k] for k in ('label', 'base', 'rate', 'gain', 'deduction', 'employer')}
                         for line in detail['lines']]
    if snapshot['benefits_in_kind']:
        snapshot['in_kind_offset'] = snapshot['benefits_in_kind']
    snapshot['scales'] = [f"{s['code']} v{s['version']}" for s in detail['scales']]
    return snapshot


def build_sample_snapshot(doc_type, institute, template):
    """Aperçu de mise en page. La marque `specimen` impose le filigrane et interdit l'émission."""
    if doc_type == DOC_TYPE_PAYSLIP:
        base_salary = Decimal('220000')
        primes = Decimal('20000')
        indemnites = Decimal('10000')
        details = payroll_breakdown(base_salary, primes, indemnites, salary_advance=Decimal('10000'))
        # Hypothèses de démonstration uniquement : retraite, prestations et AT à 2 %.
        employer = 19250 + 5425
        other = 1500
        return _payroll_bases({
            'specimen': True,
            'document_number': 'SPÉCIMEN',
            'employer_name': template.get_effective_school_name(),
            'employer_address': template.school_address or '',
            'employer_cnps': template.cnps_employer_number or 'À renseigner',
            'employer_tax_number': template.tax_number or 'À renseigner',
            'employee_name': 'NOM Prénoms (exemple)',
            'employee_matricule': 'EXEMPLE',
            'employee_cnps': 'EXEMPLE',
            'employee_address': 'Adresse du salarié',
            'job_title': 'Fonction',
            'professional_category': 'Catégorie',
            'period_label': 'Mois (exemple)',
            'payment_date': 'JJ/MM/AAAA',
            'payment_method': 'Virement',
            'payment_reference': 'EXEMPLE',
            'base_qty_label': '1 mois',
            'base_salary': int(base_salary),
            'primes': int(primes),
            'indemnites': int(indemnites),
            'overtime_hours': '0 h',
            'overtime_amount': 0,
            'benefits_in_kind': 0,
            'gross_salary': int(details['gross_salary']),
            'cnps_employee': int(details['cnps_employee']),
            'its_tax': int(details['its_tax']),
            'cmu_employee': int(details['cmu_employee']),
            'salary_advance': 10000,
            'other_deductions': 0,
            'total_deductions': int(details['total_deductions']),
            'net_to_pay': int(details['net_to_pay']),
            'net_in_words': amount_to_fcfa_words(int(details['net_to_pay'])),
            'cnps_employer': employer,
            'other_employer_charges': other,
            'total_employer_charges': employer + other,
            'employer_total_cost': int(details['gross_salary']) + employer + other,
            'observations': 'Simulation fictive • ITS à une part • CMU individuelle • Charges patronales indicatives.',
        })
    return {
        'specimen': True,
        'document_number': 'SPÉCIMEN',
        'school_name': template.get_effective_school_name(),
        'school_address': template.school_address or '',
        'school_phone': template.school_phone or '',
        'academic_year': 'AAAA-AAAA',
        'payment_datetime': 'JJ/MM/AAAA',
        'student_name': 'NOM Prénoms (exemple)',
        'student_matricule': 'EXEMPLE',
        'student_national_matricule': '',
        'student_class': 'Classe',
        'student_status': 'Statut',
        'payer_info': 'Nom du payeur',
        'fee_lines': [
            {'label': 'Inscription', 'due': 25000, 'paid': 25000, 'balance': 0},
            {'label': 'Scolarité', 'due': 150000, 'paid': 50000, 'balance': 100000},
        ],
        'payment_type_label': 'Scolarité',
        'total_due': 175000,
        'amount_paid': 75000,
        'remaining_balance': 100000,
        'amount_in_words': amount_to_fcfa_words(75000),
        'payment_method': 'Espèces',
        'payment_reference': 'EXEMPLE',
        'next_due_date': 'JJ/MM/AAAA',
        'cashier_name': 'Nom du caissier',
        'observations': 'Exemple sans valeur.',
    }


@transaction.atomic
def issue_receipt_document(tuition_payment, institute, user, template=None, request=None):
    """Émet (ou récupère si déjà émis) le document officiel immuable d'un reçu de paiement."""
    allocation = isinstance(tuition_payment, PaymentAllocation)
    model = PaymentAllocation if allocation else TuitionPayment
    status = {'transaction_status': 'completed'} if allocation else {'is_deleted': False}
    payment = model.objects.select_for_update().filter(
        pk=tuition_payment.pk, student__admission_student__choosen_department__institute=institute, **status,
    ).first()
    if not payment:
        raise Http404
    if template and template.institute_id != institute.pk:
        raise PermissionDenied
    if allocation:
        lines = allocation_lines(payment, institute)
    source = {'payment_allocation': payment} if allocation else {'tuition_payment': payment}
    existing = IssuedFinancialDocument.objects.select_for_update().filter(
        institute=institute, doc_type=DOC_TYPE_RECEIPT, **source,
    ).first()
    if existing and (existing.status != IssuedFinancialDocument.STATUS_ISSUED or not existing.verify_integrity()):
        raise Http404
    if existing:
        return existing

    _check_issuance(request, institute, payroll=False)
    template = template or FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_RECEIPT)
    doc_number = DocumentSequence.next_document_number(
        institute=institute,
        doc_type=DOC_TYPE_RECEIPT,
        prefix=template.number_prefix,
        ref_date=payment.payment_date,
    )
    if allocation:
        snapshot = _allocation_snapshot(payment, institute, template, doc_number, lines)
    else:
        snapshot = build_receipt_snapshot(payment, institute, template, doc_number)

    issued = IssuedFinancialDocument.objects.create(
        institute=institute,
        doc_type=DOC_TYPE_RECEIPT,
        document_number=doc_number,
        template=template,
        **source,
        amount_total=payment.amount,
        recipient_name=snapshot['student_name'],
        recipient_email=snapshot.get('recipient_email', ''),
        recipient_phone=snapshot.get('recipient_phone', ''),
        snapshot_data=snapshot,
        issued_by=user if (user and user.is_authenticated) else None,
        is_locked=True,
    )

    # Le registre conserve les données figées. Le PDF est rendu à la demande
    # après authentification, sans copie sous un chemin public de MEDIA_ROOT.
    log_document_action(
        institute=institute,
        action='generate',
        performed_by=user,
        document=issued,
        paper_format=template.paper_format,
        details=f"Émission officielle du reçu {doc_number} pour {snapshot['student_name']} ({format_fcfa(issued.amount_total, True)}).",
        request=request,
    )
    return issued


def cancel_receipts(payment, institute, request):
    for doc in payment.issued_financial_documents.filter(
        institute=institute, doc_type=DOC_TYPE_RECEIPT, status=IssuedFinancialDocument.STATUS_ISSUED,
    ):
        doc.status = IssuedFinancialDocument.STATUS_CANCELLED
        doc.save(update_fields=['status'])
        log_document_action(
            institute, 'cancel', request.user, document=doc, request=request,
            details=f"Annulation du reçu associé au versement {payment.receipt_number}.",
        )


@transaction.atomic
def validate_and_issue_payslip(payroll_entry, institute, user, template=None, request=None, record_expense=True):
    """
    Valide et verrouille une fiche de paie, enregistre facultativement la dépense salaire
    en comptabilité (SchoolExpense), puis émet le bulletin de paie PDF officiel immuable.
    """
    if payroll_entry.institute_id != institute.pk:
        raise PermissionDenied
    # Une consultation ne peut pas réémettre un bulletin annulé.
    prior = IssuedFinancialDocument.objects.filter(
        institute=institute, doc_type=DOC_TYPE_PAYSLIP, payroll_entry=payroll_entry,
    )
    if payroll_entry.status == PayrollEntry.STATUS_CANCELLED or (
            prior.exists() and not prior.filter(status=IssuedFinancialDocument.STATUS_ISSUED).exists()):
        raise Http404
    if request is not None and (not payroll_entry.is_locked or (record_expense and not payroll_entry.linked_expense_id)):
        actions = ('edit', 'create') if record_expense else ('edit',)
        if resolve_institute(request, payroll=True, actions=actions) != institute:
            raise PermissionDenied
    if not payroll_entry.is_locked:
        payroll_entry.status = PayrollEntry.STATUS_VALIDATED
        payroll_entry.is_locked = True
        payroll_entry.validated_by = user if (user and user.is_authenticated) else None
        payroll_entry.validated_at = timezone.now()
        payroll_entry.save()

        log_document_action(
            institute=institute,
            action='lock',
            performed_by=user,
            details=f"Validation et verrouillage de la fiche de paie #{payroll_entry.pk} ({payroll_entry.employee_name} — {payroll_entry.period_label}).",
            request=request,
        )

    # Intégration automatique avec le module Comptabilité (Dépenses salaires)
    if record_expense and not payroll_entry.linked_expense_id:
        expense = SchoolExpense.objects.create(
            institute=institute, category='salaire',
            label=f"Salaire {payroll_entry.period_label} — {payroll_entry.employee_name}",
            beneficiary=payroll_entry.employee_name,
            amount=payroll_entry.net_to_pay,
            expense_date=payroll_entry.payment_date,
            note=f"Généré automatiquement depuis le module Paie ({payroll_entry.get_payment_method_display()}).",
            recorded_by=user if (user and user.is_authenticated) else None,
        )
        PayrollEntry.objects.filter(pk=payroll_entry.pk).update(
            linked_expense=expense, status=PayrollEntry.STATUS_PAID
        )
        payroll_entry.linked_expense = expense
        payroll_entry.status = PayrollEntry.STATUS_PAID

    existing = IssuedFinancialDocument.objects.filter(
        institute=institute,
        doc_type=DOC_TYPE_PAYSLIP,
        payroll_entry=payroll_entry,
        status=IssuedFinancialDocument.STATUS_ISSUED,
    ).first()
    if existing:
        return existing

    _check_issuance(request, institute, payroll=True)
    template = template or FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_PAYSLIP)
    doc_number = DocumentSequence.next_document_number(
        institute=institute,
        doc_type=DOC_TYPE_PAYSLIP,
        prefix=template.number_prefix,
        ref_date=payroll_entry.payment_date,
    )
    snapshot = build_payslip_snapshot(payroll_entry, institute, template, doc_number)

    issued = IssuedFinancialDocument.objects.create(
        institute=institute,
        doc_type=DOC_TYPE_PAYSLIP,
        document_number=doc_number,
        template=template,
        payroll_entry=payroll_entry,
        amount_total=payroll_entry.net_to_pay or 0,
        recipient_name=payroll_entry.employee_name,
        recipient_email=payroll_entry.employee_email or '',
        recipient_phone=payroll_entry.employee_phone or '',
        snapshot_data=snapshot,
        issued_by=user if (user and user.is_authenticated) else None,
        is_locked=True,
    )

    # The signed payroll snapshot is the archive. Render it on authenticated requests
    # instead of placing a salary document in the public media directory.
    log_document_action(
        institute=institute,
        action='generate',
        performed_by=user,
        document=issued,
        paper_format=template.paper_format,
        details=f"Émission du bulletin de paie {doc_number} pour {payroll_entry.employee_name} ({payroll_entry.period_label}).",
        request=request,
    )
    return issued


def render_issued_document_pdf(issued_doc, request=None, paper_format=None, two_up=False, mark_print=True):
    """
    Génère le PDF d'un document émis en utilisant ses données financières immuables (snapshot_data),
    gère automatiquement ORIGINAL vs DUPLICATA vs ANNULÉ, et journalise l'action.
    """
    institute = issued_doc.institute
    if issued_doc.status == IssuedFinancialDocument.STATUS_ISSUED and not issued_doc.verify_integrity():
        raise Http404
    if issued_doc.doc_type == DOC_TYPE_RECEIPT and issued_doc.status == IssuedFinancialDocument.STATUS_ISSUED:
        if issued_doc.tuition_payment_id and issued_doc.tuition_payment.is_deleted:
            raise Http404
        if issued_doc.payment_allocation_id and issued_doc.payment_allocation.transaction_status != 'completed':
            raise Http404
    template = issued_doc.template or FinancialDocumentTemplate.get_or_create_default(
        institute, issued_doc.doc_type, persist=False
    )
    style = template_to_style_dict(template)
    fmt = paper_format or template.paper_format
    verify_url = build_verify_url(issued_doc, request)

    if issued_doc.status == IssuedFinancialDocument.STATUS_CANCELLED:
        badge = 'ANNULÉ'
        is_dup = False
    elif issued_doc.is_original_printed:
        badge = 'DUPLICATA'
        is_dup = True
    else:
        badge = 'ORIGINAL'
        is_dup = False

    if issued_doc.doc_type == DOC_TYPE_PAYSLIP:
        pdf_bytes = render_payslip_pdf(
            issued_doc.snapshot_data, style, paper_format=fmt,
            badge_text=badge, verify_url=verify_url,
        )
    else:
        pdf_bytes = render_receipt_pdf(
            issued_doc.snapshot_data, style, paper_format=fmt,
            badge_text=badge, verify_url=verify_url,
            two_up_a5_on_a4=two_up,
        )

    user = getattr(request, 'user', None)
    if mark_print:
        if not issued_doc.is_original_printed:
            issued_doc.is_original_printed = True
            action = 'print_original'
        else:
            action = 'print_duplicate'
        issued_doc.print_count += 1
        issued_doc.download_count += 1
        issued_doc.save(update_fields=['is_original_printed', 'print_count', 'download_count'])
    else:
        action = 'download'
        issued_doc.download_count += 1
        issued_doc.save(update_fields=['download_count'])

    log_document_action(
        institute=institute,
        action=action,
        performed_by=user,
        document=issued_doc,
        paper_format='2xA5_A4' if two_up else fmt,
        is_duplicate=is_dup,
        details=f"Sortie PDF ({badge}) — format {'2×A5 sur A4' if two_up else fmt}.",
        request=request,
    )
    return pdf_bytes


def render_collective_receipts_pdf(issued_docs, institute, request=None, paper_format=None, two_up=False):
    """Génère un PDF collectif pour plusieurs reçus (standard ou 2 reçus A5 par page A4)."""
    template = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_RECEIPT, persist=False)
    style = template_to_style_dict(template)
    fmt = paper_format or template.paper_format

    if two_up:
        items = []
        for doc in issued_docs:
            badge = 'ANNULÉ' if doc.status == 'cancelled' else ('DUPLICATA' if doc.is_original_printed else 'ORIGINAL')
            items.append((doc.snapshot_data, badge, build_verify_url(doc, request)))
            doc.is_original_printed = True
            doc.print_count += 1
            doc.save(update_fields=['is_original_printed', 'print_count'])
        pdf_bytes = render_two_up_a5_on_a4(items, style)
    else:
        blobs = [
            render_issued_document_pdf(doc, request=request, paper_format=fmt, two_up=False, mark_print=True)
            for doc in issued_docs
        ]
        pdf_bytes = merge_pdfs(blobs)

    log_document_action(
        institute=institute,
        action='bulk_generate',
        performed_by=getattr(request, 'user', None),
        paper_format='2xA5_A4' if two_up else fmt,
        details=f"Génération collective de {len(issued_docs)} reçu(s) de paiement.",
        request=request,
    )
    return pdf_bytes


def render_collective_payslips_pdf(issued_docs, institute, request=None, paper_format=None):
    """Génère un PDF collectif pour un lot de bulletins de paie."""
    template = FinancialDocumentTemplate.get_or_create_default(institute, DOC_TYPE_PAYSLIP, persist=False)
    fmt = paper_format or template.paper_format
    blobs = [
        render_issued_document_pdf(doc, request=request, paper_format=fmt, mark_print=True)
        for doc in issued_docs
    ]
    pdf_bytes = merge_pdfs(blobs)
    log_document_action(
        institute=institute,
        action='bulk_generate',
        performed_by=getattr(request, 'user', None),
        paper_format=fmt,
        details=f"Génération collective de {len(issued_docs)} bulletin(s) de paie.",
        request=request,
    )
    return pdf_bytes


def send_document_by_email(issued_doc, recipient_email, request=None):
    """Envoie le PDF officiel par email sécurisé (parent ou employé) avec journalisation."""
    pdf_bytes = render_issued_document_pdf(issued_doc, request=request, mark_print=False)
    verify_url = build_verify_url(issued_doc, request)
    school_name = issued_doc.snapshot_data.get('school_name') or issued_doc.snapshot_data.get('employer_name') or issued_doc.institute.name

    if issued_doc.doc_type == DOC_TYPE_PAYSLIP:
        period = issued_doc.snapshot_data.get('period_label', '')
        subject = f"[{school_name}] Bulletin de paie — {period} ({issued_doc.document_number})"
        body = (
            f"Bonjour {issued_doc.recipient_name},\n\n"
            f"Veuillez trouver ci-joint votre bulletin de paie confidentiel pour la période {period}.\n"
            f"Référence : {issued_doc.document_number}\n"
            f"Vérification d'authenticité : {verify_url}\n\n"
            f"Cordialement,\n{school_name} — ÉCOLE PRO AFRICA"
        )
    else:
        subject = f"[{school_name}] Reçu de paiement n° {issued_doc.document_number}"
        body = (
            f"Bonjour,\n\n"
            f"Veuillez trouver ci-joint le reçu officiel de paiement des frais scolaires pour {issued_doc.recipient_name}.\n"
            f"Montant encaissé : {format_fcfa(issued_doc.amount_total, True)}\n"
            f"Numéro de reçu : {issued_doc.document_number}\n"
            f"Vérification d'authenticité : {verify_url}\n\n"
            f"Cordialement,\n{school_name} — ÉCOLE PRO AFRICA"
        )

    email = EmailMessage(
        subject=subject,
        body=body,
        from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@ecoleproafrica.ci'),
        to=[recipient_email],
    )
    email.attach(f"{issued_doc.document_number}.pdf", pdf_bytes, 'application/pdf')
    email.send(fail_silently=False)

    issued_doc.sent_at = timezone.now()
    issued_doc.sent_channel = 'email'
    issued_doc.recipient_email = recipient_email
    issued_doc.save(update_fields=['sent_at', 'sent_channel', 'recipient_email'])

    log_document_action(
        institute=issued_doc.institute,
        action='send_email',
        performed_by=getattr(request, 'user', None),
        document=issued_doc,
        details=f"Envoi sécurisé par email à {recipient_email}.",
        request=request,
    )


def build_whatsapp_share_url(issued_doc, request=None):
    """Génère un lien WhatsApp pré-rempli pour transmettre le reçu numérique au parent."""
    verify_url = build_verify_url(issued_doc, request)
    school_name = issued_doc.snapshot_data.get('school_name') or issued_doc.institute.name
    msg = (
        f"{school_name} — Reçu de paiement {issued_doc.document_number}\n"
        f"Élève : {issued_doc.recipient_name}\n"
        f"Montant encaissé : {format_fcfa(issued_doc.amount_total, True)}\n"
        f"Reste à payer : {format_fcfa(issued_doc.snapshot_data.get('remaining_balance', 0), True)}\n"
        f"Vérifier l'authenticité : {verify_url}"
    )
    phone = ''.join(ch for ch in (issued_doc.recipient_phone or '') if ch.isdigit())
    if phone and not phone.startswith('225') and len(phone) == 10:
        phone = f"225{phone}"
    base = f"https://wa.me/{phone}" if phone else "https://wa.me/"
    issued_doc.sent_at = timezone.now()
    issued_doc.sent_channel = 'whatsapp'
    issued_doc.save(update_fields=['sent_at', 'sent_channel'])

    log_document_action(
        institute=issued_doc.institute,
        action='send_whatsapp',
        performed_by=getattr(request, 'user', None),
        document=issued_doc,
        details=f"Lien WhatsApp généré pour {phone or 'contact parent'}.",
        request=request,
    )
    return f"{base}?text={quote(msg)}"
