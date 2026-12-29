"""Droits maximaux par rôle dans une école et restrictions complémentaires."""
from .models import MON_ECOLE_MODULES, UserMenuPermission
from .droits_models import ACTIONS

DIRECTION = {'admin', 'director', 'directeur_general', 'fondateur'}
EDUCATORS = {'educator', 'educateur'}
# Anciens noms de rôles encore enregistrés : mêmes droits, un seul réglage.
ALIASES = {'educator': 'educateur', 'accountant': 'comptable'}
# Rôles d'agents proposés à la création d'un compte et dans les réglages de l'école.
STAFF_ROLES = ('academic_officer', 'directeur_etudes', 'secretaire', 'educateur', 'teacher',
               'comptable', 'econome', 'caissiere', 'informaticien')
# Rôles dont l'école peut limiter l'accès à certains niveaux ou certaines classes.
SCOPED_ROLES = {'educateur', 'academic_officer', 'directeur_etudes', 'secretaire'}
CORE = dict(MON_ECOLE_MODULES)
MENUS = {key: label for key, label in UserMenuPermission.MENU_ITEMS
         if key not in {'super_admin', 'student', 'teacher', 'admin'}}
TEACHING = {'notes', 'emploi_du_temps', 'personnel', 'communication', 'impressions', 'sms', 'exports_excel'}
LIMITS = {
    'teacher': TEACHING,
    'educateur': {'notes', 'personnel', 'communication', 'emploi_du_temps'},
    'informaticien': {'parametrage', 'personnel', 'staff_time', 'controle_desps', 'exports_excel'},
}
LIMITS['educator'] = LIMITS['educateur']
DEPENDENCIES = {
    'parametrage': {'droits', 'etablissement', 'trimestres', 'coefficients', 'dates_profs',
                    'historique_connexions', 'mots_passe'},
    'comptabilite': {'caisse', 'payroll'},
    'notes': {'impressions', 'statistiques'},
}
_STUDIES = {'academic_officer', 'directeur_etudes'}
_TEACHING = _STUDIES | {'educateur', 'teacher'}
_MONEY = {'comptable', 'econome', 'caissiere'}
_ALL = set(STAFF_ROLES)
# Profil habituel : qui ouvre chaque module en plus de la direction. Un module absent est réservé à la direction.
BASE = {
    'notes': _TEACHING, 'impressions': _STUDIES | {'teacher', 'secretaire'}, 'emploi_du_temps': _TEACHING, 'communication': _TEACHING,
    'inscription': _STUDIES | {'secretaire'}, 'controle_desps': _STUDIES | {'informaticien'},
    'comptabilite': _MONEY, 'caisse': _MONEY, 'sms': _MONEY, 'payroll': _MONEY - {'caissiere'},
    'personnel': _ALL, 'staff_time': {'informaticien'}, 'parametrage': {'informaticien'}, 'etablissement': {'econome'},
}
FAMILY_MODULES = {'notes', 'emploi_du_temps', 'communication', 'devoirs'}
# Modules sans saisie : seules ces actions ont un sens.
READ_ONLY = {'statistiques', 'recherche', 'historique_connexions', 'archives'}
# Modules qui ne font que produire des documents : les ouvrir suffit.
VIEW_ONLY = {'exports_excel', 'impressions'}
# Validations existantes (dossier d'inscription, procès-verbal de conseil) et rôles qui les ont d'habitude,
# en plus de la direction. L'école peut les ajouter à un autre rôle du module.
VALIDATED = {'inscription': set(), 'notes': {'directeur_etudes'}}
# Interdits durs : aucun réglage de l'école ne peut les ouvrir.
# La paie dépend seulement des habilitations de paie ; les droits et mots de passe restent à la direction.
# Les archives s'ouvrent année par année, dans la page Archives.
NEVER = {'payroll', 'droits', 'mots_passe', 'archives'}
NEVER_FOR = {
    # L'éducateur ne voit pas les notes : ni les modules qui les affichent, ni ceux qui les règlent.
    'educateur': {'impressions', 'fiches_examens', 'controle_desps', 'exports_excel', 'coefficients', 'trimestres'},
    # Les écritures comptables contiennent les salaires payés.
    'informaticien': {'comptabilite', 'caisse'},
}
DESCRIPTIONS = {
    'teacher': 'Classes et matières attribuées, évaluations, appel et cahier de textes.',
    'educateur': 'Dossiers élèves, absences, sanctions et messages aux classes. Aucun accès aux notes.',
    'informaticien': 'Configuration de l’école, contrôles DESPS et pointage du personnel.',
    'admin': 'Administration de cette école. La console de la plateforme reste séparée.',
}


def canonical(role):
    return ALIASES.get(role, role)


def invitation_roles():
    """Rôles proposés dans une invitation : ni direction, ni anciens codes en double."""
    from .models import UserSchoolMembership
    labels = dict(UserSchoolMembership.ROLE_CHOICES)
    return [(key, labels[key]) for key in (*STAFF_ROLES, 'student', 'parent')]


def actions_of(module, role='admin'):
    if module in VIEW_ONLY:
        return ('view',)
    if module in READ_ONLY:
        return ('view', 'print', 'export')
    # Signer un conseil montre toutes les moyennes : études et direction seulement.
    signs = module in VALIDATED and (module != 'notes' or canonical(role) in DIRECTION | _STUDIES)
    return tuple(key for key, _ in ACTIONS if key != 'validate' or signs)


def validates(role, module):
    return canonical(role) in DIRECTION | VALIDATED.get(module, set())


def in_profile(role, module):
    """Le module fait-il partie du profil habituel du rôle ?"""
    role = canonical(role)
    if role in DIRECTION:
        return True
    if role in ('student', 'parent'):
        return module in FAMILY_MODULES
    return role in BASE.get(module, ())


def extensible(role, module):
    """L'école peut-elle ouvrir ce module à ce rôle, hors de son profil habituel ?"""
    role = canonical(role)
    return (role in STAFF_ROLES and module in MENUS and module not in NEVER
            and module not in NEVER_FOR.get(role, ()))


def module_names(role, *, core=False):
    labels = dict(CORE if core else MENUS)
    if role in EDUCATORS:
        labels['notes'] = 'Vie scolaire · élèves, absences et sanctions'
    if role == 'teacher':
        labels['notes'] = 'Cours, notes et appel des classes attribuées'
        labels['sms'] = 'Notifications de devoirs'
    if role == 'secretaire':
        labels['impressions'] = 'Certificats, attestations et listes'
    if role == 'informaticien':
        labels['parametrage'] = 'Configuration de l’école'
    limits = LIMITS.get(role, labels)
    return {key: label for key, label in labels.items() if key in limits}


def spread(modules):
    """Fermer un module ferme aussi les modules qui en dépendent."""
    modules = set(modules)
    for parent, children in DEPENDENCIES.items():
        if parent in modules:
            modules.update(children)
    return modules


def restrictions(role, permission, excluded, opened=(), personal=()):
    """Modules fermés. `opened` : ouverts par l'école au rôle ou à la personne ; `personal` : à la personne seule."""
    outside = spread(MENUS.keys() - LIMITS[role]) if role in LIMITS else set()
    missing = spread(CORE.keys() - set(permission.allowed_modules or [])) if permission else set()
    # Le refus explicite l'emporte toujours, puis les limites du compte, puis celles du rôle.
    return spread(excluded) | (outside - set(opened)) | (missing - set(personal))
