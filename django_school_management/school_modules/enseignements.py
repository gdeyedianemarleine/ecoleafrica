"""Ce que l'école enseigne réellement : seule source pour les menus, les examens et le vocabulaire des pages."""
from functools import cached_property

from .classes_ecole import decouper
from .niveaux import DIPLOMAS, VOCATIONAL, parse
from .school_setup import CYCLES, levels_for, teaching_types

PRESCHOOL, PRIMARY = CYCLES['Préscolaire'], CYCLES['Primaire']
SECONDARY = CYCLES['Collège'] + CYCLES['Lycée']
KINDS = {'prescolaire': 'Préscolaire', 'primaire': 'Primaire', 'secondaire': 'Secondaire général',
         'technique': 'Technique', 'professionnel': 'Professionnel'}
DIPLOMA_NAMES = [key for key, _ in DIPLOMAS[1:]]


def kind_of_level(level):
    """Type d'enseignement d'un niveau. Un nom propre à l'école n'est rattaché à aucun type."""
    found = parse(level)
    if found:
        return 'professionnel' if found.professional else 'technique'
    return ('prescolaire' if level in PRESCHOOL else 'primaire' if level in PRIMARY else
            'secondaire' if level in SECONDARY else '')


def kind_of_class(name):
    return kind_of_level(decouper(name)[0])


class Offre:
    """Types déclarés, complétés par ceux des classes déjà ouvertes : une classe existante n'est jamais cachée."""

    def __init__(self, school):
        self.school = school

    @cached_property
    def names(self):
        return list(self.school.departments.values_list('name', flat=True)) if self.school else []

    @cached_property
    def declared(self):
        return set(teaching_types(self.school)) if self.school else set()

    @cached_property
    def types(self):
        return self.declared | {kind for name in self.names if (kind := kind_of_class(name))}

    @cached_property
    def labels(self):
        return [label for key, label in KINDS.items() if key in self.types]

    @cached_property
    def levels(self):
        return levels_for(self.school) if self.school else []

    prescolaire = property(lambda self: 'prescolaire' in self.types)
    primaire = property(lambda self: 'primaire' in self.types)
    secondaire = property(lambda self: 'secondaire' in self.types)
    technique = property(lambda self: 'technique' in self.types)
    professionnel = property(lambda self: 'professionnel' in self.types)

    @cached_property
    def trimestres(self):
        """Moyennes trimestrielles sur 20. Le primaire suit ses compositions, le préscolaire des bilans.

        Une classe au nom propre à l'école garde l'ancien fonctionnement.
        """
        return bool(self.types & {'secondaire', 'technique', 'professionnel'}) or any(
            not kind_of_class(name) for name in self.names)

    @cached_property
    def petits(self):
        return self.prescolaire or self.primaire

    @cached_property
    def lv2(self):
        return self.secondaire or self.technique

    @cached_property
    def examens(self):
        """Examens préparés par l'école, dans l'ordre des études."""
        found = ['CEPE'] if self.primaire else []
        found += ['BEPC'] if self.secondaire else []
        found += ['BAC'] if self.secondaire or self.technique else []
        if self.professionnel:
            used = {parse(level).diploma for level in self.levels
                    if parse(level) and parse(level).professional and level not in VOCATIONAL}
            found += [name for name in DIPLOMA_NAMES if not used or name in used]
        return found

    @cached_property
    def fiches(self):
        """Examens tenus dans « Fiches pour examens » ; le CEPE a sa propre page."""
        return [name for name in self.examens if name in ('BEPC', 'BAC')]

    @cached_property
    def exemple(self):
        """Classe citée en exemple dans les champs de saisie."""
        for key, sample in (('secondaire', '6ème A'), ('primaire', 'CP1 A'), ('technique', '2nde G1 A'),
                            ('professionnel', 'CAP 1 A'), ('prescolaire', 'PS A')):
            if key in self.types:
                return sample
        return 'A'
