"""Passage d’une année à l’autre dans l’enseignement technique et professionnel.

L’arrêté n° 3027 lu dans nos références couvre le primaire et le secondaire général. Aucune règle de passage
technique ou professionnelle n’a été trouvée : le seuil vient de la filière, sinon le conseil décide.
"""
from dataclasses import dataclass
from decimal import Decimal

from .niveaux import BAC, YEARS, parse


@dataclass(frozen=True)
class Passage:
    seuil: Decimal | None  # None : décision du conseil
    suivant: str = ''
    fin: bool = False
    series: frozenset = frozenset()  # séries ou spécialités possibles l’année suivante ; vide : libre
    professional: bool = False


def tracks_of(school):
    from .school_setup import teaching_types
    from .technique_models import Filiere
    return list(Filiere.objects.filter(institute=school)), 'technique' in teaching_types(school)


def passage(school, level, serie, seuil, tracks=None):
    """None pour un niveau général : les règles habituelles s’appliquent."""
    found = parse(f'{level} {serie}')
    if not found:
        return None
    filieres, technical = tracks or tracks_of(school)
    wanted = found.serie.casefold()
    first = found.diploma == BAC and found.year == 1
    mine = [f for f in filieres if f.diplome == found.diploma
            and ((f.serie_2nde or f.sigle) if first else f.sigle).casefold() == wanted]
    if mine:
        values = {f.seuil for f in mine}
        limit = values.pop() if len(values) == 1 else None
    else:
        # Une école qui n’a pas déclaré l’enseignement technique garde son réglage actuel.
        limit = seuil if found.diploma == BAC and not technical else None
    if found.diploma == BAC:
        if first:
            series = frozenset(f.sigle.upper() for f in mine)
            if not mine and wanted[:1] in 'fgh':
                series = frozenset([found.serie.upper()])
        else:
            series = frozenset([found.serie.upper()])
        return Passage(limit, {1: '1ère', 2: 'Terminale'}.get(found.year, ''), found.year == 3, series)
    years = max((f.annees for f in mine), default=YEARS.get(found.diploma))
    return Passage(
        limit, f'{found.diploma} {found.year + 1}' if years and found.year < years else '',
        bool(years and found.year >= years), frozenset([found.serie.upper()] if found.serie else []), True)
