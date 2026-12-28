"""Niveaux de l’enseignement technique et professionnel : listes proposées et lecture d’un nom de classe.

Aucun coefficient ni seuil ici : l’école les saisit dans ses filières.
"""
import re
from dataclasses import dataclass

TYPES = [
    ('prescolaire', 'Préscolaire'), ('primaire', 'Primaire'), ('secondaire', 'Secondaire général'),
    ('technique', 'Technique'), ('professionnel', 'Professionnel'),
]
GENERAL = ['prescolaire', 'primaire', 'secondaire']
# Ancien réglage à choix unique : tous les niveaux généraux restaient proposés.
LEGACY = {'technique': GENERAL + ['technique'], 'mixte': GENERAL + ['technique'],
          'professionnel': GENERAL + ['professionnel']}

BAC = 'BAC'
GRADES = ('2nde', '1ère', 'Tle')
DIPLOMAS = [(BAC, 'Baccalauréat technique'), ('CAP', 'CAP'), ('BEP', 'BEP'), ('BT', 'BT'), ('BP', 'BP')]
MAX_YEARS = 4

# Secondes techniques publiées pour 2026-2027 (source secondaire). La 1ère qui suit T1, T2 ou T3 n’a pas été
# trouvée : l’école l’indique dans ses filières.
TECHNICAL = ['2nde AB', '2nde T1', '2nde T2', '2nde T3', '2nde F2', '2nde G1', '2nde G2',
             '1ère B', '1ère F2', '1ère G1', '1ère G2', 'Tle B', 'Tle F2', 'Tle G1', 'Tle G2']
# CAP et BT : trois ans (source secondaire). Durées du BEP et du BP non confirmées : première année seulement.
YEARS = {'CAP': 3, 'BT': 3}
VOCATIONAL = [f'{diploma} {year}' for diploma, _ in DIPLOMAS[1:] for year in range(1, YEARS.get(diploma, 1) + 1)]

_GRADE = r'(?P<g2>2\s*nde|2\s*de|seconde)|(?P<g1>1\s*[eè]re|1\s*re|premi[eè]re)|(?P<g0>tle|term(?:inale)?)'
_INDEX = r'(?:[\s_-]*(?P<index>[A-Z]|\d{1,2}))?'
# B et E sont des séries après la seconde ; « 2nde B » reste la division B d’une seconde. « 2nde AB » exige un espace.
_TECHNICAL = re.compile(
    rf'(?:{_GRADE})(?:[\s_-]+(?P<ab>AB)|[\s_-]*(?P<serie>[FGHT]\d)|[\s_-]*(?P<late>[BE])(?![A-Z])){_INDEX}', re.I)
_VOCATIONAL = re.compile(r'(?P<diploma>CAP|BEP|BT|BP)\s*(?P<year>[1-9])(?:\s*(?:[eè]re|[eè]me|e|è)?\s+ann[ée]e)?'
                         r'(?:[\s_-]+(?P<rest>.+))?', re.I)
_LAST = re.compile(r'(?:(?P<name>.+)\s+)?(?P<index>[A-Z]|\d{1,2})', re.I)


@dataclass(frozen=True)
class Niveau:
    diploma: str
    year: int  # 1 pour la 2nde ou la première année
    serie: str  # série ou sigle de la spécialité
    index: str = ''

    @property
    def professional(self):
        return self.diploma != BAC

    @property
    def canonical(self):
        """Niveau sans série, comme « 1ère » ou « CAP 1 »."""
        return f'{self.diploma} {self.year}' if self.professional else ('2nde', '1ère', 'Terminale')[self.year - 1]

    @property
    def level(self):
        base = self.canonical if self.professional else GRADES[self.year - 1]
        return f'{base} {self.serie}'.strip()


def parse(label):
    """Lire « 1ère F2 A » ou « CAP 1 Couture B ». Renvoie None pour tout niveau général."""
    text = ' '.join(str(label or '').split(' · ')[0].split())
    found = _VOCATIONAL.fullmatch(text)
    if found:
        name, index = found['rest'] or '', ''
        last = _LAST.fullmatch(name)
        if last:
            name, index = last['name'] or '', last['index'].upper()
        return Niveau(found['diploma'].upper(), int(found['year']), name, index)
    found = _TECHNICAL.fullmatch(text)
    if not found or (found['g2'] and found['late']):
        return None
    serie = (found['ab'] or found['serie'] or found['late']).upper()
    return Niveau(BAC, 1 if found['g2'] else 2 if found['g1'] else 3, serie, (found['index'] or '').upper())


def enrollment_code(canonical):
    """Code court du dossier annuel (« CAP1 »), ou None hors formation professionnelle."""
    found = parse(canonical)
    return f'{found.diploma}{found.year}' if found and found.professional else None


def rank(level):
    """Ordre des niveaux techniques puis professionnels ; les autres libellés suivent."""
    found = parse(level)
    if not found:
        return (9, 0, 0, str(level).casefold())
    order = [key for key, _ in DIPLOMAS].index(found.diploma)
    return (order, found.year, 0, found.serie.casefold())
