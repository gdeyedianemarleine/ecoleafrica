"""Droits maximaux par rôle dans une école et restrictions complémentaires."""
from .models import MON_ECOLE_MODULES, UserMenuPermission

DIRECTION = {'admin', 'director', 'directeur_general', 'fondateur'}
EDUCATORS = {'educator', 'educateur'}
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
DESCRIPTIONS = {
    'teacher': 'Classes et matières attribuées, évaluations, appel et cahier de textes.',
    'educateur': 'Dossiers élèves, absences, sanctions et messages aux classes. Aucun accès aux notes.',
    'informaticien': 'Configuration de l’école, contrôles DESPS et pointage du personnel.',
    'admin': 'Administration de cette école. La console de la plateforme reste séparée.',
}


def canonical(role):
    return 'educateur' if role in EDUCATORS else role


def module_names(role, *, core=False):
    labels = dict(CORE if core else MENUS)
    if role in EDUCATORS:
        labels['notes'] = 'Vie scolaire · élèves, absences et sanctions'
    if role == 'teacher':
        labels['notes'] = 'Cours, notes et appel des classes attribuées'
        labels['sms'] = 'Notifications de devoirs'
    if role == 'informaticien':
        labels['parametrage'] = 'Configuration de l’école'
    limits = LIMITS.get(role, labels)
    return {key: label for key, label in labels.items() if key in limits}


def restrictions(role, permission, excluded):
    denied = set(excluded)
    if role in LIMITS:
        denied.update(MENUS.keys() - LIMITS[role])
    if permission:
        denied.update(CORE.keys() - set(permission.allowed_modules or []))
    for parent, children in DEPENDENCIES.items():
        if parent in denied:
            denied.update(children)
    return denied
