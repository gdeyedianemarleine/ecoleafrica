"""
Moteur métier intelligent, atomique et sécurisé de réinscription des anciens élèves
basé sur la Moyenne Générale Annuelle (MGA), les règles configurables par établissement,
les 17 situations particulières, les dérogations contrôlées et la journalisation complète.
"""

from dataclasses import dataclass, field
from decimal import Decimal
import re

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from django_school_management.academics.models import AcademicSession, Batch, Department
from django_school_management.result.models import Result
from django_school_management.students.models import Enrollment, Student

from .school_setup import configured_classes
from .models import (
    AnnualAcademicResult,
    ClassCapacity,
    EXAM_ORIENTATION_LEVELS,
    LEVEL_PROGRESSION_MAP,
    PromotionRuleConfig,
    ReenrollmentAuditLog,
    ReenrollmentDerogation,
    StudentExtendedProfile,
    StudentTransferRequest,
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
CANONICAL_TO_ENROLLMENT_LEVEL = {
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


def normalize_level_and_serie(raw_label):
    """
    Normalise un libellé libre (ex: '6ème A', '3eme 2', '2nde C', 'Tle D', 'CP1')
    en couple (niveau_canonique, serie).
    """
    if not raw_label:
        return '', ''
    txt = str(raw_label).strip()
    upper = txt.upper()

    # Extraire série éventuelle (A1, A2, A, B, C, D, F2, G1, G2)
    serie = ''
    serie_match = re.search(r'\b(A1|A2|F2|G1|G2|A|B|C|D)\b', upper)
    if serie_match and any(k in upper for k in ('2NDE', '2E', 'SECONDE', '1ERE', '1ÈRE', 'PREMIERE', 'TLE', 'TERM')):
        serie = serie_match.group(1)

    patterns = [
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


def compute_student_trimester_averages(student, academic_session=None, coeff_map=None):
    """Calcule les moyennes avec le même barème de niveau que les bulletins."""
    from .coefficients import weights_for

    department = student.admission_student.choosen_department
    dept_id = department.pk if department else None
    if coeff_map is None:
        coeff_map = weights_for(department.institute) if department and department.institute_id else {}

    marks = Result.objects.all()
    if academic_session and academic_session.pk != student.ac_session_id:
        marks = Result.every_year.filter(ac_session=academic_session)
    res_qs = marks.filter(student=student).select_related('semester', 'scale_record')
    by_trim = {1: [], 2: [], 3: []}
    for r in res_qs:
        t_num = getattr(r.semester, 'number', 1)
        if t_num not in by_trim:
            t_num = 1
        val_20 = float(r.scale_record.normalized_20) if hasattr(r, 'scale_record') else float(r.total_marks or 0)
        c_val = float(coeff_map.get((dept_id, r.subject_id), 1))
        by_trim[t_num].append((val_20, c_val))

    avgs = {}
    for t_num in (1, 2, 3):
        items = by_trim[t_num]
        if items:
            tw = sum(v * c for v, c in items)
            tc = sum(c for _, c in items)
            avgs[t_num] = Decimal(str(round(tw / tc, 2))) if tc > 0 else None
        else:
            avgs[t_num] = None

    present = [v for v in (avgs[1], avgs[2], avgs[3]) if v is not None]
    mga = Decimal(str(round(sum(float(v) for v in present) / len(present), 2))) if present else None
    return avgs[1], avgs[2], avgs[3], mga


def compute_and_sync_annual_results(institute, academic_session, user=None, publish=False):
    """
    Calcule/synchronise les AnnualAcademicResult pour tous les élèves d'une session
    à partir des notes enregistrées, en calculant rang annuel et effectif par niveau.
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

    from .bulletins import ranks
    from .coefficients import weights_for
    coeff_map = weights_for(institute) if institute else None
    created_or_updated = []
    by_level = {}
    for st in students:
        ext = getattr(st, 'extended_profile', None)
        dept = st.admission_student.choosen_department
        raw_lvl = (ext.niveau_label if ext and ext.niveau_label else '') or (dept.name if dept else '')
        canon_lvl, serie = normalize_level_and_serie(raw_lvl)
        if canon_lvl not in LEVEL_PROGRESSION_MAP:
            canon_lvl = '6ème'
        t1, t2, t3, mga = compute_student_trimester_averages(st, academic_session, coeff_map)
        classe_lbl = f"{dept.name if dept else canon_lvl} {ext.classe_indice if ext else ''}".strip()

        previous = existing.get(st.pk)
        if previous and (
            previous.validation_status == AnnualAcademicResult.STATUS_CORRECTED
            or (previous.validation_status == AnnualAcademicResult.STATUS_VALIDATED and not publish)
            or (mga is None and previous.mga is not None)
        ):
            # Un résultat corrigé, déjà publié ou saisi sans notes n'est jamais recalculé.
            by_level.setdefault(previous.level_code, []).append(previous)
            continue

        if mga is None or sum(v is not None for v in (t1, t2, t3)) < periods:
            decision = AnnualAcademicResult.DECISION_EN_ATTENTE
            val_status = AnnualAcademicResult.STATUS_INCOMPLETE
        elif canon_lvl in TERMINAL_CYCLE_LEVELS and mga >= config.passing_threshold:
            decision = AnnualAcademicResult.DECISION_FIN_CYCLE
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        elif mga >= config.passing_threshold:
            decision = AnnualAcademicResult.DECISION_ADMIS
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        else:
            decision = AnnualAcademicResult.DECISION_REDOUBLANT
            val_status = AnnualAcademicResult.STATUS_VALIDATED if publish else AnnualAcademicResult.STATUS_DRAFT
        if previous and previous.council_decision in human_decisions:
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
                'council_decision': decision,
                'council_closed': final,
                'validation_status': val_status,
                'validated_by': user if final else None,
                'validated_at': timezone.now() if final else None,
            },
        )
        by_level.setdefault(canon_lvl, []).append(res_obj)
        created_or_updated.append(res_obj)

    # Calcul des rangs annuels et effectifs par niveau
    for lvl_objs in by_level.values():
        # Même classement que les bulletins : ex æquo au même rang, année incomplète non classée.
        order = ranks({o.pk: o.mga for o in lvl_objs if o.mga is not None
                       and o.validation_status != AnnualAcademicResult.STATUS_INCOMPLETE})
        size = len(lvl_objs)
        for obj in lvl_objs:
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


def class_headcount(dept, session, exclude=None):
    """Élèves non retirés de la classe, ou dossiers approuvés sans fiche élève, comme au catalogue des classes."""
    pending = Enrollment.objects.filter(
        department=dept, academic_session=session, status__in=('approved', 'completed'), student=None,
    ).count()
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
    outgoing_transfer = StudentTransferRequest.objects.filter(
        student=student,
        from_institute=institute,
        status=StudentTransferRequest.STATUS_APPROVED,
    ).first()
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
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Interruption de scolarité' if older_exists else 'Non inscrit N-1'
        ev.blocking_code = 'INTERRUPTED_SCHOOLING' if older_exists else 'NO_PREVIOUS_ENROLLMENT'
        ev.blocking_reason = (
            f"Élève revenant après une interruption de scolarité (aucune inscription effective en {previous_session}). "
            "Procédure de réadmission administrative requise."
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
    ev.previous_classe = annual_res.classe_label or ev.previous_classe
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
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Interruption de scolarité'
        ev.blocking_code = 'INTERRUPTED_SCHOOLING'
        ev.blocking_reason = "Élève en interruption de scolarité. Réadmission manuelle par la direction requise."
        ev.rule_applied = 'INTERRUPTION_SCOLARITE'
        return ev

    if annual_res.mga is None:
        ev.status_badge = 'EN_ATTENTE'
        ev.status_label = 'En attente (MGA indisponible)'
        ev.blocking_code = 'MGA_MISSING'
        ev.blocking_reason = "Moyenne générale annuelle (MGA) indisponible. Réinscription bloquée."
        ev.rule_applied = 'MGA_ABSENTE_BLOCAGE'
        return ev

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

    # Détection de résultats contradictoires (MGA vs décision du conseil)
    if not approved_derogation:
        if annual_res.mga >= threshold and annual_res.council_decision == AnnualAcademicResult.DECISION_REDOUBLANT:
            ev.status_badge = 'EN_ATTENTE'
            ev.status_label = 'Résultats contradictoires'
            ev.blocking_code = 'CONTRADICTORY_RESULTS'
            ev.blocking_reason = (
                f"Contradiction détectée : MGA = {annual_res.mga}/20 (>= {threshold}) mais décision = Redoublant. "
                "Arbitrage officiel requis avant réinscription."
            )
            ev.rule_applied = 'CONTRADICTION_MGA_CONSEIL'
            return ev
        if annual_res.mga < threshold and annual_res.council_decision == AnnualAcademicResult.DECISION_ADMIS:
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
    next_lvl = LEVEL_PROGRESSION_MAP.get(prev_lvl)

    if approved_derogation:
        ev.status_badge = 'ADMIS'
        ev.status_label = f"Dérogation officielle ({approved_derogation.official_reference})"
        ev.authorized_level = approved_derogation.requested_level
        ev.authorized_serie = approved_derogation.requested_serie
        ev.rule_applied = f"DEROGATION_APPROUVEE:{approved_derogation.official_reference}"
    elif prev_lvl in TERMINAL_CYCLE_LEVELS:
        if annual_res.mga >= threshold or annual_res.council_decision == AnnualAcademicResult.DECISION_FIN_CYCLE:
            ev.status_badge = 'FIN_CYCLE'
            ev.status_label = 'Fin de cycle (Terminale)'
            ev.blocking_code = 'END_OF_CYCLE'
            ev.blocking_reason = (
                f"L'élève a achevé la classe de Terminale (MGA {annual_res.mga}/20). "
                "Orientation supérieure ou sortie définitive de l'établissement."
            )
            ev.rule_applied = 'TERMINALE_FIN_DE_CYCLE'
            return ev
        if config and not config.allow_terminale_repeat:
            ev.status_badge = 'FIN_CYCLE'
            ev.status_label = 'Fin de cycle (Redoublement non autorisé)'
            ev.blocking_code = 'TERMINALE_REPEAT_DISABLED'
            ev.blocking_reason = "Le redoublement en Terminale n'est pas autorisé dans la configuration actuelle."
            ev.rule_applied = 'TERMINALE_REDOUBLEMENT_INTERDIT'
            return ev
        ev.status_badge = 'REDOUBLANT'
        ev.status_label = 'Redoublant (Terminale)'
        ev.authorized_level = 'Terminale'
        ev.authorized_serie = annual_res.oriented_serie or ev.previous_serie
        ev.rule_applied = f"MGA<{threshold}_REDOUBLEMENT_TERMINALE"
    elif annual_res.mga >= threshold:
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

        ev.status_badge = 'ADMIS'
        ev.status_label = 'Admis en classe supérieure'
        ev.authorized_level = annual_res.oriented_level or next_lvl or ''
        ev.authorized_serie = annual_res.oriented_serie or (
            ev.previous_serie if ev.authorized_level in ('1ère', 'Terminale') else ''
        )
        ev.rule_applied = f"MGA>={threshold}_ADMIS_{prev_lvl}_VERS_{ev.authorized_level}"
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
        ev.rule_applied = f"MGA<{threshold}_REDOUBLANT_{prev_lvl}"

    # 8. Filtrage strict des classes/départements compatibles dans l'établissement
    plan = configured_classes(institute)
    scope = Q(institute=institute)
    # Sans plan, un redoublant peut conserver sa propre classe historique sans établissement.
    if not plan and student_dept and student_dept.institute_id is None:
        scope |= Q(pk=student_dept.pk, institute__isnull=True)
    inst_depts = Department.objects.filter(scope).order_by('name')

    compatible = []
    incompatible = []
    for d in inst_depts:
        configured = plan.get(d.name.split(' · ')[0])
        if plan and not configured:
            continue
        d_lvl, d_serie = normalize_level_and_serie(configured[0] if configured else d.name)
        is_lvl_match = (d_lvl == ev.authorized_level)
        is_serie_match = (
            not ev.authorized_serie
            or not d_serie
            or d_serie.upper() == ev.authorized_serie.upper()
            or (ev.authorized_serie.upper() in ('A1', 'A2') and d_serie.upper() == 'A')
        )
        info = _department_capacity_info(d, target_session)
        info["configured_class"] = configured
        if is_lvl_match and is_serie_match:
            compatible.append(info)
        else:
            incompatible.append(info)

    ev.compatible_departments = compatible
    ev.incompatible_departments = incompatible

    if not compatible:
        ev.status_badge = 'BLOQUE'
        ev.status_label = f"Niveau {ev.authorized_level} indisponible"
        ev.blocking_code = 'LEVEL_UNAVAILABLE_IN_SCHOOL'
        ev.blocking_reason = (
            f"Le niveau autorisé « {ev.authorized_level} »"
            f"{(' série ' + ev.authorized_serie) if ev.authorized_serie else ''} "
            f"n'est pas disponible dans l'établissement {institute.name}."
        )
        return ev

    if all(c['is_full'] for c in compatible):
        ev.status_badge = 'BLOQUE'
        ev.status_label = 'Classes saturées'
        ev.blocking_code = 'CLASS_CAPACITY_FULL'
        ev.blocking_reason = (
            f"Toutes les classes du niveau « {ev.authorized_level} » ont atteint leur effectif maximal."
        )
        return ev

    ev.can_reenroll = True
    return ev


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
):
    """
    Exécute la réinscription dans une transaction atomique après recalcul intégral
    côté serveur. Toute tentative illégale (bypass API, redoublant vers niveau supérieur,
    classe pleine, double inscription, autre école) est refusée et journalisée.
    """
    ev = evaluate_student_reenrollment(
        student=student,
        institute=institute,
        target_session=target_session,
        previous_session=previous_session,
    )
    req_lvl, _ = normalize_level_and_serie(target_department.name if target_department else '')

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
    allowed_map = {c['department'].pk: c for c in ev.compatible_departments}
    if not target_department or target_department.pk not in allowed_map:
        reason = (
            f"Réinscription refusée : l'élève a le statut « {ev.status_label} » "
            f"(MGA {ev.mga}/20) et ne peut être réinscrit qu'en niveau « {ev.authorized_level} »"
            f"{(' série ' + ev.authorized_serie) if ev.authorized_serie else ''}. "
            f"Le niveau demandé « {target_department.name if target_department else 'inconnu'} » est interdit."
        )
        log = _log_reenrollment_attempt(
            ev,
            requested_level=req_lvl or (target_department.name if target_department else ''),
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
        Department.objects.select_for_update().get(pk=target_department.pk)
        cap_info = _department_capacity_info(target_department, ev.active_session)
        if Enrollment.objects.select_for_update().filter(
            student=student,
            academic_session=ev.active_session,
            status__in=('approved', 'completed', 'submitted', 'under_review'),
        ).exists():
            conflict = (
                'ALREADY_REENROLLED',
                f"Double inscription détectée pour {student.admission_student.name} en {ev.active_session}.",
            )
        elif cap_info['is_full']:
            conflict = (
                'CLASS_CAPACITY_FULL',
                f"La classe « {target_department.name} » a atteint sa capacité maximale "
                f"({cap_info['enrolled']}/{cap_info['capacity']} élèves).",
            )
        else:
            new_enr, audit = _apply_reenrollment(
                ev, target_department, user, classe_indice, extra_profile_data, is_collective,
                allowed_map[target_department.pk]['configured_class'],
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
    enr_level_code = CANONICAL_TO_ENROLLMENT_LEVEL.get(ev.authorized_level, '6eme')
    prev_enr_code = CANONICAL_TO_ENROLLMENT_LEVEL.get(ev.previous_level, '')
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

    target_batch, _ = Batch.objects.get_or_create(
        year=ev.active_session,
        department=target_department,
        defaults={'number': 1 if configured else target_department.code},
    )
    student.ac_session = ev.active_session
    student.batch = target_batch
    student.is_dropped = False
    student.is_alumni = False
    student.save(update_fields=['ac_session', 'batch', 'is_dropped', 'is_alumni'])

    ext.classe_anterieure = ev.previous_classe or ev.previous_level
    ext.moyenne_passee = ev.mga
    if configured:
        ext.niveau_label, ext.classe_indice = configured
    else:
        ext.niveau_label = target_department.name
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

    enr_student_ids = set(
        Enrollment.objects.filter(
            institute=institute,
            academic_session=previous_session,
            status__in=('approved', 'completed'),
            student__isnull=False,
        ).values_list('student_id', flat=True)
    )
    qs = Student._base_manager.filter(
        Q(pk__in=enr_student_ids) | Q(ac_session=previous_session, is_dropped=False)
    ).select_related('admission_student__choosen_department', 'extended_profile').distinct()

    if previous_department_id:
        qs = qs.filter(
            Q(admission_student__choosen_department_id=previous_department_id)
            | Q(enrollments__department_id=previous_department_id, enrollments__academic_session=previous_session)
        ).distinct()

    buckets = {'admis': [], 'redoublants': [], 'bloques': [], 'deja_reinscrits': []}
    for st in qs.order_by('admission_student__name')[:200]:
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
