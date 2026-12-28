"""Fin d'année du secondaire général : circulaire n° 3027/MENAET/DPFC du 11/09/2026.

Le moteur propose, le conseil de classe décide. Le primaire, le technique et le professionnel ne sont pas concernés.
"""
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from django_school_management.result.models import Result
from .disciplines import identify
from .models import AnnualAcademicResult as Annual, PromotionRuleConfig
from .planning import selected
from .school_profile import SchoolConfiguration

FIRST_CYCLE = ('6ème', '5ème', '4ème', '3ème')
SECOND_CYCLE = ('2nde', '1ère', 'Terminale')
EXAM_LEVELS = ('3ème', 'Terminale')
# Ces séries du lycée relèvent du technique : la circulaire n° 3027 ne les couvre pas.
TECHNICAL = re.compile(r'\b(?:2\s*(?:NDE|DE)|SECONDE|1\s*[EÈ]RE|PREMI[EÈ]RE|TLE|TERMINALE)\s+(?:AB|[BEFGHT]\d?)\b')
SCIENCE_MINIMUM = Decimal(11)
ADVICE = 'avis'
PROPOSALS = {**dict(Annual.COUNCIL_DECISION_CHOICES), ADVICE: 'Avis du conseil requis',
             Annual.DECISION_EXCLU: 'Exclusion de l’établissement'}


def rounded(value):
    return value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def provisional(values, weights):
    """Moyenne des seuls trimestres connus, à présenter comme provisoire s'il en manque un."""
    known = [(Decimal(v), w) for v, w in zip(values, weights) if v is not None]
    return rounded(sum(v * w for v, w in known) / sum(w for _, w in known)) if known else None


@dataclass
class Proposal:
    decision: str
    note: str
    hold: bool = False  # le conseil doit se prononcer avant toute publication
    mention: str = ''
    level: str = ''
    serie: str = ''


class Rules:
    def __init__(self, institute, config=None):
        self.config = (config or (PromotionRuleConfig.objects.filter(institute=institute).first() if institute else None)
                       or PromotionRuleConfig())
        self.general = not (institute and SchoolConfiguration.objects.filter(
            institute=institute, enseignement__in=('technique', 'professionnel')).exists())
        self.passing = self.config.passing_threshold
        standard = self.passing == 10
        council, exclusion = self.config.council_threshold, self.config.exclusion_threshold
        # Une école qui a changé son seuil d'admission garde sa règle simple tant qu'elle n'a pas fixé les autres.
        self.council = council if council is not None else Decimal('9.50') if standard else self.passing
        self.exclusion = exclusion if exclusion is not None else Decimal('8.50') if standard else Decimal(0)

    def applies(self, *labels):
        from .services_reinscription import normalize_level_and_serie
        text = ' '.join(str(label) for label in labels if label)
        return (self.general and normalize_level_and_serie(text)[0] in FIRST_CYCLE + SECOND_CYCLE
                and not TECHNICAL.search(text.upper()))

    def weights(self, *labels):
        return (1, 2, 2) if self.applies(*labels) and self.config.annual_weighting == '122' else (1, 1, 1)

    def propose(self, level, serie, repeating, mga, oriented=False, science=None):
        if mga is None:
            return Proposal(Annual.DECISION_EN_ATTENTE, 'Les trois moyennes trimestrielles sont requises.', True)
        excluded = bool(self.exclusion) and (repeating or mga < self.exclusion)
        why = 'élève déjà redoublant' if repeating else f'moyenne inférieure à {self.exclusion}'
        if level in EXAM_LEVELS:
            if level == 'Terminale' and not self.config.allow_terminale_repeat:
                excluded, why = True, 'redoublement en Terminale fermé par l’école'
            mention = 'exclu' if excluded else 'redouble'
            if level == '3ème' and oriented:
                return Proposal(Annual.DECISION_ORIENTE, 'Orienté par la CNO.', mention=mention, level='2nde')
            exam = 'l’orientation de la CNO' if level == '3ème' else 'le résultat du baccalauréat'
            outcome = f'exclusion ({why})' if excluded else 'redoublement'
            return Proposal(Annual.DECISION_EN_ATTENTE, f'En attente : {exam}. En cas d’échec : {outcome}.',
                            excluded, mention)
        if mga >= self.passing:
            return self._admitted(level, serie, science)
        if repeating and excluded:
            return Proposal(Annual.DECISION_EXCLU, 'Moins de la moyenne d’admission et déjà redoublant : ne peut pas tripler.', True)
        if mga >= self.council:
            note = f'Moyenne entre {self.council} et {self.passing} : le conseil se prononce.'
            if level in SECOND_CYCLE:
                note = (f'Moyenne entre {self.council} et {self.passing} : admission si la moyenne pondérée est obtenue '
                        'dans les matières spécifiques de la série, à vérifier par le conseil.')
            return Proposal(ADVICE, note, True)
        if excluded:
            return Proposal(Annual.DECISION_EXCLU, f'Moyenne inférieure à {self.exclusion}. '
                            'Test d’entrée possible dans l’enseignement technique ou professionnel.', True)
        return Proposal(Annual.DECISION_REDOUBLANT, f'Moyenne inférieure à {self.passing}.')

    @staticmethod
    def _admitted(level, serie, science):
        proposal = Proposal(Annual.DECISION_ADMIS, 'Moyenne d’admission atteinte.')
        if level == '2nde' and serie == 'C':
            proposal.level = '1ère'
            if science is None:
                proposal.hold = True
                proposal.note = 'Admis. Série à fixer : moyennes annuelles de mathématiques ou de physique-chimie incomplètes.'
            else:
                proposal.serie = 'C' if science >= SCIENCE_MINIMUM else 'D'
                proposal.note = (f'Admis en 1ère {proposal.serie} : moyenne maths et physique-chimie '
                                 f'{rounded(science)} (11 requis pour la 1ère C).')
        elif level == '1ère' and serie == 'C':
            proposal.level, proposal.serie = 'Terminale', 'C'
            proposal.note = 'Admis en Terminale C, sauf avis contraire du conseil.'
        return proposal

    def for_result(self, row):
        """Proposition pour un résultat annuel, ou None hors du secondaire général."""
        if not self.applies(row.level_code, row.serie, row.classe_label):
            return None
        science = None
        if row.level_code == '2nde' and row.serie == 'C':
            science = science_mean(row.student, row.academic_session, self.weights(row.level_code, row.serie))
        complete = None not in (row.avg_t1, row.avg_t2, row.avg_t3)
        # Une moyenne annuelle saisie à la main par l'école reste valable sans détail des trimestres.
        unknown = {row.avg_t1, row.avg_t2, row.avg_t3} == {None}
        return self.propose(row.level_code, row.serie, is_repeating(row), row.mga if complete or unknown else None,
                            row.orientation_approved, science)


def is_repeating(row):
    profile = getattr(row.student, 'extended_profile', None)
    # La fiche décrit l'année en cours de l'élève : elle ne vaut pas pour une année passée.
    current = row.student.ac_session_id == row.academic_session_id
    return bool(row.repeat_count or (current and profile and profile.est_redoublant))


def science_mean(student, session, weights):
    """(Moyenne annuelle de mathématiques + moyenne annuelle de physique-chimie) / 2, ou None si incomplet."""
    marks = Result.objects.all()
    if session and session.pk != student.ac_session_id:
        marks = Result.every_year.filter(ac_session=session)
    found = defaultdict(dict)
    for row in marks.filter(student=student).select_related('subject', 'semester', 'scale_record'):
        entry = identify(row.subject.name)
        score = row.scale_record.normalized_20 if hasattr(row, 'scale_record') else row.total_marks
        if entry and entry.code in (105, 106) and score is not None:
            found[entry.code][row.semester.number] = score
    if any({1, 2, 3} - found[code].keys() for code in (105, 106)):
        return None
    return sum(provisional([found[code][n] for n in (1, 2, 3)], weights) for code in (105, 106)) / 2


def needs_reason(proposal, decision, mention='', serie=''):
    """Le conseil garde le dernier mot ; s'il s'écarte de la proposition, il dit pourquoi."""
    if proposal is None:
        return False
    if mention and mention != proposal.mention or serie and proposal.serie and serie != proposal.serie:
        return True
    if proposal.decision == Annual.DECISION_EN_ATTENTE:  # 3ème et Terminale : l'examen tranche
        return (decision == Annual.DECISION_REDOUBLANT and proposal.mention == 'exclu'
                or decision == Annual.DECISION_EXCLU and proposal.mention == 'redouble')
    return decision != proposal.decision


def trace(row, user, decision, reason):
    """Garder chaque arbitrage, daté et signé."""
    label = dict(Annual.COUNCIL_DECISION_CHOICES)[decision]
    who = user.get_full_name() or user.get_username()
    line = f'{timezone.localdate():%d/%m/%Y} · {who} · {label} : {reason}'
    row.council_reason = f'{row.council_reason}\n{line}'.strip()


def pending(institute):
    rows = Annual.objects.filter(
        institute=institute, council_closed=False, validation_status=Annual.STATUS_DRAFT, mga__isnull=False,
    ).exclude(proposed_decision='').select_related('student__admission_student', 'student__extended_profile',
                                                   'academic_session')
    return rows.order_by('-academic_session__year', 'level_code', 'classe_label', 'student__admission_student__name')


def pending_forms(institute, limit=30):
    page = list(pending(institute)[:limit])
    for row in page:
        choices = [Annual.DECISION_ADMIS, Annual.DECISION_REDOUBLANT, Annual.DECISION_EXCLU, Annual.DECISION_INTERRUPTION]
        if row.level_code in EXAM_LEVELS:
            choices[0] = Annual.DECISION_ORIENTE if row.level_code == '3ème' else Annual.DECISION_FIN_CYCLE
            choices.insert(0, Annual.DECISION_EN_ATTENTE)
        labels = dict(Annual.COUNCIL_DECISION_CHOICES)
        row.choices = [(key, 'En attente de l’examen ou de l’orientation' if key == Annual.DECISION_EN_ATTENTE
                        else labels[key]) for key in choices]
        row.proposal_label = PROPOSALS.get(row.proposed_decision, '')
        row.is_exam = row.level_code in EXAM_LEVELS
        row.picks_serie = row.level_code == '2nde'
        row.repeating = is_repeating(row)
    return page


@transaction.atomic
def decide(request, institute):
    """Clôturer la décision d'un élève : la moyenne calculée n'est pas modifiable ici."""
    row = selected(pending(institute).select_for_update(of=('self',)), request.POST.get('result_id'))
    decision = request.POST.get('decision', '')
    mention = request.POST.get('mention', '') if row.level_code in EXAM_LEVELS else ''
    serie = request.POST.get('serie', '').strip().upper()
    reason = request.POST.get('reason', '').strip()[:500]
    if (decision not in dict(Annual.COUNCIL_DECISION_CHOICES) or mention and mention not in dict(Annual.MENTIONS)
            or serie not in ('', 'A', 'A1', 'A2', 'C', 'D')):
        raise ValidationError('Choisissez la décision du conseil.')
    proposal = Rules(institute).for_result(row)
    if decision == Annual.DECISION_EN_ATTENTE and row.level_code not in EXAM_LEVELS:
        raise ValidationError('Choisissez la décision du conseil.')
    if row.level_code in EXAM_LEVELS:
        mention = mention or (proposal.mention if proposal else '')
        if not mention:
            raise ValidationError('Précisez la mention en cas d’échec, obligatoire en 3ème et en Terminale.')
    admitted = decision in (Annual.DECISION_ADMIS, Annual.DECISION_ORIENTE)
    if not admitted:
        serie = ''
    elif row.level_code == '2nde' and row.serie == 'C' and not (serie or proposal and proposal.serie):
        raise ValidationError('Choisissez la série de 1ère.')
    if needs_reason(proposal, decision, mention, serie) and not reason:
        raise ValidationError('Indiquez le motif : la décision diffère de la proposition calculée.')
    if admitted:
        from .models import LEVEL_PROGRESSION_MAP
        row.oriented_level = LEVEL_PROGRESSION_MAP.get(row.level_code) or ''
        row.oriented_serie = serie or (proposal.serie if proposal else '') or row.oriented_serie
        row.orientation_approved = bool(row.oriented_level)
    else:
        row.oriented_level = row.oriented_serie = ''
        row.orientation_approved = False
    if reason:
        trace(row, request.user, decision, reason)
    row.council_decision, row.exam_mention, row.council_closed = decision, mention, True
    row.validation_status = Annual.STATUS_VALIDATED
    row.validated_by, row.validated_at = request.user, timezone.now()
    row.save()
    messages.success(request, f'Décision enregistrée pour {row.student.admission_student.name} : {row.decision_text}.')
