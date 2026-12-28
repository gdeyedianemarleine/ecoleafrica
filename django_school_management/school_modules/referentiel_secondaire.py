"""Tableaux officiels du secondaire général pour 2026-2027, recopiés des circulaires MENAET/DPFC du 11/09/2026.

Clés : niveau de l'application et code interne de `disciplines.py`. Ce sont des références proposées aux écoles,
jamais appliquées sans leur accord.
"""
from decimal import Decimal

from .disciplines import compact, identify

YEAR = '2026-2027'
FRENCH, FRENCH_PARTS = 101, {102, 103, 104}
LV2 = (110, 111)
ARTS = (115, 116)


def _codes(english, french, history, lv2, maths, physics, svt, philosophy=None, first_cycle=False):
    row = {109: english, 101: french, 108: history, 105: maths, 106: physics, 107: svt, 112: philosophy,
           114: 1, 119: 1, **dict.fromkeys(ARTS, 1), **dict.fromkeys(LV2, lv2)}
    if first_cycle:
        # Français = expression orale et lecture 1 + orthographe et grammaire 1 + expression écrite 1 ou 2.
        row.update({113: 1, 117: 1, 104: 1, 103: 1, 102: french - 2})
    return {code: value for code, value in row.items() if value is not None}


# Circulaire n° 3029, annexe. Conduite : coefficient 1 partout.
COEFFICIENTS = {
    '6ème': _codes(2, 3, 2, None, 3, 2, 2, first_cycle=True),
    '5ème': _codes(2, 3, 2, None, 3, 2, 2, first_cycle=True),
    '4ème': _codes(2, 4, 2, 1, 3, 2, 2, first_cycle=True),
    '3ème': _codes(2, 4, 2, 1, 3, 2, 2, first_cycle=True),
    '2nde A': _codes(3, 4, 3, 3, 3, 2, 2),
    '2nde C': _codes(3, 3, 2, 1, 5, 4, 2),
    # Mathématiques en série A : A1 et A2 diffèrent, l'école choisit (voir SERIES_A).
    '1ère A': _codes(4, 4, 3, 3, None, 1, 1, 3),
    '1ère C': _codes(2, 3, 2, 1, 5, 5, 2, 2),
    '1ère D': _codes(2, 3, 2, 1, 4, 4, 4, 2),
    'Tle A': _codes(4, 4, 3, 3, None, None, 2, 5),
    'Tle C': _codes(1, 3, 2, 1, 5, 5, 2, 2),
    'Tle D': _codes(1, 3, 2, 1, 4, 4, 4, 2),
}
SERIES_A = {'1ère A': 'A1 : 3 · A2 : 2', 'Tle A': 'A1 : 4 · A2 : 2'}
# « Ledit calcul exclut les notes d'instruction religieuse et de travaux manuels. »
EXCLUDED = {compact(name) for name in ('Instruction religieuse', 'Religion', 'Travaux manuels')}


def official(level, subjects, used=()):
    """Coefficients officiels par matière. `used` : matières réellement enseignées à ce niveau."""
    table = COEFFICIENTS.get(level)
    if not table:
        return {}
    entries = {s.pk: identify(s.name) for s in subjects}
    taught = {entries[pk].code for pk in used if entries.get(pk)}
    parts = taught & FRENCH_PARTS
    values = {}
    for subject in subjects:
        entry = entries[subject.pk]
        if not entry:
            if compact(subject.name) in EXCLUDED:
                values[subject.pk] = Decimal(0)
            continue
        # Français global ou ses composantes, jamais les deux : le total officiel serait dépassé.
        if entry.code in FRENCH_PARTS and (not parts or FRENCH in taught):
            continue
        if entry.code == FRENCH and parts:
            continue
        if entry.code in table:
            values[subject.pk] = Decimal(table[entry.code])
    return values


def notes(level, subjects, used, conduct_included):
    """Points du tableau officiel que l'école doit trancher elle-même."""
    if level not in COEFFICIENTS:
        return []
    names = {s.pk: identify(s.name) for s in subjects}
    taught = {names[pk].code for pk in used if names.get(pk)}
    rows = []
    if level in SERIES_A:
        rows.append(f'Mathématiques en {level} : {SERIES_A[level]}. Saisissez la valeur de votre série.')
    if FRENCH in taught and taught & FRENCH_PARTS:
        rows.append('« Français » et ses composantes sont enseignés ensemble : gardez le total ou les composantes, '
                    'et mettez 0 à l’autre, pour ne pas compter le français deux fois.')
    if set(ARTS) <= taught:
        rows.append('Arts plastiques et éducation musicale forment une seule ligne officielle de coefficient 1.')
    if level[-1] in 'CD' and level[:2] != '2n':
        rows.append('La LV2 est facultative : elle ne compte que pour les élèves qui ont une note.')
    if not conduct_included:
        rows.append('Le tableau officiel compte la conduite au coefficient 1. Votre école ne l’inclut pas dans la '
                    'moyenne générale : ce choix se règle dans le paramétrage des bulletins.')
    return rows


# Circulaire n° 3034, annexes : (devoirs surveillés, interrogations écrites, interrogations orales) par trimestre.
def _first(french, music, physics=(3, 3, 2), lv2=True):
    row = {109: (3, 3, 3), 115: (3, 2, 0), 113: (3, 2, 0), 116: music, 101: french, 108: (3, 3, 0),
           105: (4, 4, 0), 117: (2, 2, 0), 107: (3, 4, 0), 106: physics,
           # Composition française et orthographe : le texte ne fixe que leurs devoirs.
           102: (3, 0, 0), 103: (3, 0, 0)}
    if lv2:
        row.update(dict.fromkeys(LV2, (3, 3, 3)))
    return row


def _second(history=3, lv2=2, english=2, philosophy=None, physics=(3, 3, 0), svt=(3, 3, 0)):
    row = {109: (3, english, 2), 115: (3, 2, 0), 116: (3, 1, 1), 101: (3, 1, 0), 108: (history, 2, 0),
           105: (3, 3, 0), 112: philosophy and (philosophy, 0, 0), 106: physics, 107: svt,
           **dict.fromkeys(LV2, (lv2, 2, 2))}
    return {code: value for code, value in row.items() if value}


EVALUATIONS = {
    '6ème': _first((6, 3, 1), (2, 2, 1), (3, 4, 2), lv2=False),
    '5ème': _first((6, 2, 2), (2, 3, 1), lv2=False),
    '4ème': _first((6, 3, 2), (2, 2, 1)),
    '3ème': _first((6, 3, 2), (2, 3, 1)),
    '2nde A': _second(lv2=3), '2nde C': _second(lv2=3),
    '1ère A': _second(lv2=3, philosophy=4, physics=(3, 2, 0)),
    '1ère C': _second(2, philosophy=3), '1ère D': _second(2, philosophy=3),
    # SVT : prévue en TA1, absente en TA2. L'application ne sépare pas les deux, donc aucun nombre affiché.
    'Tle A': _second(2, english=3, philosophy=4, physics=None, svt=None),
    'Tle C': _second(2, philosophy=3), 'Tle D': _second(2, philosophy=3),
}
# EPS : démonstrations techniques + prises de performance, sans distinction devoir / interrogation.
EPS = {**dict.fromkeys(('6ème', '5ème', '4ème', '3ème'), 8),
       **dict.fromkeys(('2nde A', '2nde C', '1ère A', '1ère C', '1ère D', 'Tle A', 'Tle C', 'Tle D'), 6)}


def rhythm(level, name, tests, quizzes):
    """Nombre d'évaluations saisies face au nombre officiel, ou None si le texte n'en fixe pas."""
    entry = identify(name)
    if not entry or level not in EVALUATIONS:
        return None
    if entry.code == 114:
        total = EPS[level]
        return dict(eps=True, done=tests + quizzes, expected=total, reached=tests + quizzes >= total)
    expected = EVALUATIONS[level].get(entry.code)
    if not expected:
        return None
    ds, written, oral = expected
    return dict(eps=False, tests=tests, tests_expected=ds, quizzes=quizzes, quizzes_expected=written + oral,
                written=written, oral=oral, reached=tests >= ds and quizzes >= written + oral)
