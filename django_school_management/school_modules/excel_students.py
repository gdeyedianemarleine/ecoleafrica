"""Exports des élèves, par année et établissement, sans transmission externe."""
from collections import defaultdict
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from django_school_management.academics.models import AcademicSession
from django_school_management.students.models import Enrollment
from .bulletins import annual_cards, cards_for, pupils
from .desps import DFA_BASE, DFA_PROFILES, STANDARD_COLUMNS, download, student_data, token
from .grade_exports import ACTU
from .models import StudentConductAbsence
from .planning import school_subjects
from .services_reinscription import normalize_level_and_serie
from .workspace import workspace


FORMATS = (
    ('classes_desps', 'Classes DESPS par niveau', 'niveau'),
    ('eleves_classe', 'Élèves inscrits par classe', 'classe'),
    ('eleves_periode', 'Élèves inscrits par période', 'debut fin'),
    ('desps_moyennes', 'Actu-Moyenne DESPS', 'niveau trimestre'),
    ('dfa_dpes', 'DFA – DPES', 'niveau'),
    ('cio', 'CIO par trimestre · 3ème', 'classe trimestre'),
    ('cio_fin_annee', 'CIO de fin d’année · 3ème', 'classe'),
    ('rapport_trim_1', 'Rapport trimestriel par classe n° 1', 'classe trimestre'),
    ('rapport_trim_2', 'Rapport par classe n° 2 · synthèse par niveau', 'niveau trimestre'),
    ('moyennes_annuelles', 'Moyennes trimestrielles et annuelles', 'niveau'),
    ('rapport_annuel_classe', 'Rapport annuel par classe', 'classe'),
    ('saisie_moyenne', 'Fiche de saisie des moyennes', 'trimestre classe matiere'),
    ('abs_pointeuse', 'Fichier ABS pour pointeuse', 'debut fin'),
    ('dob_identite', 'DOB · identité des élèves', 'niveau'),
    ('dob_actu_moyenne', 'DOB · Actu-Moyenne par trimestre', 'niveau trimestre'),
    ('dob_moyennes', 'DOB · bilan trimestriel', 'niveau trimestre'),
    ('boursiers_classe', 'Boursiers par classe', 'classe'),
    ('boursiers_niveau', 'Boursiers par niveau', 'niveau'),
    ('contacts_whatsapp', 'Contacts WhatsApp', 'debut fin'),
)
ANNUAL = {'cio_fin_annee', 'moyennes_annuelles', 'rapport_annuel_classe'}
TERMS = {'cio', 'rapport_trim_1', 'rapport_trim_2', 'desps_moyennes', 'dob_actu_moyenne', 'dob_moyennes'}
DESPS = {'classes_desps', 'desps_moyennes', 'dfa_dpes'}
BASE = ('MATRICULE', 'NOM_PRENOMS', 'CLASSE')
IDENTITY = BASE + ('SEXE', 'DATE_NAISSANCE', 'LIEU_NAISSANCE', 'NATIONALITE', 'STATUT', 'LV2')
HEADERS = {
    'eleves_classe': IDENTITY + ('IDEE', 'INSCRIPTION', 'CONTACT_PARENT'),
    'eleves_periode': ('INSCRIPTION',) + IDENTITY + ('IDEE', 'CONTACT_PARENT'),
    'contacts_whatsapp': BASE + ('INSCRIPTION', 'WHATSAPP', 'CONTACT_PARENT', 'TELEPHONE_ELEVE'),
    'abs_pointeuse': BASE + ('IDEE', 'INSCRIPTION', 'TRIMESTRE', 'MOIS', 'ABSENCES_H', 'CONDUITE'),
    'dob_identite': ('CODE_ETAB',) + IDENTITY + ('SERIE',),
    'saisie_moyenne': BASE + ('IDEE', 'TRIMESTRE', 'MATIERE', 'BAREME', 'MOYENNE'),
    'cio': IDENTITY + ('TRIMESTRE', 'MOYENNE', 'RANG', 'CONDUITE', 'ABSENCES_H'),
    'rapport_trim_1': BASE + ('TRIMESTRE', 'MOYENNE', 'RANG', 'EFFECTIF', 'ABSENCES_H', 'CONDUITE', 'APPRECIATION'),
    'rapport_trim_2': ('CLASSE', 'PERIODE', 'EFFECTIF', 'CLASSES', 'MOYENNE_CLASSE', 'MINIMUM', 'MAXIMUM', 'AU_MOINS_10'),
    'dob_moyennes': ('CODE_ETAB',) + BASE + ('SEXE', 'STATUT', 'TRIMESTRE', 'MOYENNE', 'RANG', 'CONDUITE'),
}


def permitted(space, slug):
    if slug in DESPS and not space.desps:
        return False
    if slug == 'abs_pointeuse' and not space.academic:
        return False
    if slug in ANNUAL | TERMS | {'saisie_moyenne'} and not space.can_grade:
        return False
    return True


def level(label, department):
    name, series = normalize_level_and_serie(label or department)
    if name in ('Terminale', '1ère', '2nde') and not series:
        series = normalize_level_and_serie(department)[1]
    return f"{'Tle' if name == 'Terminale' else name} {series}".strip()


def choices(space, params):
    students = pupils(space)
    sessions = AcademicSession.objects.filter(pk__in=students.values('ac_session_id')).order_by('-year')
    years = [(str(s.pk), str(s)) for s in sessions]
    active = str(space.school.current_session_id)
    if active not in dict(years):
        active = years[0][0] if years else ''
    if space.permissions:
        years = [(pk, label) for pk, label in years if pk == active or label in space.permissions.archive_sessions]
    year = params.get('year', active)
    valid = year in dict(years)
    selected = students.filter(ac_session_id=year) if valid else students.none()
    groups = selected.order_by('admission_student__choosen_department__name', 'section').values_list(
        'admission_student__choosen_department_id', 'admission_student__choosen_department__name',
        'section', 'extended_profile__niveau_label').distinct()
    classes, levels = {}, set()
    for pk, name, section, label in groups:
        classes[f'{pk}:{section}'] = f'{name} {section}'.strip()
        levels.add(level(label, name))
    context = dict(space=space, year=year, years=years, classes=list(classes.items()),
                   levels=[(name, name) for name in sorted(levels)],
                   subjects=[(str(pk), name) for pk, name in school_subjects(space.school).values_list('pk', 'name')],
                   formats=[item for item in FORMATS if permitted(space, item[0])],
                   error='' if valid else ('Année scolaire indisponible.' if years else 'Aucune inscription disponible.'))
    return selected, context


def roster(space, selected, context, params, fields):
    if 'classe' in fields:
        key = params.get('classe')
        if key not in dict(context['classes']):
            raise ValidationError('Sélectionnez une classe de cette année scolaire.')
        department, section = key.split(':', 1)
        selected = selected.filter(admission_student__choosen_department_id=department, section=section)
    if 'niveau' in fields and params.get('niveau') not in dict(context['levels']):
        raise ValidationError('Sélectionnez un niveau disponible.')
    enrollment = Enrollment.objects.filter(
        institute=space.school, academic_session_id=context['year'], student=OuterRef('pk'),
        status__in=('approved', 'completed'),
    )
    selected = selected.select_related('extended_profile').annotate(
        enrolled_on=Coalesce(Subquery(enrollment.values('created')[:1]), 'created'),
        scholarship=Subquery(enrollment.values('is_scholarship')[:1]),
    )
    if 'debut' in fields:
        try:
            start, end = (date.fromisoformat(params.get(key, '')) for key in ('debut', 'fin'))
        except ValueError as exc:
            raise ValidationError('Indiquez deux dates d’inscription valides.') from exc
        if end < start:
            raise ValidationError('La date de fin doit suivre ou égaler la date de début.')
        selected = selected.filter(enrolled_on__date__range=(start, end))
    groups = defaultdict(list)
    for student in selected.order_by('admission_student__choosen_department__name', 'section',
                                     'admission_student__name', 'pk').iterator(chunk_size=500):
        person = student.admission_student
        profile = getattr(student, 'extended_profile', None)
        student.export_level = level(getattr(profile, 'niveau_label', ''), person.choosen_department.name)
        if 'niveau' in fields and student.export_level != params['niveau']:
            continue
        if params['type'] in ('cio', 'cio_fin_annee') and student.export_level != '3ème':
            raise ValidationError('Le fichier CIO est réservé aux classes de 3ème.')
        groups[person.choosen_department_id, student.section].append(student)
    if not groups:
        raise ValidationError('Aucun élève ne correspond à la sélection.')
    return groups


def personal(student, code):
    data = student_data(student, code)
    profile = getattr(student, 'extended_profile', None)
    person = student.admission_student
    name, series = normalize_level_and_serie(student.export_level)
    grant = getattr(profile, 'regime_bourse', '')
    if grant not in ('Boursier', 'Demi-Boursier'):
        grant = {'full': 'Boursier', 'partial': 'Demi-Boursier'}.get(student.scholarship)
    data.update(IDEE=student.temporary_id or student.roll, NATIONALITE=getattr(profile, 'nationalite', ''),
                INSCRIPTION=timezone.localdate(student.enrolled_on), LV2=getattr(profile, 'lv2', ''),
                TELEPHONE_ELEVE=person.mobile_number, WHATSAPP=getattr(profile, 'whatsapp_correspondant', ''),
                CONTACT_PARENT=student.guardian_mobile or person.guardian_mobile_number,
                BOURSE=grant, SERIE=series, NIVEAU='TLE' if name == 'Terminale' else token(name).upper())
    return data


def columns(slug, level_name):
    if slug == 'classes_desps':
        return STANDARD_COLUMNS
    if slug == 'dfa_dpes':
        return DFA_PROFILES['dfa_3eme'][1] if level_name == '3ème' else DFA_BASE
    if slug in ('desps_moyennes', 'dob_actu_moyenne'):
        labels = ACTU
    elif slug.startswith('boursiers_'):
        labels = BASE + ('SEXE', 'BOURSE', 'STATUT', 'CONTACT_PARENT')
    elif slug in ANNUAL:
        labels = (IDENTITY if slug == 'cio_fin_annee' else BASE) + ('T1', 'T2', 'T3', 'ANNUELLE', 'RANG')
        if slug != 'moyennes_annuelles':
            labels += ('DECISION',)
    else:
        labels = HEADERS[slug]
    return [(label, label) for label in labels]


def actu_row(card, data):
    row = dict(zip(ACTU[:4], (data['MATRICULE'], data['NOM_PRENOMS'], data['SERIE'], data['NIVEAU'])))
    titles = {token(label): label for label in ACTU[4:]}
    for result in card['results']:
        title = titles.get(token(result.subject.name))
        if not title:
            continue
        if title in row:
            raise ValidationError('Deux matières correspondent à la même colonne Actu-Moyenne.')
        row[title] = result.score_20
    row.setdefault('Conduite', card['conduct_score'])
    return row


def graded_rows(space, students, slug, term, code, weighted):
    annual = slug in ANNUAL or term == 'annuel'
    cards = annual_cards(space, students, weighted=weighted) if annual else cards_for(space, students, int(term))
    if slug == 'rapport_trim_2':
        marks = [c['average'] for c in cards if c['average'] is not None]
        yield dict(CLASSE=cards[0]['classroom'], PERIODE='Année' if annual else f'T{term}',
                   EFFECTIF=len(cards), CLASSES=len(marks), MOYENNE_CLASSE=cards[0]['mean'],
                   MINIMUM=min(marks, default=None), MAXIMUM=max(marks, default=None),
                   AU_MOINS_10=sum(m >= 10 for m in marks))
        return
    for card in cards:
        data = personal(card['student'], code)
        if slug in ('desps_moyennes', 'dob_actu_moyenne'):
            yield actu_row(card, data)
            continue
        data.update(RANG=card['rank'], EFFECTIF=card['size'])
        if annual:
            data.update(zip(('T1', 'T2', 'T3'), card['terms']))
            data.update(ANNUELLE=card['average'], DECISION=card['decision'])
        else:
            data.update(TRIMESTRE=int(term), MOYENNE=card['average'], ABSENCES_H=card['absence_hours'],
                        CONDUITE=card['conduct_score'], APPRECIATION=card['appreciation'])
        yield data


def export_rows(space, groups, slug, term, subject, weighted):
    code = space.policy.official_code
    absences = defaultdict(list)
    if slug == 'abs_pointeuse':
        ids = [s.pk for group in groups.values() for s in group]
        for item in StudentConductAbsence.objects.filter(student_id__in=ids).order_by('trimestre', 'created'):
            absences[item.student_id].append(item)
    for students in groups.values():
        if slug in ANNUAL | TERMS:
            yield from graded_rows(space, students, slug, term, code, weighted)
            continue
        for student in students:
            data = personal(student, code)
            if slug.startswith('boursiers_') and not data['BOURSE']:
                continue
            if slug == 'saisie_moyenne':
                data.update(TRIMESTRE=int(term), MATIERE=subject, BAREME=20)
            if slug == 'abs_pointeuse':
                for item in absences[student.pk]:
                    yield dict(data, TRIMESTRE=item.trimestre, MOIS=item.month_label,
                               ABSENCES_H=item.absence_hours, CONDUITE=item.conduct_score)
                if absences[student.pk]:
                    continue
            yield data


@login_required
@never_cache
@require_GET
def excel_students(request):
    space = workspace(request)
    if (not space.school or not space.management or 'exports_excel' in space.denied
            or (space.permissions and not space.permissions.can_export)):
        raise PermissionDenied
    params = request.GET
    selected, context = choices(space, params)
    slug = params.get('type')
    try:
        if slug and not context['error']:
            definitions = {key: fields.split() for key, _, fields in FORMATS}
            if slug not in definitions:
                raise ValidationError('Format Excel inconnu.')
            if not permitted(space, slug):
                raise PermissionDenied
            fields = definitions[slug]
            term = params.get('trimestre') if 'trimestre' in fields else None
            if 'trimestre' in fields and term not in ('1', '2', '3') and not (
                    slug == 'rapport_trim_2' and term == 'annuel'):
                raise ValidationError('Sélectionnez une période valide.')
            subject = dict(context['subjects']).get(params.get('matiere'))
            if 'matiere' in fields and not subject:
                raise ValidationError('Sélectionnez une matière de l’établissement.')
            groups = roster(space, selected, context, params, fields)
            weighting = params.get('ponderation', '122')
            if weighting not in ('122', '111'):
                raise ValidationError('Choisissez une pondération annuelle valide.')
            rows = list(export_rows(space, groups, slug, term, subject, weighting == '122'))
            if not rows:
                raise ValidationError('Aucun boursier dans cette sélection.')
            suffix = f'_{term}' if 'trimestre' in fields else ''
            return download(columns(slug, params.get('niveau')), rows, slug + suffix)
    except ValidationError as exc:
        context['error'] = exc.messages[0]
    return render(request, 'school_modules/excel_students.html', context)
