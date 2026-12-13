"""Règles communes aux tarifs, aux factures et aux versements historiques."""
import re
import unicodedata
from collections import defaultdict
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from django_school_management.students.models import Enrollment
from .models import FeeInvoice, FeeSchedule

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
TERMINALES = ('TleA', 'TleC', 'TleD')
TUITION_ERROR = "La scolarité annuelle est réservée aux élèves non affectés."


def level_code(label):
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
    if kind == 'bac' and level not in TERMINALES:
        return "Le droit BAC est réservé aux terminales A, C et D."


def matches(schedule, student):
    return (
        schedule.academic_session_id == student.ac_session_id
        and (not schedule.batch_id or schedule.batch_id == student.batch_id)
        and (schedule.level, schedule.assignment_status) == student_terms(student)
    )


def breakdown(schedule, student):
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
        if amount:
            lines[kind] = amount
    return lines


def previously_billed(invoices, session_id):
    return invoices.exclude(status__in=['cancelled', 'refunded', 'draft']).filter(
        Q(fee_schedule__academic_session_id=session_id) |
        Q(fee_schedule=None, enrollment__academic_session_id=session_id) |
        Q(fee_schedule=None, enrollment=None, student__ac_session_id=session_id)
    )


def preview(space, schedule, lock=False):
    if not schedule.is_current:
        raise ValidationError("Ce tarif est inactif ou hors de sa période de validité.")
    students = space.students.filter(ac_session_id=schedule.academic_session_id)
    if schedule.batch_id:
        students = students.filter(batch_id=schedule.batch_id)
    if lock:
        # Sérialiser aussi les émissions de deux grilles distinctes visant la même classe.
        list(students.select_related(None).order_by('pk').select_for_update().values_list('pk', flat=True))
    existing = defaultdict(set)
    for pk, kind in previously_billed(space.invoices, schedule.academic_session_id).values_list('student_id', 'invoice_type'):
        existing[pk].add(kind)
    labels = dict(FeeInvoice.INVOICE_TYPE_CHOICES)
    rows = []
    fingerprint = sha256(f'{schedule.pk}:{schedule.modified}:{timezone.localdate()}'.encode())
    for student in billing_students(students).order_by('pk'):
        if not matches(schedule, student):
            continue
        lines = [(k, labels[k], v) for k, v in breakdown(schedule, student).items()
                 if k not in existing[student.pk] and 'total' not in existing[student.pk]]
        total = sum(amount for _, _, amount in lines)
        rows.append((student, lines, total))
        fingerprint.update(f'{student.pk}:{lines}'.encode())
    return rows, fingerprint.hexdigest()
