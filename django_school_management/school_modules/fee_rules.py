"""Règles communes aux tarifs, aux factures et aux versements historiques."""
import re
import unicodedata
from collections import defaultdict
from hashlib import sha256
from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.utils import timezone

from django_school_management.students.models import Enrollment
from .models import FeeInvoice, FeeReduction, FeeSchedule, SchoolConfiguration, TuitionPayment
from .niveaux import parse

FEE_FIELDS = {
    'registration': 'registration_fee',
    'annex': 'annex_fee',
    'tuition': 'tuition_fee',
    'bepc': 'bepc_fee',
    'bac': 'bac_fee',
    'other': 'other_fees',
    'uniform': 'uniform_fee',
    'canteen': 'canteen_fee',
    'transport': 'transport_fee',
}
LEVELS = [(k, v) for k, v in FeeSchedule.LEVEL_CHOICES if k not in ('Bac', 'Tle', '2nde', '1ere')]
EXAM_KINDS = ('cepe', 'bepc', 'bac', 'cap', 'bep', 'bt', 'bp')
TERMINALES = ('TleA', 'TleC', 'TleD')
TUITION_ERROR = "La scolarité annuelle est réservée aux élèves non affectés."


def fee_levels(school):
    """Niveaux tarifés par l’école : liste commune, puis ses séries techniques et ses spécialités."""
    from .school_setup import levels_for
    offered = {level_code(name): name for name in levels_for(school)}
    levels = LEVELS
    if SchoolConfiguration.objects.filter(institute=school).exists():
        # Types déclarés : seuls leurs niveaux, plus ceux qui portent déjà un tarif.
        used = set(FeeSchedule.objects.filter(institute=school).order_by().values_list('level', flat=True).distinct())
        levels = [(key, name) for key, name in LEVELS if key in offered or key in used]
    known = {level_code(name) for _, name in LEVELS}
    # Séries techniques, spécialités et niveaux absents de la liste commune, comme le CP1 et le CP2.
    found = levels + [(code, name) for code, name in offered.items() if code not in known]
    order = {code: rank for rank, code in enumerate(offered)}
    return sorted(found, key=lambda row: order.get(row[0], len(order))) if levels is not LEVELS else found


def is_terminale(level):
    found = parse(level)
    return level in TERMINALES or bool(found and not found.professional and found.year == 3)


def level_code(label):
    found = parse(label)
    if found:
        # « 2nde AB » n’est pas la 2nde A, division B ; « CAP 1 Couture » garde son nom.
        return found.level
    value = unicodedata.normalize('NFKD', label.split('·')[0]).encode('ascii', 'ignore').decode().lower()
    value = re.sub(r'[\s_-]', '', value)
    match = re.fullmatch(r'([3456])(?:eme|e)?(?:[a-z]|\d+)?', value)
    if match:
        return match[1] + 'eme'
    for prefix, pattern in [('Tle', 'terminale|tle'), ('1ere', 'premiere|1ere|1re'), ('2nde', 'seconde|2nde|2de')]:
        match = re.fullmatch(f'(?:{pattern})([acd])(?:[a-z]|[0-9]+)?', value)
        if match:
            return prefix + match[1].upper()
    return value.upper()


def billing_students(students):
    # Les anciens dossiers sans profil suivent le défaut « Non Affecté » de l'inscription.
    assigned = Enrollment.objects.filter(
        institute_id=OuterRef('admission_student__choosen_department__institute_id'),
        student_id=OuterRef('pk'), academic_session_id=OuterRef('ac_session_id'), assigned_status='Y',
    ).exclude(status='rejected')
    return students.select_related('extended_profile').annotate(assigned_enrollment=Exists(assigned))


def student_terms(student):
    profile = getattr(student, 'extended_profile', None)
    label = getattr(profile, 'niveau_label', '') or student.admission_student.choosen_department.name
    assigned = getattr(student, 'assigned_enrollment', None)
    if assigned is None:
        assigned = student.enrollments.filter(
            institute_id=student.admission_student.choosen_department.institute_id,
            academic_session_id=student.ac_session_id, assigned_status='Y',
        ).exclude(status='rejected').exists()
    status = getattr(profile, 'statut_affecte', 'Non Affecté').casefold()
    return level_code(label), 'assigned' if assigned or status != 'non affecté' else 'unassigned'


def restriction(kind, level, status):
    if kind == 'tuition' and status != 'unassigned':
        return TUITION_ERROR
    if kind == 'bepc' and level != '3eme':
        return "Le droit BEPC est réservé à la 3ème."
    if kind == 'bac' and not is_terminale(level):
        return "Le droit BAC est réservé aux classes de terminale."
    if kind == 'cepe' and level != 'CM2':
        return "Le droit CEPE est réservé au CM2."
    if kind in ('cap', 'bep', 'bt', 'bp'):
        found = parse(level)
        if not found or found.diploma != kind.upper():
            return f"Le droit {kind.upper()} est réservé aux classes qui préparent ce diplôme."


def matches(schedule, student):
    return (
        schedule.academic_session_id == student.ac_session_id
        and (not schedule.batch_id or schedule.batch_id == student.batch_id)
        and (schedule.level, schedule.assignment_status) == student_terms(student)
    )


def direct_credits(students):
    """Versements directs et réductions de l'année : {(élève, poste): montant} à déduire du tarif."""
    kinds = {'inscription': 'registration', 'scolarite': 'tuition', 'autres': 'annex'}
    credits = defaultdict(int)
    current = Q(ac_session=None) | Q(ac_session=F('student__ac_session'))
    for rows, field in ((TuitionPayment.objects.filter(is_deleted=False), 'payment_type'),
                        (FeeReduction.objects.filter(is_active=True), 'reduction_type')):
        for pk, kind, total in rows.filter(current, student__in=students).order_by().values_list(
                'student_id', field).annotate(total=Sum('amount')):
            credits[pk, kinds[kind]] += total
    return credits


def breakdown(schedule, student, credits=None):
    if credits is None:
        credits = direct_credits([student.pk])
    profile = getattr(student, 'extended_profile', None)
    lines = {}
    for kind, field in FEE_FIELDS.items():
        amount = getattr(schedule, field)
        if not amount:
            continue
        error = restriction(kind, schedule.level, schedule.assignment_status)
        if error or amount < 0 or amount % 1:
            raise ValidationError(error or "Le tarif doit être exprimé en francs CFA entiers et positifs.")
        if kind == 'canteen' and not getattr(profile, 'cantine', False):
            continue
        if kind == 'transport' and not getattr(profile, 'transport', False):
            continue
        if kind in ('bac', 'bepc'):
            amount = max(0, amount - getattr(profile, 'droit_examen_paye', 0))
        # Déjà versé ou accordé avant la facturation : ne pas le réclamer une seconde fois.
        amount = max(0, amount - credits.get((student.pk, kind), 0))
        if amount:
            lines[kind] = amount
    return lines


def previously_billed(invoices, session_id):
    return invoices.exclude(status__in=['cancelled', 'refunded', 'draft']).filter(
        Q(ac_session_id=session_id) |
        Q(ac_session=None, fee_schedule__academic_session_id=session_id) |
        Q(ac_session=None, fee_schedule=None, enrollment__academic_session_id=session_id) |
        Q(ac_session=None, fee_schedule=None, enrollment=None, student__ac_session_id=session_id)
    )


OPTIONAL_FEES = frozenset({'uniform', 'other'})


def current_schedules(school, session_id, level, status):
    today = timezone.localdate()
    return FeeSchedule.objects.filter(
        institute=school, academic_session_id=session_id, level=level,
        assignment_status=status, status='active', valid_from__lte=today,
    ).filter(Q(valid_to=None) | Q(valid_to__gte=today))


def student_quote(space, student, *, lock=False):
    """Retourner le tarif applicable, les frais à facturer et les options à confirmer."""
    if not space.finance or student.admission_student.choosen_department.institute_id != space.school.pk:
        raise PermissionDenied
    terms = student_terms(student)
    candidates = current_schedules(space.school, student.ac_session_id, *terms).filter(
        Q(batch=None) | Q(batch_id=student.batch_id)
    ).order_by('pk')
    if lock:
        candidates = candidates.select_for_update()
    rates = list(candidates)
    if lock:
        # Même ordre de verrouillage que l’émission collective. Le profil peut
        # avoir changé entre le premier calcul et la validation du caissier.
        records = space.students.select_related(None).filter(pk=student.pk)
        if not records.select_for_update().first():
            raise ValidationError("Le dossier de l’élève a changé. Actualisez la page.")
        fresh = billing_students(records).get()
        if (fresh.ac_session_id, fresh.batch_id, student_terms(fresh)) != (
            student.ac_session_id, student.batch_id, terms,
        ):
            raise ValidationError("Le niveau ou le statut a changé. Actualisez le dossier.")
        student = fresh
    if not rates:
        return None, {}, {}
    specific = [rate for rate in rates if rate.batch_id]
    eligible = specific or rates
    if len(eligible) > 1:
        raise ValidationError("Plusieurs tarifs couvrent ce dossier. Vérifiez les dates de validité.")
    rate = eligible[0]
    if rate.batch_id and (rate.batch.department_id != student.admission_student.choosen_department_id
                          or rate.batch.year_id != student.ac_session_id):
        raise ValidationError("La classe du tarif ne correspond pas à l’inscription.")
    billed = set(previously_billed(space.invoices.filter(student=student), student.ac_session_id)
                 .values_list('invoice_type', flat=True))
    required, optional = {}, {}
    if 'total' not in billed:
        for kind, amount in breakdown(rate, student).items():
            if kind not in billed:
                (optional if kind in OPTIONAL_FEES else required)[kind] = amount
    return rate, required, optional


@transaction.atomic
def issue_student_fees(space, student, schedule, charges, due_date):
    """Émettre les seuls postes calculés côté serveur, avec les options retenues."""
    if not space.can_create or space.policy.finance_mode == 'closed':
        raise PermissionDenied
    current, required, optional = student_quote(space, student, lock=True)
    if not current or not schedule or current.pk != schedule.pk or not charges:
        raise ValidationError("Aucun nouveau poste à facturer pour ce tarif.")
    expected = {**required, **{k: v for k, v in optional.items() if k in charges}}
    if charges != expected:
        raise ValidationError("Les postes ou les montants ont changé. Vérifiez le tarif.")
    today = timezone.localdate()
    if not due_date or due_date < today:
        raise ValidationError("L’échéance ne peut pas précéder l’émission.")
    return FeeInvoice.objects.bulk_create([
        FeeInvoice(
            institute=space.school, student=student, fee_schedule=current, issue_date=today,
            ac_session_id=student.ac_session_id,
            due_date=due_date, status='issued', created_by=space.user, invoice_type=kind,
            total_amount=amount, invoice_number=f'FCT-{today.year}-{uuid4().hex[:14].upper()}',
        ) for kind, amount in expected.items()
    ])


def preview(space, schedule, lock=False):
    if not schedule.is_current:
        raise ValidationError("Ce tarif est inactif ou hors de sa période de validité.")
    students = space.students.filter(ac_session_id=schedule.academic_session_id)
    if schedule.batch_id:
        students = students.filter(batch_id=schedule.batch_id)
    if lock:
        # Sérialiser aussi les émissions de deux grilles distinctes visant la même classe.
        list(students.select_related(None).order_by('pk').select_for_update().values_list('pk', flat=True))
    others = current_schedules(space.school, schedule.academic_session_id, schedule.level,
                               schedule.assignment_status).exclude(pk=schedule.pk)
    if others.filter(batch_id=schedule.batch_id).exists():
        raise ValidationError("Plusieurs tarifs couvrent cette période. Vérifiez les grilles actives.")
    if not schedule.batch_id:
        # Une grille de classe est prioritaire sur la grille commune du niveau.
        students = students.exclude(batch_id__in=others.exclude(batch=None).values('batch_id'))
    existing = defaultdict(set)
    for pk, kind in previously_billed(space.invoices, schedule.academic_session_id).values_list('student_id', 'invoice_type'):
        existing[pk].add(kind)
    labels = dict(FeeInvoice.INVOICE_TYPE_CHOICES)
    rows = []
    fingerprint = sha256(f'{schedule.pk}:{schedule.modified}:{timezone.localdate()}'.encode())
    credits = direct_credits(students)
    for student in billing_students(students).order_by('pk'):
        if not matches(schedule, student):
            continue
        lines = [(k, labels[k], v) for k, v in breakdown(schedule, student, credits).items()
                 if k not in OPTIONAL_FEES and k not in existing[student.pk] and 'total' not in existing[student.pk]]
        total = sum(amount for _, _, amount in lines)
        rows.append((student, lines, total))
        fingerprint.update(f'{student.pk}:{lines}'.encode())
    return rows, fingerprint.hexdigest()
