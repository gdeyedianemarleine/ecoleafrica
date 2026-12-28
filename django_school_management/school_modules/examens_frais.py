"""Droits d'examen : CEPE, BEPC, BAC, CAP, BEP, BT et BP. L'école saisit chaque montant."""
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from .billing import balances
from .encaissement import CLOSED, due_date, francs
from .fee_rules import billing_students, is_terminale, previously_billed, student_terms
from .models import DecoExamCandidate, ExamFee, FeeInvoice, FeeSchedule, Filiere
from .niveaux import YEARS, parse
from .paiement_models import EXAMS
from .services import export_tabular_response
from .views_finance import finance_required

NAMES = dict(EXAMS)
STATES = {'': 'Tous', 'a-facturer': 'À facturer', 'impaye': 'Non payé', 'partiel': 'Payé en partie', 'paye': 'Payé'}


def tracks(school):
    """Durée des formations déclarées par l'école : {(diplôme, spécialité): années}."""
    return {(row.diplome, row.sigle.casefold()): row.annees for row in Filiere.objects.filter(institute=school)}


def exam_kind(student, years):
    """Examen de fin de cycle de la classe. Vide si la dernière année n'est pas connue."""
    level = student_terms(student)[0]
    if level in ('CM2', '3eme'):
        return 'cepe' if level == 'CM2' else 'bepc'
    if is_terminale(level):
        return 'bac'
    found = parse(level)
    if found and found.professional:
        final = years.get((found.diploma, found.serie.casefold())) or YEARS.get(found.diploma)
        return found.diploma.lower() if found.year == final else ''
    return ''


def exam_due(school, students, kind):
    """Droit par élève : {pk: {'gross', 'before', 'rest'}}. Le tarif de la classe prime sur le montant commun.

    `before` est l'ancien relevé « droits d'examen payés » de la fiche : déduit du dû, jamais compté en recette.
    """
    if not students:
        return {}
    sessions = {student.ac_session_id for student in students}
    common = dict(ExamFee.objects.filter(institute=school, exam=kind, ac_session__in=sessions)
                  .values_list('ac_session_id', 'amount'))
    rates = {}
    if kind in ('bepc', 'bac'):
        today = timezone.localdate()
        for row in FeeSchedule.objects.filter(
                Q(valid_to=None) | Q(valid_to__gte=today), institute=school, academic_session__in=sessions,
                status='active', valid_from__lte=today).order_by('valid_from', 'pk'):
            amount = getattr(row, kind + '_fee')
            if amount:
                rates[row.academic_session_id, row.level, row.assignment_status, row.batch_id] = amount
    found = {}
    for student in students:
        terms = (student.ac_session_id, *student_terms(student))
        gross = rates.get((*terms, student.batch_id)) or rates.get((*terms, None)) or common.get(student.ac_session_id)
        if gross:
            before = min(gross, getattr(getattr(student, 'extended_profile', None), 'droit_examen_paye', 0))
            found[student.pk] = {'gross': int(gross), 'before': int(before), 'rest': int(gross - before)}
    return found


def candidates(space, kind):
    """Élèves de l'année concernés par cet examen, avec leur droit, leur facture et leur état."""
    years = tracks(space.school)
    students = [s for s in billing_students(space.current_students).order_by('admission_student__name', 'pk')
                if exam_kind(s, years) == kind]
    if not students:
        return []
    dues = exam_due(space.school, students, kind)
    billed, covered = {}, set()
    invoices = previously_billed(space.invoices.filter(student__in=students), space.session.pk).filter(
        invoice_type__in=[kind, 'total']) if space.session else FeeInvoice.objects.none()
    for invoice in balances(invoices):
        if invoice.invoice_type == 'total':
            covered.add(invoice.student_id)
        else:
            billed.setdefault(invoice.student_id, []).append(invoice)
    listed = set(DecoExamCandidate.objects.filter(
        institute=space.school, student__in=students, ac_session=space.session, exam_type=kind.upper(),
    ).values_list('student_id', flat=True)) if kind in ('bepc', 'bac') else set()
    rows = []
    for student in students:
        due, bills = dues.get(student.pk), billed.get(student.pk, [])
        before = int(getattr(getattr(student, 'extended_profile', None), 'droit_examen_paye', 0))
        total, paid = sum(b.total_amount for b in bills), sum(b._allocated for b in bills)
        if bills:
            state = 'paye' if paid >= total else 'partiel' if paid else 'impaye'
        elif student.pk in covered:
            state = 'inclus'
        elif not due:
            state = 'sans-montant'
        else:
            state = 'a-facturer' if due['rest'] else 'paye'
        rows.append(dict(
            student=student, total=int(total) if bills else due['rest'] if due else 0, paid=int(paid), before=before,
            rest=int(max(total - paid, 0)) if bills else due['rest'] if due and state == 'a-facturer' else 0,
            state=state, listed=student.pk in listed, label={
                **STATES, 'inclus': 'Compris dans la facture globale', 'sans-montant': 'Montant à saisir'}[state]))
    return rows


@transaction.atomic
def bill(space, kind, chosen, due):
    """Facturer les candidats choisis une seule fois, même après un double envoi."""
    list(space.current_students.select_related(None).filter(pk__in=chosen).order_by('pk')
         .select_for_update().values_list('pk', flat=True))
    today = timezone.localdate()
    created = FeeInvoice.objects.bulk_create([FeeInvoice(
        institute=space.school, student=row['student'], ac_session_id=row['student'].ac_session_id, invoice_type=kind,
        total_amount=row['rest'], issue_date=today, due_date=due, status='issued', created_by=space.user,
        invoice_number=f'FCT-{today.year}-{uuid4().hex[:14].upper()}',
    ) for row in candidates(space, kind) if row['state'] == 'a-facturer' and row['student'].pk in chosen])
    return len(created)


@finance_required
@never_cache
def droits_examen(request):
    space = request.space
    kind = request.POST.get('examen') or request.GET.get('examen') or ''
    offered = [key for key in NAMES if NAMES[key] in space.offre.examens]
    if kind not in NAMES:
        years = tracks(space.school)
        found = {exam_kind(s, years) for s in billing_students(space.current_students)}
        kind = next((key for key in NAMES if key in found), (offered or ['bepc'])[0])
    can_set = space.role != 'caissiere' and space.can_edit and space.policy.finance_mode == 'open' and space.session
    if request.method == 'POST':
        action = request.POST.get('action')
        try:
            if space.policy.finance_mode != 'open':
                raise ValidationError(CLOSED)
            if action == 'montant':
                if not can_set:
                    raise PermissionDenied
                ExamFee.objects.update_or_create(institute=space.school, ac_session=space.session, exam=kind, defaults=dict(
                    amount=francs(request.POST.get('montant'), 'Droit d’examen'), updated_by=request.user))
                messages.success(request, f'Droit {NAMES[kind]} enregistré. Les factures déjà émises ne changent pas.')
            elif action == 'create_factures':
                if not space.can_collect:
                    raise PermissionDenied
                chosen = {int(pk) for pk in request.POST.getlist('eleve') if pk.isdecimal() and len(pk) < 19}
                if not chosen:
                    raise ValidationError('Cochez au moins un candidat.')
                count = bill(space, kind, chosen, due_date(request.POST.get('due_date')))
                (messages.success if count else messages.info)(
                    request, f'{count} facture(s) émise(s).' if count else 'Ces candidats sont déjà facturés.')
            else:
                raise ValidationError('Action non reconnue. Actualisez la page et recommencez.')
        except ValidationError as error:
            messages.error(request, error.messages[0])
        return redirect(f"{reverse('school_modules:droits_examen')}?examen={kind}")

    rows = candidates(space, kind)
    state = request.GET.get('etat', '')
    shown = [row for row in rows if row['state'] == state] if state in STATES and state else rows
    if 'export' in request.GET:
        return export_tabular_response(
            f'droits-examen-{kind}.xlsx',
            ['Matricule', 'Élève', 'Classe', 'Examen', 'Dû (FCFA)', 'Payé (FCFA)', 'Reste (FCFA)',
             'Ancien relevé (FCFA)', 'État'],
            [[r['student'].registration_number or r['student'].temporary_id or '', r['student'].admission_student.name,
              str(r['student'].admission_student.choosen_department or ''), NAMES[kind], r['total'], r['paid'], r['rest'],
              r['before'], r['label']] for r in shown], f'Droits {NAMES[kind]}')
    fee = ExamFee.objects.filter(institute=space.school, ac_session=space.session, exam=kind).first()
    return render(request, 'school_modules/droits_examen.html', dict(
        space=space, kind=kind, name=NAMES[kind], exams=[(key, NAMES[key]) for key in NAMES if key in offered or key == kind], fee=fee, states=STATES, state=state, can_set=can_set,
        page=Paginator(shown, 100).get_page(request.GET.get('page')), count=len(rows),
        to_bill=sum(row['state'] == 'a-facturer' for row in shown),
        paid_count=sum(row['state'] == 'paye' for row in rows), total=sum(row['total'] for row in rows),
        paid=sum(row['paid'] for row in rows), rest=sum(row['rest'] for row in rows),
        before=sum(row['before'] for row in rows), today_iso=timezone.localdate().isoformat()))
