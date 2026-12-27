"""Initialisation d’une école : barèmes proposés, rubriques, comptes et dossiers existants."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from django_school_management.school_modules.personnel_forms import employees
from django_school_management.school_modules.models import UserSchoolMembership
from django_school_management.teachers.models import Teacher
from .. import reference_ci as ci
from ..models import AccountMapping, PayrollSettings, RegulatoryScale, Rubric, StaffFile
from .audit import log, snapshot

FUNCTIONS = {
    'teacher': 'enseignant', 'admin': 'directeur', 'director': 'directeur', 'directeur_general': 'directeur',
    'fondateur': 'directeur', 'academic_officer': 'directeur_etudes', 'directeur_etudes': 'directeur_etudes',
    'educateur': 'educateur', 'educator': 'educateur', 'secretaire': 'secretaire', 'comptable': 'comptable',
    'accountant': 'comptable', 'caissiere': 'caissier', 'econome': 'econome', 'informaticien': 'informaticien',
}


@transaction.atomic
def initialize(institute, user, request=None):
    """Ajoute ce qui manque, sans modifier ce qui existe."""
    PayrollSettings.of(institute)
    created = 0
    known = set(RegulatoryScale.objects.filter(institute=institute).values_list('code', flat=True))
    for proposal in ci.PROPOSALS:
        if proposal['code'] not in known:
            RegulatoryScale.objects.create(institute=institute, created_by=user, **proposal)
            created += 1
    for key, label, account in ci.ACCOUNTS:
        created += AccountMapping.objects.get_or_create(
            institute=institute, key=key, defaults={'label': label, 'account': account})[1]
    rubrics = {r.code: r for r in Rubric.objects.filter(institute=institute)}
    for code, label, kind, calc, permanent in ci.RUBRICS:
        if code not in rubrics:
            rubrics[code] = Rubric.objects.create(
                institute=institute, code=code, label=label, kind=kind, calc=calc, permanent=permanent)
            created += 1
            if code in ci.REPLACES and ci.REPLACES[code] in rubrics:
                rubrics[code].replaces = rubrics[ci.REPLACES[code]]
                rubrics[code].save(update_fields=['replaces'])
    if created:
        log(institute, user, 'initialisation', after={'éléments': created}, request=request)
    return created


def next_matricule(institute, taken):
    number = len(taken) + 1
    while f'PERS-{number:04d}' in taken:
        number += 1
    return f'PERS-{number:04d}'


@transaction.atomic
def sync_staff(institute, user, request=None):
    """Crée un dossier de paie par compte ou fiche enseignant déjà présent, sans doublon."""
    type(institute).objects.select_for_update().get(pk=institute.pk)
    files = list(StaffFile.objects.filter(institute=institute))
    taken = {f.matricule for f in files}
    by_user = {f.user_id: f for f in files if f.user_id}
    by_teacher = {f.teacher_id for f in files if f.teacher_id}
    teachers = {t.employee_id: t for t in Teacher.objects.filter(institute=institute) if t.employee_id}
    roles = dict(UserSchoolMembership.objects.filter(institute=institute).values_list('user_id', 'role'))
    created = 0

    def matricule(wanted):
        wanted = (wanted or '').strip()
        value = wanted if wanted and wanted not in taken else next_matricule(institute, taken)
        taken.add(value)
        return value

    for account in employees(institute):
        teacher = teachers.get(account.employee_or_student_id or None)
        if account.pk in by_user:
            file = by_user[account.pk]
            if teacher and not file.teacher_id and teacher.pk not in by_teacher:
                file.teacher = teacher
                file.save(update_fields=['teacher', 'modified'])
                by_teacher.add(teacher.pk)
            continue
        if teacher and teacher.pk in by_teacher:
            existing = next(f for f in files if f.teacher_id == teacher.pk)
            if not existing.user_id:
                existing.user = account
                existing.save(update_fields=['user', 'modified'])
            continue
        role = roles.get(account.pk, account.requested_role)
        StaffFile.objects.create(
            institute=institute, user=account, teacher=teacher, matricule=matricule(account.employee_or_student_id),
            last_name=account.last_name or account.username, first_names=account.first_name,
            civility=account.civilite, sex=account.sexe, birth_date=account.date_naissance,
            birth_place=account.lieu_naissance, nationality=account.nationalite, address=account.quartier,
            phone=account.telephone_whatsapp, email=account.email, subject=account.matiere,
            function=FUNCTIONS.get(role, 'autre'), job_title=account.get_requested_role_display(),
        )
        if teacher:
            by_teacher.add(teacher.pk)
        created += 1
    for teacher in Teacher.objects.filter(institute=institute).exclude(pk__in=by_teacher).select_related('designation'):
        StaffFile.objects.create(
            institute=institute, teacher=teacher, matricule=matricule(teacher.employee_id), last_name=teacher.name[:100],
            birth_date=teacher.date_of_birth, phone=teacher.mobile or '',
            email=teacher.email if '@' in (teacher.email or '') else '', function='enseignant',
            job_title=teacher.designation.title[:120] if teacher.designation_id else '',
        )
        created += 1
    if created:
        log(institute, user, 'synchronisation du personnel', after={'dossiers créés': created}, request=request)
    return created


def applicable_scales(institute, on):
    """La version la plus récente de chaque code applicable à la date, validée en priorité."""
    chosen = {}
    scales = RegulatoryScale.objects.filter(institute=institute, valid_from__lte=on).filter(
        Q(valid_to=None) | Q(valid_to__gte=on)).exclude(status='withdrawn')
    for scale in scales.order_by('valid_from', 'version'):
        old = chosen.get(scale.code)
        if not old or old.status != 'validated' or scale.status == 'validated':
            chosen[scale.code] = scale
    return chosen


@transaction.atomic
def validate_scale(scale, user, name, reference, request=None):
    scale = RegulatoryScale.objects.select_for_update().get(pk=scale.pk)
    if scale.status != 'proposed':
        raise ValidationError('Ce barème est déjà traité.')
    if not name.strip() or not reference.strip():
        raise ValidationError('Indiquez le professionnel ayant validé et la référence de son avis.')
    if not scale.source or scale.legal_reference.strip() in ('', 'À compléter'):
        raise ValidationError('Complétez la source et la référence juridique avant de valider.')
    scale.full_clean()
    same = RegulatoryScale.objects.select_for_update().filter(
        institute=scale.institute, code=scale.code, status='validated')
    if same.filter(valid_from__gte=scale.valid_from).exists():
        raise ValidationError('Une version validée commence déjà à cette date ou après.')
    for old in same.filter(Q(valid_to=None) | Q(valid_to__gte=scale.valid_from)):
        before = snapshot(old)
        old.valid_to = scale.valid_from - timedelta(days=1)
        old.save()
        log(scale.institute, user, 'fin de barème', old, before=before, request=request)
    before = snapshot(scale)
    scale.status, scale.validated_by, scale.validated_at = 'validated', user, timezone.now()
    scale.validator_name, scale.validator_reference = name.strip(), reference.strip()
    scale.save()
    log(scale.institute, user, 'validation de barème', scale, before=before, request=request)
    return scale


def next_version(institute, code):
    return (RegulatoryScale.objects.filter(institute=institute, code=code).aggregate(v=Max('version'))['v'] or 0) + 1
