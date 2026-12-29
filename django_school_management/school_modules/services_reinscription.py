"""
Moteur métier intelligent, atomique et sécurisé de réinscription des anciens élèves
basé sur la Moyenne Générale Annuelle (MGA), les règles configurables par établissement,
les 17 situations particulières, les dérogations contrôlées et la journalisation complète.
"""

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Department
from django_school_management.institute.models import InstituteProfile
from django_school_management.students.models import Enrollment, Student

from .niveaux import enrollment_code, parse
from .technique_rules import passage, tracks_of
from .models import (
    AnnualAcademicResult,
    ClassCapacity,
    EXAM_ORIENTATION_LEVELS,
    LEVEL_PROGRESSION_MAP,
    PromotionRuleConfig,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    StudentExtendedProfile,
    TERMINAL_CYCLE_LEVELS,
)


class ReenrollmentRuleError(Exception):
    """Erreur métier levée lorsqu'une règle de réinscription est violée."""

    def __init__(self, code, message, audit_log=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.audit_log = audit_log


# Correspondance entre niveau canonique et codes courts Enrollment.LEVEL_CHOICES
# Le préscolaire n'est pas noté : l'enfant passe à la section suivante sans moyenne annuelle.
PRESCHOOL_NEXT = {'PS': 'MS', 'MS': 'GS', 'GS': 'CP1'}
PRIMARY_LEVELS = {'CP1', 'CP2', 'CE1', 'CE2', 'CM1', 'CM2'}

CANONICAL_TO_ENROLLMENT_LEVEL = {
    'PS': 'PS',
    'MS': 'MS',
    'GS': 'GS',
    'CP1': 'CP',
    'CP2': 'CP',
    'CE1': 'CE1',
    'CE2': 'CE2',
    'CM1': 'CM1',
    'CM2': 'CM2',
    '6ème': '6eme',
    '5ème': '5eme',
    '4ème': '4eme',
    '3ème': '3eme',
    '2nde': '2nde',
    '1ère': '1ere',
    'Terminale': 'Tle',
}


def enrollment_level(canonical):
    return CANONICAL_TO_ENROLLMENT_LEVEL.get(canonical) or enrollment_code(canonical)


def normalize_level_and_serie(raw_label):
    """
    Normalise un libellé libre (ex: '6ème A', '3eme 2', '2nde C', 'Tle D', 'CP1')
    en couple (niveau_canonique, serie).
    """
    if not raw_label:
        return '', ''
    txt = str(raw_label).strip()
    found = parse(txt)
    if found:
        return found.canonical, found.serie
    upper = txt.upper()

    # Extraire série éventuelle (A1, A2, A, B, C, D, F2, G1, G2)
    serie = ''
    serie_match = re.search(r'\b(A1|A2|F2|G1|G2|A|B|C|D)\b', upper)
    if serie_match and any(k in upper for k in ('2NDE', '2E', 'SECONDE', '1ERE', '1ÈRE', 'PREMIERE', 'TLE', 'TERM')):
        serie = serie_match.group(1)

    patterns = [
        (r'^PS\b', 'PS'),
        (r'^MS\b', 'MS'),
        (r'^GS\b', 'GS'),
        (r'\bCP\s*1\b', 'CP1'),
        (r'\bCP\s*2\b', 'CP2'),
        (r'\bCP\b', 'CP1'),
        (r'\bCE\s*1\b', 'CE1'),
        (r'\bCE\s*2\b', 'CE2'),
        (r'\bCM\s*1\b', 'CM1'),
        (r'\bCM\s*2\b', 'CM2'),
        (r'(?:^|\b)6\s*(?:E|È|EME|ÈME)\b', '6ème'),
        (r'(?:^|\b)5\s*(?:E|È|EME|ÈME)\b', '5ème'),
        (r'(?:^|\b)4\s*(?:E|È|EME|ÈME)\b', '4ème'),
        (r'(?:^|\b)3\s*(?:E|È|EME|ÈME)\b', '3ème'),
        (r'(?:^|\b)(?:2NDE|SECONDE|2\s*(?:E|È|EME|ÈME))\b', '2nde'),
        (r'(?:^|\b)(?:1ERE|1ÈRE|PREMIERE|PREMIÈRE|1\s*(?:E|È))\b', '1ère'),
        (r'(?:^|\b)(?:TLE|TERM|TERMINALE)\b', 'Terminale'),
    ]
    for pat, canonical in patterns:
        if re.search(pat, upper):
            return canonical, serie

    if txt in LEVEL_PROGRESSION_MAP:
        return txt, serie
    return txt, serie


def get_active_and_previous_sessions(institute=None):
    """
    Retourne (active_session, previous_session).
    Identifie l'année active puis l'année immédiatement précédente (year - 1 ou session précédente).
    """
    sessions = list(AcademicSession.objects.all().order_by('-year'))
    if not sessions:
        return None, None
    active = None
    if institute and getattr(institute, 'current_session_id', None):
        active = institute.current_session
    if not active:
        active = sessions[0]
    prev = AcademicSession.objects.filter(year=active.year - 1).first()
    if not prev:
        prev = AcademicSession.objects.filter(year__lt=active.year).order_by('-year').first()
    return active, prev


def compute_student_trimester_averages(student, academic_session=None, coeff_map=None, rules=None):
    """Moyennes des bulletins de l'élève ; la dernière valeur est provisoire si un trimestre manque."""
    from .moyennes import term_averages
    from .secondaire import Rules, provisional

    department = student.admission_student.choosen_department
    school = department.institute if department and department.institute_id else None
    terms = term_averages(school, [student], academic_session, coeff_map)[student.pk]
    values = [terms.get(n) for n in (1, 2, 3)]
    return (*values, provisional(values, (rules or Rules(school)).weights(department.name if department else '')))


def compute_and_sync_annual_results(institute, academic_session, user=None, publish=False):
    """
    Calcule/synchronise les AnnualAcademicResult pour tous les élèves d'une session
    à partir des notes enregistrées, en calculant le rang annuel et l'effectif de la classe.
    """
    config = PromotionRuleConfig.for_institute(institute)
    # Une année n'est complète qu'avec toutes ses périodes, comme sur les bulletins annuels.
    periods = 2 if getattr(institute, 'is_polytechnic', False) else 3
    human_decisions = (
        AnnualAcademicResult.DECISION_EXCLU, AnnualAcademicResult.DECISION_ABSENT,
        AnnualAcademicResult.DECISION_INTERRUPTION, AnnualAcademicResult.DECISION_ORIENTE,
    )
    existing = {
        row.student_id: row for row in AnnualAcademicResult.objects.filter(
            institute=institute, academic_session=academic_session)
    }
    students = list(
        Student._base_manager.filter(ac_session=academic_session, is_dropped=False)
        .select_related('admission_student__choosen_department', 'extended_profile')
    )
    if institute:
        students = [
            st for st in students
            if not getattr(st.admission_student.choosen_department, 'institute_id', None)
            or st.admission_student.choosen_department.institute_id == institute.pk
        ]

    from .bulletins import class_label, ranks
    from .moyennes import term_averages
    from .secondaire import ADVICE, Rules, is_repeating, provisional, science_mean
    rules = Rules(institute)
    earlier = Counter(AnnualAcademicResult.objects.filter(
        student__in=students, academic_session__year__lt=academic_session.year).values_list('student_id', 'level_code'))
    averages = term_averages(institute, students, academic_session)
    created_or_updated = []
    by_class = {}
    frozen = set()
    tracks = tracks_of(institute)
    for st in students:
        ext = getattr(st, 'extended_profile', None)
        dept = st.admission_student.choosen_department
        raw_lvl = (ext.niveau_label if ext and ext.niveau_label else '') or (dept.name if dept else '')
        canon_lvl, serie = normalize_level_and_serie(raw_lvl)
        if canon_lvl in PRESCHOOL_NEXT or canon_lvl in PRIMARY_LEVELS:
            continue  # Bilan des compositions, validé par « Primaire » : jamais de notes trimestrielles sur 20.
        rule = passage(institute, canon_lvl, serie, config.passing_threshold, tracks)
        # Un niveau inconnu garde son nom : le classer en 6ème ouvrirait la 5ème à la réinscription.
        canon_lvl = canon_lvl[:20]
        t1, t2, t3 = (averages[st.pk].get(n) for n in (1, 2, 3))
        label = dept.name if dept else raw_lvl
        mga = provisional((t1, t2, t3), rules.weights(label))
        general = rules.applies(label)
        classe_lbl = class_label(dept.name if dept else canon_lvl, ext.classe_indice if ext else '')

        division = dept.pk if dept else None, ext.classe_indice if ext else ''
        previous = existing.get(st.pk)
        if previous and previous.mga is not None and (
            previous.is_published or previous.council_closed or mga is None
        ):
            # Un résultat corrigé, déjà publié, clos par le conseil ou saisi sans notes n'est jamais recalculé.
            if (previous.is_published or previous.council_closed) and previous.annual_rank:
                frozen.add(previous.pk)
            by_class.setdefault(division, []).append(previous)
            continue

        if mga is None or sum(v is not None for v in (t1, t2, t3)) < periods:
            decision = AnnualAcademicResult.DECISION_EN_ATTENTE
            val_status = AnnualAcademicResult.STATUS_INCOMPLETE
            mga = None  # une année incomplète n'a pas de moyenne annuelle
        elif rule and rule.seuil is None:
            # Aucun seuil saisi par l'école : seul le conseil décide.
            decision = previous.council_decision if previous else AnnualAcademicResult.DECISION_EN_ATTENTE
            val_status = (AnnualAcademicResult.STATUS_VALIDATED
                          if publish and decision != AnnualAcademicResult.DECISION_EN_ATTENTE
                          else AnnualAcademicResult.STATUS_DRAFT)
        elif (canon_lvl in TERMINAL_CYCLE_LEVELS or (rule and rule.fin)) and mga >= (rule.seuil if rule else config.passing_threshold):
            decision = AnnualAcademicResult.DECISION_FIN_CYCLE
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        elif mga >= (rule.seuil if rule else config.passing_threshold):
            decision = AnnualAcademicResult.DECISION_ADMIS
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        else:
            decision = AnnualAcademicResult.DECISION_REDOUBLANT
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        human = bool(previous and (previous.council_decision in human_decisions or previous.council_reason))
        extra = {}
        if general:
            oriented = bool(previous and previous.orientation_approved)
            science = None
            if canon_lvl == '2nde' and serie == 'C' and mga is not None:
                science = science_mean(st, academic_session, rules.weights(dept.name if dept else raw_lvl))
            repeating = is_repeating(previous or AnnualAcademicResult(student=st, academic_session=academic_session))
            proposal = rules.propose(canon_lvl, serie, repeating, mga, oriented, science)
            extra = {'proposed_decision': proposal.decision, 'proposal_note': proposal.note}
            if mga is not None and not human:
                # Avis du conseil et exclusion restent provisoires : personne n'est exclu par un calcul.
                pending = (ADVICE, AnnualAcademicResult.DECISION_EXCLU)
                decision = AnnualAcademicResult.DECISION_EN_ATTENTE if proposal.decision in pending else proposal.decision
                if proposal.hold:
                    val_status = AnnualAcademicResult.STATUS_DRAFT
                extra['exam_mention'] = proposal.mention
                if proposal.level:
                    extra.update(oriented_level=proposal.level, oriented_serie=proposal.serie or (
                        previous.oriented_serie if previous and oriented else ''))
                    extra['orientation_approved'] = oriented or (publish and not proposal.hold)
                elif not oriented:
                    extra.update(oriented_level='', oriented_serie='')
        if human:
            decision = previous.council_decision
        final = publish and val_status == AnnualAcademicResult.STATUS_VALIDATED

        res_obj, _ = AnnualAcademicResult.objects.update_or_create(
            institute=institute,
            student=st,
            academic_session=academic_session,
            defaults={
                'department': dept,
                'level_code': canon_lvl,
                'classe_label': classe_lbl,
                'serie': serie,
                'avg_t1': t1,
                'avg_t2': t2,
                'avg_t3': t3,
                'mga': mga,
                # Années déjà passées au même niveau. La fiche signale un redoublement antérieur à l'application.
                'repeat_count': max(earlier[st.pk, canon_lvl], int(bool(
                    ext and ext.est_redoublant and st.ac_session_id == academic_session.pk))),
                'council_decision': decision,
                'council_closed': final,
                'validation_status': val_status,
                'validated_by': user if final else None,
                'validated_at': timezone.now() if final else None,
                **extra,
            },
        )
        by_class.setdefault(division, []).append(res_obj)
        created_or_updated.append(res_obj)

    # Rang et effectif de la classe, comme sur le bulletin.
    for lvl_objs in by_class.values():
        # Même classement que les bulletins : ex æquo au même rang, année incomplète non classée.
        order = ranks({o.pk: o.mga for o in lvl_objs if o.mga is not None
                       and o.validation_status != AnnualAcademicResult.STATUS_INCOMPLETE})
        size = len(lvl_objs)
        for obj in lvl_objs:
            if obj.pk in frozen:
                continue
            obj.annual_rank = order.get(obj.pk)
            obj.class_size = size
            obj.save(update_fields=['annual_rank', 'class_size'])

    return created_or_updated


@dataclass
class ReenrollmentEvaluation:
    """Résultat complet, calculé côté serveur, de l'éligibilité à la réinscription d'un ancien élève."""
    student: Student
    institute: object
    active_session: AcademicSession
    previous_session: AcademicSession
    previous_enrollment: object = None
    annual_result: object = None
    derogation: object = None
    config: object = None
    status_badge: str = 'EN_ATTENTE'      # ADMIS | REDOUBLANT | EN_ATTENTE | FIN_CYCLE | BLOQUE
    status_label: str = 'En attente'
    can_reenroll: bool = False
    is_already_reenrolled: bool = False
    previous_level: str = ''
    previous_classe: str = ''
    previous_serie: str = ''
    authorized_level: str = ''
    authorized_serie: str = ''
    allowed_series: frozenset = frozenset()  # séries techniques possibles si aucune n'est imposée
    mga: object = None
    avg_t1: object = None
    avg_t2: object = None
    avg_t3: object = None
    annual_rank: object = None
    class_size: object = None
    repeat_count: int = 0
    rule_applied: str = ''
    blocking_code: str = ''
    blocking_reason: str = ''
    warnings: list = field(default_factory=list)
    compatible_departments: list = field(default_factory=list)
    incompatible_departments: list = field(default_factory=list)
    niveaux_ouvrables: list = field(default_factory=list)
    enrollment_history: list = field(default_factory=list)

    def to_dict(self):
        return {
            'student_id': self.student.pk,
            'student_name': self.student.admission_student.name,
            'matricule': self.student.registration_number or '',
            'internal_id': self.student.temporary_id or str(self.student.pk),
            'active_session': str(self.active_session) if self.active_session else '',
            'previous_session': str(self.previous_session) if self.previous_session else '',
            'status_badge': self.status_badge,
            'status_label': self.status_label,
            'can_reenroll': self.can_reenroll,
            'is_already_reenrolled': self.is_already_reenrolled,
            'previous_level': self.previous_level,
            'previous_classe': self.previous_classe,
            'previous_serie': self.previous_serie,
            'authorized_level': self.authorized_level,
            'authorized_serie': self.authorized_serie,
            'mga': float(self.mga) if self.mga is not None else None,
            'avg_t1': float(self.avg_t1) if self.avg_t1 is not None else None,
            'avg_t2': float(self.avg_t2) if self.avg_t2 is not None else None,
            'avg_t3': float(self.avg_t3) if self.avg_t3 is not None else None,
            'annual_rank': self.annual_rank,
            'class_size': self.class_size,
            'repeat_count': self.repeat_count,
            'rule_applied': self.rule_applied,
            'blocking_code': self.blocking_code,
            'blocking_reason': self.blocking_reason,
            'warnings': self.warnings,
            'compatible_departments': [
                {
                    'id': d['department'].pk,
                    'name': d['department'].name,
                    'enrolled': d['enrolled'],
                    'capacity': d['capacity'],
                    'is_full': d['is_full'],
                }
                for d in self.compatible_departments
            ],
        }


def class_headcount(dept, session, exclude=None, dossier=None):
    """Élèves non retirés de la classe, ou dossiers approuvés sans fiche élève, comme au catalogue des classes."""
    pending = Enrollment.objects.filter(
        department=dept, academic_session=session, status__in=('approved', 'completed'), student=None,
    ).exclude(pk=dossier).count()
    pupils = Student.objects.filter(
        admission_student__choosen_department=dept, ac_session=session,
    ).exclude(pk=exclude).count()
    return max(pending, pupils)


def _department_capacity_info(dept, target_session):
    cap_obj = (
        ClassCapacity.objects.filter(department=dept, ac_session=target_session).first()
        or ClassCapacity.objects.filter(department=dept, ac_session__isnull=True).first()
    )
    max_cap = cap_obj.max_students if cap_obj else None
    enrolled = class_headcount(dept, target_session)
    is_full = bool(max_cap is not None and enrolled >= max_cap)
    return {
        'department': dept,
        'enrolled': enrolled,
        'capacity': max_cap,
        'is_full': is_full,
    }


def _readmitted(ev):
    """Retour après une interruption : seule une dérogation approuvée fixe le niveau d'accueil."""
    row = ev.config and ev.config.allow_derogations and ReenrollmentDerogation.objects.filter(
        institute=ev.institute, student=ev.student, from_session=ev.previous_session, to_session=ev.active_session,
        status=ReenrollmentDerogation.STATUS_APPROVED).first()
    if not row:
        return False
    ev.derogation, ev.status_badge = row, 'ADMIS'
    ev.status_label = 'Réadmission par dérogation' + (f' ({row.official_reference})' if row.official_reference else '')
    ev.authorized_level, ev.authorized_serie = row.requested_level, row.requested_serie
    ev.rule_applied = f'READMISSION_DEROGATION:{row.official_reference or row.pk}'[:120]
    return True


def evaluate_student_reenrollment(student, institute, target_session=None, previous_session=None):
    """
    Évalue intégralement un ancien élève pour réinscription en appliquant :
    - Isolation par établissement
    - Inscription effective l'année immédiatement précédente (exclusion brouillons / rejetés)
    - Résultat annuel validé & conseil clôturé
    - Seuil configurable (défaut 10/20) + correspondance CP1..Terminale
    - 17 situations particulières (MGA absente, provisoire, contradictoire, exclu, transféré,
      interruption, fin de cycle, classe d'examen sans orientation, niveau indisponible,
      classe pleine, double inscription, dérogation approuvée).
    """
    if target_session is None or previous_session is None:
        auto_active, auto_prev = get_active_and_previous_sessions(institute)
        target_session = target_session or auto_active
        previous_session = previous_session or auto_prev

    config = PromotionRuleConfig.for_institute(institute) if institute else None
    threshold = config.passing_threshold if config else Decimal('10.00')

    ev = ReenrollmentEvaluation(
        student=student,
        institute=institute,
        active_session=target_session,
        previous_session=previous_session,
        config=config,
    )

    # Historique complet des inscriptions
    ev.enrollment_history = list(
        Enrollment.objects.filter(student=student)
        .select_related('academic_session', 'department', 'institute')
        .order_by('-academic_session__year', '-created')
    )

    # 1. Vérification établissement & année active
    if not institute or not target_session:
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Configuration incomplète'
        ev.blocking_code = 'MISSING_CONTEXT'
        ev.blocking_reason = "Établissement ou année scolaire active introuvable."
        return ev

    # Vérifier l'isolation multi-établissements
    student_dept = getattr(student.admission_student, 'choosen_department', None)
    student_inst_id = getattr(student_dept, 'institute_id', None)
    has_inst_enrollment = Enrollment.objects.filter(student=student, institute=institute).exists()
    has_inst_result = AnnualAcademicResult.objects.filter(student=student, institute=institute).exists()
    if student_inst_id and student_inst_id != institute.pk and not has_inst_enrollment and not has_inst_result:
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Autre établissement'
        ev.blocking_code = 'CROSS_INSTITUTE_DENIED'
        ev.blocking_reason = "Cet élève n'appartient pas à votre établissement. Réinscription inter-établissements interdite."
        return ev

    # 2. Détection de double inscription sur l'année active
    already_enr = Enrollment.objects.filter(
        institute=institute,
        student=student,
        academic_session=target_session,
        status__in=('approved', 'completed', 'submitted', 'under_review'),
    ).first()
    if already_enr:
        ev.is_already_reenrolled = True
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Déjà réinscrit'
        ev.blocking_code = 'ALREADY_REENROLLED'
        ev.blocking_reason = (
            f"Cet élève possède déjà une inscription active pour l'année {target_session} "
            f"(dossier #{already_enr.matricule or already_enr.pk} — {already_enr.department.name})."
        )
        return ev

    # 3. Transfert sortant approuvé -> élève transféré
    from .transfers import departures
    outgoing_transfer = departures().filter(student=student, from_institute=institute).first()
    if outgoing_transfer:
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Élève transféré'
        ev.blocking_code = 'STUDENT_TRANSFERRED'
        ev.blocking_reason = (
            f"Cet élève a été transféré vers {outgoing_transfer.to_institute.name}. "
            "Il ne peut pas être réinscrit comme ancien élève actif sans nouveau transfert entrant."
        )
        return ev

    # 4. Vérification de l'inscription effective l'année immédiatement précédente
    if not previous_session:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'Année précédente absente'
        ev.blocking_code = 'NO_PREVIOUS_SESSION'
        ev.blocking_reason = "Aucune année scolaire précédente configurée pour vérifier l'historique."
        return ev

    prev_enrollment = Enrollment.objects.filter(
        institute=institute,
        student=student,
        academic_session=previous_session,
        status__in=('approved', 'completed'),
    ).select_related('department').first()

    # Exclure explicitement préinscriptions (draft) et inscriptions annulées/rejetées (rejected)
    unconfirmed_prev = Enrollment.objects.filter(
        institute=institute,
        student=student,
        academic_session=previous_session,
        status__in=('draft', 'rejected'),
    ).exists()

    legacy_effective = (
        not unconfirmed_prev
        and student.ac_session_id == previous_session.pk
        and not student.is_dropped
        and getattr(student.admission_student, 'admitted', False)
        and not getattr(student.admission_student, 'rejected', False)
    )

    if not prev_enrollment and not legacy_effective:
        if unconfirmed_prev:
            ev.status_badge = 'BLOQUE'
            ev.status_label = 'Inscription non confirmée'
            ev.blocking_code = 'UNCONFIRMED_PREVIOUS_ENROLLMENT'
            ev.blocking_reason = (
                f"Seule une préinscription non confirmée ou annulée existe pour {previous_session}. "
                "La réinscription exige une inscription effective l'année précédente."
            )
            return ev
        older_exists = (
            Enrollment.objects.filter(
                institute=institute, student=student, status__in=('approved', 'completed')
            ).exclude(academic_session=previous_session).exists()
            or (student.ac_session_id and student.ac_session.year < previous_session.year)
        )
        if _readmitted(ev):
            return _match_classes(ev, institute, student_dept, target_session)
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Interruption de scolarité' if older_exists else 'Non inscrit N-1'
        ev.blocking_code = 'INTERRUPTED_SCHOOLING' if older_exists else 'NO_PREVIOUS_ENROLLMENT'
        ev.blocking_reason = (
            f"Élève revenant après une interruption de scolarité (aucune inscription effective en {previous_session}). "
            "Demandez une dérogation : la direction décide de la réadmission et du niveau."
            if older_exists
            else f"Aucune inscription effective trouvée dans cet établissement pour l'année précédente ({previous_session})."
        )
        return ev

    ev.previous_enrollment = prev_enrollment

    # Extraire ancien niveau / ancienne classe / ancienne série
    ext = getattr(student, 'extended_profile', None)
    raw_prev_level = (
        (prev_enrollment.department.name if prev_enrollment and prev_enrollment.department else '')
        or (ext.niveau_label if ext and ext.niveau_label else '')
        or (student_dept.name if student_dept else '')
    )
    prev_level, prev_serie = normalize_level_and_serie(raw_prev_level)
    ev.previous_level = prev_level
    ev.previous_serie = prev_serie
    ev.previous_classe = f"{raw_prev_level} {ext.classe_indice if ext else ''}".strip()

    if prev_level in PRESCHOOL_NEXT:
        ev.status_badge = 'ADMIS'
        ev.status_label = 'Section suivante (préscolaire, sans note)'
        ev.authorized_level = PRESCHOOL_NEXT[prev_level]
        ev.rule_applied = f'PRESCOLAIRE_{prev_level}_VERS_{ev.authorized_level}'
        return _match_classes(ev, institute, student_dept, target_session)

    # 5. Récupération du résultat annuel officiel (AnnualAcademicResult)
    annual_res = AnnualAcademicResult.objects.filter(
        institute=institute,
        student=student,
        academic_session=previous_session,
    ).first()
    ev.annual_result = annual_res

    if not annual_res:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'En attente (MGA absente)'
        ev.blocking_code = 'MGA_MISSING'
        ev.blocking_reason = (
            f"La Moyenne Générale Annuelle (MGA) officielle pour {previous_session} est indisponible. "
            "La réinscription est bloquée tant que les résultats annuels ne sont pas publiés."
        )
        ev.rule_applied = 'MGA_ABSENTE_BLOCAGE'
        return ev

    # Renseigner les données académiques en lecture seule
    ev.previous_level = annual_res.level_code or prev_level
    from .classes_ecole import sans_doublon
    ev.previous_classe = sans_doublon(annual_res.classe_label) or ev.previous_classe
    ev.previous_serie = annual_res.serie or prev_serie
    ev.avg_t1 = annual_res.avg_t1
    ev.avg_t2 = annual_res.avg_t2
    ev.avg_t3 = annual_res.avg_t3
    ev.mga = annual_res.mga
    ev.annual_rank = annual_res.annual_rank
    ev.class_size = annual_res.class_size
    ev.repeat_count = annual_res.repeat_count

    if annual_res.validation_status == AnnualAcademicResult.STATUS_CORRECTED:
        ev.warnings.append(
            f"MGA corrigée officiellement après publication (Version v{annual_res.version}) : "
            f"{annual_res.correction_reason or 'Rectification validée'}."
        )

    # 6. Vérifier publication, clôture conseil et situations bloquantes
    if annual_res.validation_status == AnnualAcademicResult.STATUS_DRAFT:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'En attente (MGA provisoire)'
        ev.blocking_code = 'MGA_PROVISIONAL'
        ev.blocking_reason = "Les résultats annuels sont provisoires (non validés). Réinscription bloquée."
        ev.rule_applied = 'MGA_NON_VALIDEE_BLOCAGE'
        return ev

    if annual_res.validation_status == AnnualAcademicResult.STATUS_INCOMPLETE:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'En attente (Résultats incomplets)'
        ev.blocking_code = 'RESULTS_INCOMPLETE'
        ev.blocking_reason = "Les résultats annuels de l'élève sont incomplets. Réinscription bloquée."
        ev.rule_applied = 'RESULTATS_INCOMPLETS_BLOCAGE'
        return ev

    if not annual_res.council_closed:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'Conseil non clôturé'
        ev.blocking_code = 'COUNCIL_NOT_CLOSED'
        ev.blocking_reason = "Le conseil de classe de fin d'année n'est pas encore clôturé. Réinscription bloquée."
        ev.rule_applied = 'CONSEIL_NON_CLOTURE_BLOCAGE'
        return ev

    if annual_res.council_decision == AnnualAcademicResult.DECISION_EXCLU:
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Élève exclu'
        ev.blocking_code = 'STUDENT_EXCLUDED'
        ev.blocking_reason = "Élève exclu par décision du conseil de classe. Réinscription interdite."
        ev.rule_applied = 'DECISION_EXCLUSION'
        return ev

    if annual_res.council_decision == AnnualAcademicResult.DECISION_ABSENT:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'Absent aux évaluations'
        ev.blocking_code = 'ABSENT_EVALUATIONS'
        ev.blocking_reason = "Élève déclaré absent aux évaluations annuelles. Décision du conseil requise."
        ev.rule_applied = 'ABSENT_EVALUATIONS_BLOCAGE'
        return ev

    if annual_res.council_decision == AnnualAcademicResult.DECISION_INTERRUPTION:
        if _readmitted(ev):
            return _match_classes(ev, institute, student_dept, target_session)
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Interruption de scolarité'
        ev.blocking_code = 'INTERRUPTED_SCHOOLING'
        ev.blocking_reason = "Élève en interruption de scolarité. Demandez une dérogation : la direction décide de la réadmission et du niveau."
        ev.rule_applied = 'INTERRUPTION_SCOLARITE'
        return ev

    if annual_res.mga is None:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'En attente (MGA indisponible)'
        ev.blocking_code = 'MGA_MISSING'
        ev.blocking_reason = "Moyenne générale annuelle (MGA) indisponible. Réinscription bloquée."
        ev.rule_applied = 'MGA_ABSENTE_BLOCAGE'
        return ev

    # Filière technique ou professionnelle : seuil saisi par l'école, sinon décision du conseil.
    rule = passage(institute, ev.previous_level, ev.previous_serie, threshold)
    if rule:
        threshold = rule.seuil
    if threshold is None:
        passed = annual_res.council_decision != AnnualAcademicResult.DECISION_REDOUBLANT
    else:
        passed = annual_res.mga >= threshold

    # Vérifier dérogation officielle approuvée (uniquement si activée dans config)
    approved_derogation = None
    if config and config.allow_derogations:
        approved_derogation = ReenrollmentDerogation.objects.filter(
            institute=institute,
            student=student,
            from_session=previous_session,
            to_session=target_session,
            status=ReenrollmentDerogation.STATUS_APPROVED,
        ).first()
    ev.derogation = approved_derogation

    # Secondaire général : le conseil décide dans les limites de la circulaire n° 3027, ou motive son écart.
    from .secondaire import EXAM_LEVELS, Rules, is_repeating
    rules = Rules(institute)
    decision = annual_res.council_decision
    general = (not rule and rules.applies(annual_res.level_code, annual_res.serie, annual_res.classe_label)
               and bool(annual_res.proposed_decision or rules.applies(raw_prev_level)))
    repeating = is_repeating(annual_res)
    justified = general and (
        bool(annual_res.council_reason)
        or (decision == AnnualAcademicResult.DECISION_ADMIS and annual_res.mga >= rules.council and not repeating)
        or (decision == AnnualAcademicResult.DECISION_REDOUBLANT and annual_res.level_code in EXAM_LEVELS)
        or (annual_res.level_code == '3ème' and annual_res.orientation_approved)
    )

    # Détection de résultats contradictoires (MGA vs décision du conseil)
    # Primaire : sous 5/10, l'avis du conseil des maîtres décide (circulaire n°3027 du 11/09/2026).
    council_decides = ev.previous_level in PRIMARY_LEVELS and annual_res.council_decision in (
        AnnualAcademicResult.DECISION_ADMIS, AnnualAcademicResult.DECISION_REDOUBLANT)
    if not approved_derogation and not justified and not council_decides:
        if threshold is None and annual_res.council_decision == AnnualAcademicResult.DECISION_EN_ATTENTE:
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = 'Décision du conseil attendue'
            ev.blocking_code = 'COUNCIL_DECISION_REQUIRED'
            ev.blocking_reason = (
                "Aucune moyenne de passage n'est enregistrée pour cette filière. "
                "Saisissez la décision du conseil ou complétez la filière."
            )
            ev.rule_applied = 'FILIERE_SANS_SEUIL'
            return ev
        if threshold is not None and annual_res.mga >= threshold and annual_res.council_decision == AnnualAcademicResult.DECISION_REDOUBLANT:
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = 'Résultats contradictoires'
            ev.blocking_code = 'CONTRADICTORY_RESULTS'
            ev.blocking_reason = (
                f"Contradiction détectée : MGA = {annual_res.mga}/20 (>= {threshold}) mais décision = Redoublant. "
                "Arbitrage officiel requis avant réinscription."
            )
            ev.rule_applied = 'CONTRADICTION_MGA_CONSEIL'
            return ev
        if threshold is not None and annual_res.mga < threshold and annual_res.council_decision == AnnualAcademicResult.DECISION_ADMIS:
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = 'Résultats contradictoires'
            ev.blocking_code = 'CONTRADICTORY_RESULTS'
            ev.blocking_reason = (
                f"Contradiction détectée : MGA = {annual_res.mga}/20 (< {threshold}) mais décision = Admis. "
                "Une réinscription en classe supérieure sans MGA suffisante exige une dérogation officielle validée."
            )
            ev.rule_applied = 'CONTRADICTION_MGA_CONSEIL'
            return ev

    # 7. Application de la règle de passage automatique (ou dérogation officielle approuvée)
    prev_lvl = ev.previous_level
    next_lvl = rule.suivant if rule else LEVEL_PROGRESSION_MAP.get(prev_lvl)
    if council_decides:
        passed = annual_res.council_decision == AnnualAcademicResult.DECISION_ADMIS
    if general and not approved_derogation:
        if decision in (AnnualAcademicResult.DECISION_ADMIS, AnnualAcademicResult.DECISION_FIN_CYCLE):
            passed = True
        elif decision == AnnualAcademicResult.DECISION_REDOUBLANT:
            passed = False
            if repeating:
                ev.warnings.append('Élève déjà redoublant : la circulaire n° 3027 ne permet pas de tripler.')
        elif prev_lvl == '3ème' and annual_res.orientation_approved:
            passed = True
        elif decision == AnnualAcademicResult.DECISION_EN_ATTENTE:
            blocked = None
            if prev_lvl == 'Terminale' and annual_res.exam_mention:
                blocked = ('EXAM_RESULT_REQUIRED', 'En attente du baccalauréat',
                           'Enregistrez le résultat : fin de cycle si l’élève est admis, sinon la décision prévue en cas d’échec.')
            elif prev_lvl == '3ème' and (not config or config.require_orientation_for_exam_classes):
                blocked = ('ORIENTATION_REQUIRED', "En attente d'orientation (3ème -> 2nde)",
                           'Enregistrez l’orientation de la CNO, sinon la décision prévue en cas d’échec.')
            elif not passed and rules.propose(prev_lvl, annual_res.serie, repeating, annual_res.mga).hold:
                blocked = ('COUNCIL_DECISION_REQUIRED', 'Décision du conseil attendue',
                           'La moyenne annuelle exige une décision du conseil de classe avant la réinscription.')
            if blocked:
                ev.status_badge = 'EN_ATTENTE'
                ev.blocking_code, ev.status_label, ev.blocking_reason = blocked
                ev.rule_applied = f'CIRCULAIRE_3027_{blocked[0]}'
                return ev
    by_council = threshold is None or passed != (annual_res.mga >= threshold)
    criterion = 'DECISION_CONSEIL' if by_council else f"MGA{'>=' if passed else '<'}{threshold}"

    if approved_derogation:
        ev.status_badge = 'ADMIS'
        ev.status_label = ' · '.join(filter(None, ('Dérogation officielle', approved_derogation.official_reference)))
        ev.authorized_level = approved_derogation.requested_level
        ev.authorized_serie = approved_derogation.requested_serie
        ev.rule_applied = f"DEROGATION_APPROUVEE:{approved_derogation.official_reference}"
    elif prev_lvl in TERMINAL_CYCLE_LEVELS or (rule and rule.fin):
        if passed or annual_res.council_decision == AnnualAcademicResult.DECISION_FIN_CYCLE:
            ev.status_badge = 'FIN_CYCLE'
            ev.status_label = f'Fin de cycle ({prev_lvl})'
            ev.blocking_code = 'END_OF_CYCLE'
            ev.blocking_reason = (
                f"L'élève a achevé la classe de {prev_lvl} (MGA {annual_res.mga}/20). "
                "Orientation supérieure ou sortie définitive de l'établissement."
            )
            ev.rule_applied = 'TERMINALE_FIN_DE_CYCLE'
            return ev
        if prev_lvl in TERMINAL_CYCLE_LEVELS and config and not config.allow_terminale_repeat:
            ev.status_badge = 'FIN_CYCLE'
            ev.status_label = 'Fin de cycle (Redoublement non autorisé)'
            ev.blocking_code = 'TERMINALE_REPEAT_DISABLED'
            ev.blocking_reason = "Le redoublement en Terminale n'est pas autorisé dans la configuration actuelle."
            ev.rule_applied = 'TERMINALE_REDOUBLEMENT_INTERDIT'
            return ev
        ev.status_badge = 'REDOUBLANT'
        ev.status_label = f'Redoublant ({prev_lvl})'
        ev.authorized_level = prev_lvl
        ev.authorized_serie = annual_res.oriented_serie or ev.previous_serie
        ev.rule_applied = f"{criterion}_REDOUBLEMENT_{prev_lvl.upper()}"
    elif passed:
        if rule and not next_lvl:
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = 'Durée de la formation à préciser'
            ev.blocking_code = 'TRACK_LENGTH_UNKNOWN'
            ev.blocking_reason = f"Créez la filière de cet élève et indiquez son nombre d'années après {prev_lvl}."
            ev.rule_applied = 'FILIERE_ABSENTE'
            return ev
        # Classes à examen nécessitant admission/orientation (CM2 -> 6ème, 3ème -> 2nde)
        if (
            prev_lvl in EXAM_ORIENTATION_LEVELS
            and (not config or config.require_orientation_for_exam_classes)
            and not annual_res.orientation_approved
        ):
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = f"En attente d'orientation ({prev_lvl} -> {next_lvl})"
            ev.blocking_code = 'ORIENTATION_REQUIRED'
            ev.blocking_reason = (
                f"Classe d'examen ({prev_lvl}) : bien que la MGA soit de {annual_res.mga}/20, "
                f"le passage en {next_lvl} ne peut pas être déduit de la seule MGA et exige une validation officielle d'admission/orientation."
            )
            ev.rule_applied = f"CLASSE_EXAMEN_{prev_lvl}_ORIENTATION_REQUISE"
            return ev

        if not (annual_res.oriented_level or next_lvl):
            ev.status_label = 'En attente (niveau suivant à préciser)'
            ev.blocking_code = 'NEXT_LEVEL_UNKNOWN'
            ev.blocking_reason = (
                f"Le niveau qui suit « {prev_lvl or 'non renseigné'} » n'est pas connu de l'application. "
                "Indiquez le niveau d'orientation dans les résultats annuels de l'élève."
            )
            return ev

        ev.status_badge = 'ADMIS'
        ev.status_label = 'Admis en classe supérieure'
        ev.authorized_level = annual_res.oriented_level or next_lvl or ''
        ev.authorized_serie = annual_res.oriented_serie or (
            ev.previous_serie if ev.authorized_level in ('1ère', 'Terminale') else ''
        )
        if general and prev_lvl == '2nde' and annual_res.serie == 'C' and not annual_res.oriented_serie:
            from .secondaire import SCIENCE_MINIMUM, science_mean
            science = science_mean(student, previous_session, rules.weights(prev_lvl, 'C'))
            if science is None:
                ev.warnings.append('Série de 1ère non vérifiée : moyennes annuelles de mathématiques ou de '
                                   'physique-chimie incomplètes (11 requis pour la 1ère C).')
            else:
                ev.authorized_serie = 'C' if science >= SCIENCE_MINIMUM else 'D'
        if rule and not annual_res.oriented_level and not annual_res.oriented_serie:
            ev.allowed_series = rule.series
            ev.authorized_serie = next(iter(rule.series)) if len(rule.series) == 1 else ''
        ev.rule_applied = f"{criterion}_ADMIS_{prev_lvl}_VERS_{ev.authorized_level}"
    else:
        # MGA < seuil -> Redoublement strictement dans le même niveau
        if config and ev.repeat_count >= config.max_repeats_per_level:
            ev.warnings.append(
                f"Attention : cet élève a déjà cumulé {ev.repeat_count} redoublement(s) (plafond configuré : {config.max_repeats_per_level})."
            )
        ev.status_badge = 'REDOUBLANT'
        ev.status_label = 'Redoublant (Même niveau obligatoire)'
        ev.authorized_level = prev_lvl
        ev.authorized_serie = annual_res.oriented_serie or ev.previous_serie
        ev.rule_applied = f"{criterion}_REDOUBLANT_{prev_lvl}"

    return _match_classes(ev, institute, student_dept, target_session)


def _match_classes(ev, institute, student_dept, target_session):
    # 8. Filtrage strict des classes/départements compatibles dans l'établissement
    from .classes_ecole import decouper, niveaux_par_cycle, par_ordre
    from .school_setup import teaching_types
    scope = Q(institute=institute)
    # Un redoublant peut conserver sa propre classe historique sans établissement.
    if student_dept and student_dept.institute_id is None:
        scope |= Q(pk=student_dept.pk, institute__isnull=True)

    compatible = []
    incompatible = []
    for d in par_ordre(Department.objects.filter(scope)):
        info = _department_capacity_info(d, target_session)
        (compatible if _level_allowed(ev, d.name) else incompatible).append(info)

    ev.compatible_departments = compatible
    ev.incompatible_departments = incompatible
    # Une nouvelle classe peut naître à la réinscription, dans un cycle que l'école enseigne déjà.
    existing = {decouper(info['department'].name) for info in compatible + incompatible}
    known = {level for level, _ in existing}
    # Primaire déclaré : le premier CP1 s'ouvre avec les élèves venus de la grande section.
    small = 'primaire' in teaching_types(institute)
    ev.niveaux_ouvrables = [
        level for levels in niveaux_par_cycle(institute, existing).values()
        if known.intersection(levels) or small and 'CP1' in levels
        for level in levels if _level_allowed(ev, level)]

    if not compatible and not ev.niveaux_ouvrables:
        ev.status_badge = 'BLOQUE'
        ev.status_label = f"Niveau {ev.authorized_level} indisponible"
        ev.blocking_code = 'LEVEL_UNAVAILABLE_IN_SCHOOL'
        ev.blocking_reason = (
            f"Le niveau autorisé « {ev.authorized_level} »"
            f"{(' série ' + ev.authorized_serie) if ev.authorized_serie else ''} "
            f"n'est pas enseigné dans l'établissement {institute.name}."
        )
        return ev

    if compatible and all(c['is_full'] for c in compatible):
        if not ev.niveaux_ouvrables:
            ev.status_badge = 'BLOQUE'
            ev.status_label = 'Classes saturées'
            ev.blocking_code = 'CLASS_CAPACITY_FULL'
            ev.blocking_reason = (
                f"Toutes les classes du niveau « {ev.authorized_level} » ont atteint leur effectif maximal."
            )
            return ev
        ev.warnings.append(
            f"Toutes les classes du niveau « {ev.authorized_level} » sont complètes : choisissez un nouvel indice.")

    ev.can_reenroll = True
    return ev


def _level_allowed(ev, name):
    """La classe ou le niveau correspond-il à la décision de fin d'année ?"""
    level, serie = normalize_level_and_serie(name)
    allowed = ev.authorized_serie.upper()
    return level == ev.authorized_level and (
        (not allowed and (not ev.allowed_series or serie.upper() in ev.allowed_series))
        or (not serie and not level.startswith(('CAP', 'BEP', 'BT', 'BP'))) or serie.upper() == allowed or (allowed in ('A1', 'A2') and serie.upper() == 'A'))


def _log_reenrollment_attempt(ev, requested_level, outcome, user, refusal_reason='', new_enrollment=None, is_collective=False):
    return ReenrollmentAuditLog.objects.create(
        institute=ev.institute,
        student=ev.student,
        previous_enrollment=ev.previous_enrollment,
        new_enrollment=new_enrollment,
        from_session=ev.previous_session,
        to_session=ev.active_session,
        previous_level=ev.previous_level,
        requested_level=requested_level or '',
        authorized_level=ev.authorized_level or '',
        mga_used=ev.mga,
        result_version=ev.annual_result.version if ev.annual_result else 1,
        automatic_decision=ev.status_badge,
        rule_applied=ev.rule_applied or ev.blocking_code,
        outcome=outcome,
        refusal_reason=refusal_reason,
        derogation=ev.derogation,
        performed_by=user,
        is_collective=is_collective,
    )


def execute_reenrollment(
    student,
    institute,
    target_department,
    user,
    classe_indice='',
    target_session=None,
    previous_session=None,
    extra_profile_data=None,
    is_collective=False,
    classe=None,
):
    """
    Exécute la réinscription dans une transaction atomique après recalcul intégral
    côté serveur. Toute tentative illégale (bypass API, redoublant vers niveau supérieur,
    classe pleine, double inscription, autre école) est refusée et journalisée.
    `classe` (niveau, indice) remplace `target_department` : la classe est ouverte si elle n'existe pas.
    """
    ev = evaluate_student_reenrollment(
        student=student,
        institute=institute,
        target_session=target_session,
        previous_session=previous_session,
    )
    from .classes_ecole import decouper, ouvrir_classe
    requested = ' '.join(classe).strip() if classe else target_department.nom_classe if target_department else ''
    req_lvl, _ = normalize_level_and_serie(requested)

    # Blocage si l'élève n'est pas éligible
    if not ev.can_reenroll:
        log = _log_reenrollment_attempt(
            ev,
            requested_level=req_lvl,
            outcome=ReenrollmentAuditLog.OUTCOME_BLOCKED,
            user=user,
            refusal_reason=ev.blocking_reason,
            is_collective=is_collective,
        )
        raise ReenrollmentRuleError(ev.blocking_code or 'BLOCKED', ev.blocking_reason, audit_log=log)

    # Vérifier que la classe/département demandé est STRICTEMENT dans la liste autorisée
    if classe:
        allowed = classe[0] in ev.niveaux_ouvrables
    else:
        allowed = bool(target_department) and target_department.pk in {
            c['department'].pk for c in ev.compatible_departments}
    if not allowed:
        reason = (
            f"Réinscription refusée : l'élève a le statut « {ev.status_label} » "
            f"(MGA {ev.mga}/20) et ne peut être réinscrit qu'en niveau « {ev.authorized_level} »"
            f"{(' série ' + ev.authorized_serie) if ev.authorized_serie else ''}. "
            f"Le niveau demandé « {requested or 'inconnu'} » est interdit."
        )
        log = _log_reenrollment_attempt(
            ev,
            requested_level=req_lvl or requested,
            outcome=ReenrollmentAuditLog.OUTCOME_REFUSED,
            user=user,
            refusal_reason=reason,
            is_collective=is_collective,
        )
        raise ReenrollmentRuleError('INCOMPATIBLE_LEVEL', reason, audit_log=log)

    # Transaction atomique : créer uniquement une nouvelle inscription annuelle (jamais un nouveau Student)
    conflict = None
    with transaction.atomic():
        # Verrouiller l'élève puis la classe : deux validations simultanées ne prennent pas la même place.
        Student._base_manager.select_for_update().get(pk=student.pk)
        if Enrollment.objects.select_for_update().filter(
            student=student,
            academic_session=ev.active_session,
            status__in=('approved', 'completed', 'submitted', 'under_review'),
        ).exists():
            conflict = (
                'ALREADY_REENROLLED',
                f"Double inscription détectée pour {student.admission_student.name} en {ev.active_session}.",
            )
        else:
            if classe:
                # Deux réinscriptions simultanées n'ouvrent pas deux fois la même classe.
                InstituteProfile.objects.select_for_update().get(pk=institute.pk)
                target_department = ouvrir_classe(institute, user, *classe, ev.active_session)
            Department.objects.select_for_update().get(pk=target_department.pk)
            cap_info = _department_capacity_info(target_department, ev.active_session)
            if cap_info['is_full']:
                conflict = (
                    'CLASS_CAPACITY_FULL',
                    f"La classe « {target_department.nom_classe} » a atteint sa capacité maximale "
                    f"({cap_info['enrolled']}/{cap_info['capacity']} élèves).",
                )
            else:
                level, index = classe or decouper(target_department.name)
                new_enr, audit = _apply_reenrollment(
                    ev, target_department, user, classe_indice, extra_profile_data, is_collective,
                    (level, index) if classe or index else None,
                )
    if conflict:
        # Journaliser hors transaction : la trace du refus doit être conservée.
        log = _log_reenrollment_attempt(
            ev, requested_level=req_lvl, outcome=ReenrollmentAuditLog.OUTCOME_REFUSED,
            user=user, refusal_reason=conflict[1], is_collective=is_collective,
        )
        raise ReenrollmentRuleError(*conflict, audit_log=log)
    return new_enr, audit, ev


def _apply_reenrollment(ev, target_department, user, classe_indice, extra_profile_data, is_collective, configured):
    """Écritures de la réinscription, dans la transaction ouverte par `execute_reenrollment`."""
    student, institute = ev.student, ev.institute
    enr_level_code = enrollment_level(ev.authorized_level) or '6eme'
    prev_enr_code = enrollment_level(ev.previous_level) or ''
    # Figer ce qui reste dû avant de changer l'élève de classe et d'année.
    from .finance_lists import carry_balance
    carry_balance(institute, student, ev.active_session)
    adm = student.admission_student
    ext, _ = StudentExtendedProfile.objects.get_or_create(student=student)

    if extra_profile_data:
        for k, v in extra_profile_data.items():
            if hasattr(ext, k) and v is not None:
                setattr(ext, k, v)

    new_enr = Enrollment.objects.create(
        previous_school=ext.etablissement_anterieur,
        orphan_status={'NON': 'none', 'DEUX': 'full'}.get(ext.statut_orphelin, 'partial'),
        is_scholarship={'Boursier': 'full', 'Demi-Boursier': 'partial'}.get(ext.regime_bourse, 'none'),
        institute=institute,
        student=student,
        admission_student=adm,
        enrollment_type='re',
        status='approved',
        academic_session=ev.active_session,
        department=target_department,
        level=enr_level_code,
        semester=student.semester,
        full_name=adm.name,
        fathers_name=adm.fathers_name,
        mothers_name=adm.mothers_name,
        gender='F' if str(adm.gender).lower().startswith('f') else 'M',
        date_of_birth=getattr(adm, 'date_of_birth', None),
        place_of_birth=ext.lieu_naissance or '',
        nationality=ext.nationalite or 'IVOIRIENNE',
        current_address=adm.current_address or '',
        permanent_address=adm.permanent_address or '',
        mobile_number=student.guardian_mobile or adm.mobile_number or '',
        previous_level=prev_enr_code,
        gpa=ev.mga,
        assigned_status='Y' if ext.statut_affecte == 'Affecté' else 'N',
        approved_by=user,
        approved_at=timezone.now(),
        created_by=user,
    )

    # Mise à jour de la fiche permanente Student (sans créer de doublon)
    adm.choosen_department = target_department
    adm.department_choice = target_department
    adm.admitted = True
    adm.save(update_fields=['choosen_department', 'department_choice', 'admitted'])

    from .classes_ecole import lot_annuel
    student.ac_session = ev.active_session
    student.batch = lot_annuel(target_department, ev.active_session)
    student.is_dropped = False
    student.is_alumni = False
    student.save(update_fields=['ac_session', 'batch', 'is_dropped', 'is_alumni'])

    ext.classe_anterieure = ev.previous_classe or ev.previous_level
    ext.moyenne_passee = ev.mga
    if configured:
        ext.niveau_label, ext.classe_indice = configured
    else:
        ext.niveau_label = target_department.nom_classe
        if classe_indice:
            ext.classe_indice = classe_indice
    ext.est_redoublant = (ev.status_badge == 'REDOUBLANT')
    ext.save()

    audit = _log_reenrollment_attempt(
        ev,
        requested_level=ev.authorized_level,
        outcome=ReenrollmentAuditLog.OUTCOME_APPROVED,
        user=user,
        new_enrollment=new_enr,
        is_collective=is_collective,
    )
    return new_enr, audit


PREVIEW_LIMIT = 200


def reenrollment_candidates(institute, previous_session, previous_department_id=None):
    """Élèves de cette école inscrits l'année précédente, réinscrits compris."""
    enrolled = Enrollment.objects.filter(
        institute=institute, academic_session=previous_session, status__in=('approved', 'completed'),
        student__isnull=False,
    ).values('student_id')
    qs = school_alumni(institute).filter(
        Q(pk__in=enrolled) | Q(ac_session=previous_session, is_dropped=False))
    if previous_department_id:
        qs = qs.filter(
            Q(admission_student__choosen_department_id=previous_department_id)
            | Q(enrollments__department_id=previous_department_id, enrollments__academic_session=previous_session)
        )
    return qs.distinct()


def preview_collective_reenrollment(institute, previous_department_id=None, target_session=None, previous_session=None):
    """
    Prépare l'aperçu de réinscription collective par niveau/classe :
    sépare automatiquement admis, redoublants, en attente/bloqués et déjà réinscrits.
    """
    if target_session is None or previous_session is None:
        auto_active, auto_prev = get_active_and_previous_sessions(institute)
        target_session = target_session or auto_active
        previous_session = previous_session or auto_prev

    if not previous_session:
        return {'admis': [], 'redoublants': [], 'bloques': [], 'deja_reinscrits': []}

    qs = reenrollment_candidates(institute, previous_session, previous_department_id).select_related(
        'admission_student__choosen_department', 'extended_profile')

    buckets = {'admis': [], 'redoublants': [], 'bloques': [], 'deja_reinscrits': []}
    for st in qs.order_by('admission_student__name', 'pk')[:PREVIEW_LIMIT]:
        ev = evaluate_student_reenrollment(
            student=st,
            institute=institute,
            target_session=target_session,
            previous_session=previous_session,
        )
        if ev.is_already_reenrolled:
            buckets['deja_reinscrits'].append(ev)
        elif ev.can_reenroll and ev.status_badge == 'ADMIS':
            buckets['admis'].append(ev)
        elif ev.can_reenroll and ev.status_badge == 'REDOUBLANT':
            buckets['redoublants'].append(ev)
        else:
            buckets['bloques'].append(ev)
    return buckets


def school_alumni(institute):
    """Inclut les anciens dossiers sans école sur la classe si l'école détient le bilan ou l'inscription."""
    if not institute:
        return Student._base_manager.none()
    results = AnnualAcademicResult.objects.filter(institute=institute).values('student_id')
    enrollments = Enrollment.objects.filter(institute=institute).exclude(status='rejected').values('student_id')
    return Student._base_manager.filter(
        Q(admission_student__choosen_department__institute=institute)
        | (Q(admission_student__choosen_department__institute__isnull=True)
           & (Q(pk__in=results) | Q(pk__in=enrollments)))
    )
