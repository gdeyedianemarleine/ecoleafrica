"""Secondaire général ivoirien. Codes internes stables, indépendants des codes DESPS."""
from dataclasses import dataclass
import unicodedata


@dataclass(frozen=True)
class Discipline:
    code: int
    name: str
    family: str
    full: str = ''
    aliases: tuple = ()

    @property
    def template_code(self):
        return f'EA-CI-SEC-{self.code}'


# https://dpfc-ci.net/documents/progressions/progressions-du-secondaire-2-3-2/
# Les progressions ne fixent ici ni les classes ni les coefficients.
SECONDARY = (
    Discipline(101, 'Français', 'Lettres et langues'),
    Discipline(105, 'Mathématiques', 'Sciences', aliases=('Maths', 'Math')),
    Discipline(106, 'Physique-Chimie', 'Sciences', aliases=('Sciences physiques', 'PC')),
    Discipline(107, 'SVT', 'Sciences', 'Sciences de la vie et de la Terre'),
    Discipline(108, 'Histoire-Géographie', 'Sciences humaines et citoyenneté', aliases=('HG', 'Histoire Géo')),
    Discipline(109, 'Anglais', 'Lettres et langues'),
    Discipline(110, 'Allemand', 'Lettres et langues'),
    Discipline(111, 'Espagnol', 'Lettres et langues'),
    Discipline(112, 'Philosophie', 'Sciences humaines et citoyenneté', aliases=('Philo',)),
    Discipline(113, 'EDHC', 'Sciences humaines et citoyenneté',
               'Éducation aux droits de l’homme et à la citoyenneté'),
    Discipline(114, 'EPS', 'Arts et sport', 'Éducation physique et sportive'),
    Discipline(115, 'Arts Plastiques', 'Arts et sport', aliases=('AP', 'Arts plastiques (AP)')),
    Discipline(116, 'Éducation Musicale', 'Arts et sport', aliases=('Musique',)),
    # Le guide TICE figure dans les programmes pédagogiques https://dpfc-ci.net/?page_id=283
    Discipline(117, 'Informatique', 'Sciences', 'Technologies de l’information et de la communication à l’école (TICE)',
               ('TICE', 'Informatique TICE', 'Technologies de l’information et de la communication à l’école')),
)

# Rubriques historiques de la plateforme, à retenir selon les usages de l’établissement.
SUPPLEMENTS = (
    Discipline(102, 'Composition Française', 'Composantes du français'),
    Discipline(103, 'Orthographe/Grammaire', 'Composantes du français', aliases=('Orthographe et grammaire',)),
    Discipline(104, 'Expression Orale', 'Composantes du français'),
    Discipline(118, 'Entrepreneuriat', 'Enseignements complémentaires', aliases=('Entreprenariat',)),
    Discipline(119, 'Conduite', 'Vie scolaire'),
)
DISCIPLINES = SECONDARY + SUPPLEMENTS


def compact(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if c.isalnum())


BY_NAME = {compact(name): d for d in DISCIPLINES for name in (d.name, d.full, *d.aliases) if name}


def identify(text):
    return BY_NAME.get(compact(text))


def discipline_name(name):
    # Conserver les distinctions entre les matières locales inconnues.
    entry = identify(name)
    flat = unicodedata.normalize('NFKD', (entry.name if entry else name).casefold())
    return ' '.join(''.join(c for c in flat if not unicodedata.combining(c)).split())
